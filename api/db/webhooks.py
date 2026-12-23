"""Webhook registrations, stored in the shared schema and always filtered by tenant."""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg

_COLUMNS = """id, tenant_id, target_url, description, event_types::text[] AS event_types,
              is_active, failure_count, last_success_at, created_at"""


class WebhookRepository:
    """Registrations of one tenant."""

    def __init__(self, pool: asyncpg.Pool, tenant_id: str) -> None:
        self._pool = pool
        self._tenant_id = uuid.UUID(tenant_id)

    async def create(
        self, target_url: str, description: str | None, event_types: list[str], secret: str
    ) -> dict[str, Any]:
        """Store a registration. The secret must already be encrypted."""
        row = await self._pool.fetchrow(
            f"""
            INSERT INTO public.webhook_registrations
                (tenant_id, target_url, description, secret, event_types)
            VALUES ($1, $2, $3, $4, $5::text[]::public.webhook_event_type[])
            RETURNING {_COLUMNS}
            """,  # noqa: S608 - built from the constant above
            self._tenant_id,
            target_url,
            description,
            secret,
            event_types,
        )
        return dict(row)

    async def list_active(self) -> list[dict[str, Any]]:
        """Return the active registrations, newest first."""
        rows = await self._pool.fetch(
            f"""
            SELECT {_COLUMNS} FROM public.webhook_registrations
            WHERE tenant_id = $1 AND is_active ORDER BY created_at DESC
            """,  # noqa: S608 - built from the constant above
            self._tenant_id,
        )
        return [dict(r) for r in rows]

    async def deactivate(self, webhook_id: uuid.UUID) -> bool:
        """Stop deliveries but keep the history. Returns False if it was not found."""
        found = await self._pool.fetchval(
            """
            UPDATE public.webhook_registrations SET is_active = FALSE
            WHERE id = $1 AND tenant_id = $2 AND is_active RETURNING TRUE
            """,
            webhook_id,
            self._tenant_id,
        )
        return bool(found)

    async def deliveries(self, limit: int) -> list[dict[str, Any]]:
        """Return recent deliveries, newest first."""
        rows = await self._pool.fetch(
            """
            SELECT id, webhook_id, event_type::text AS event_type, status::text AS status,
                   http_status, attempt_count, last_attempt_at, delivered_at, error_detail,
                   created_at
            FROM public.webhook_delivery_log
            WHERE tenant_id = $1 ORDER BY created_at DESC LIMIT $2
            """,
            self._tenant_id,
            limit,
        )
        return [dict(r) for r in rows]
