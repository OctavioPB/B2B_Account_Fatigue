"""Stored CRM connections. Tokens are encrypted and never leave this module in clear."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg

from ingestion.hubspot.client import HubSpotError, HubSpotOAuth, Tokens
from storage.crypto import SecretBox

_RENEW_BEFORE = timedelta(minutes=5)
SYNC_INTERVAL = timedelta(minutes=15)
_LEASE = timedelta(minutes=30)


class ConnectionInUseError(RuntimeError):
    """The HubSpot account is already connected to another tenant."""


class ReconnectRequiredError(RuntimeError):
    """HubSpot no longer accepts the stored grant."""


class ConnectionStore:
    """Reads and writes ``crm_connections`` for HubSpot."""

    def __init__(self, pool: asyncpg.Pool, secrets: SecretBox) -> None:
        self._pool = pool
        self._secrets = secrets

    async def save(self, tenant_id: str, tokens: Tokens) -> None:
        """Store a new grant and request a sync.

        Raises:
            ConnectionInUseError: If another tenant uses the same HubSpot account.
        """
        try:
            await self._pool.execute(
                """
                INSERT INTO public.crm_connections (tenant_id, provider, external_id,
                    access_token, refresh_token, token_expires_at, scopes)
                VALUES ($1::uuid, 'HUBSPOT', $2, $3, $4, $5, $6)
                ON CONFLICT (tenant_id, provider) DO UPDATE SET
                    external_id = EXCLUDED.external_id, access_token = EXCLUDED.access_token,
                    refresh_token = EXCLUDED.refresh_token,
                    token_expires_at = EXCLUDED.token_expires_at, scopes = EXCLUDED.scopes,
                    status = 'ACTIVE', last_sync_error = NULL, sync_due_at = NOW(),
                    updated_at = NOW()
                """,
                tenant_id,
                tokens.hub_id,
                self._secrets.encrypt(tokens.access_token),
                self._secrets.encrypt(tokens.refresh_token),
                tokens.expires_at,
                list(tokens.scopes),
            )
        except asyncpg.UniqueViolationError as exc:
            raise ConnectionInUseError(
                "This HubSpot account is already connected to another workspace"
            ) from exc

    async def status(self, tenant_id: str) -> dict[str, Any] | None:
        """Return the state of the connection, without tokens."""
        row = await self._pool.fetchrow(
            """
            SELECT provider, external_id, status, scopes, last_synced_at, last_sync_error,
                   created_at
            FROM public.crm_connections WHERE tenant_id = $1::uuid AND provider = 'HUBSPOT'
            """,
            tenant_id,
        )
        return dict(row) if row else None

    async def active(self, tenant_id: str) -> dict[str, Any] | None:
        """Return the id and the granted scopes of a working connection."""
        row = await self._pool.fetchrow(
            """
            SELECT id, scopes FROM public.crm_connections
            WHERE tenant_id = $1::uuid AND provider = 'HUBSPOT' AND status = 'ACTIVE'
            """,
            tenant_id,
        )
        return dict(row) if row else None

    async def tenant_of(self, hub_id: str) -> str | None:
        """Return the tenant that connected a HubSpot account."""
        found: str | None = await self._pool.fetchval(
            """
            SELECT tenant_id::text FROM public.crm_connections
            WHERE external_id = $1 AND provider = 'HUBSPOT' AND status = 'ACTIVE'
            """,
            hub_id,
        )
        return found

    async def disconnect(self, tenant_id: str) -> bool:
        """Stop syncing and delete the tokens. Imported data is kept."""
        found = await self._pool.fetchval(
            """
            UPDATE public.crm_connections
            SET status = 'DISCONNECTED', access_token = '', refresh_token = '', updated_at = NOW()
            WHERE tenant_id = $1::uuid AND provider = 'HUBSPOT' AND status <> 'DISCONNECTED'
            RETURNING TRUE
            """,
            tenant_id,
        )
        return bool(found)

    async def request_sync(self, hub_ids: list[str]) -> int:
        """Bring forward the next sync of these HubSpot accounts. Returns how many exist."""
        rows = await self._pool.fetch(
            """
            UPDATE public.crm_connections SET sync_due_at = LEAST(sync_due_at, NOW())
            WHERE provider = 'HUBSPOT' AND status = 'ACTIVE' AND external_id = ANY($1::text[])
            RETURNING id
            """,
            hub_ids,
        )
        return len(rows)

    async def claim_due(self) -> dict[str, Any] | None:
        """Reserve one connection that is due, so that two workers do not sync it twice."""
        row = await self._pool.fetchrow(
            """
            UPDATE public.crm_connections
            SET sync_lease_until = NOW() + $1::interval, sync_due_at = NOW() + $2::interval
            WHERE id = (
                SELECT id FROM public.crm_connections
                WHERE provider = 'HUBSPOT' AND status = 'ACTIVE' AND sync_due_at <= NOW()
                  AND (sync_lease_until IS NULL OR sync_lease_until < NOW())
                ORDER BY sync_due_at LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING id, tenant_id::text AS tenant_id, external_id
            """,
            _LEASE,
            SYNC_INTERVAL,
        )
        return dict(row) if row else None

    async def finish(self, connection_id: uuid.UUID, error: str | None) -> None:
        """Release the reservation and record the result."""
        await self._pool.execute(
            """
            UPDATE public.crm_connections
            SET sync_lease_until = NULL, last_sync_error = $2,
                last_synced_at = CASE WHEN $2::text IS NULL THEN NOW() ELSE last_synced_at END
            WHERE id = $1
            """,
            connection_id,
            error,
        )

    async def access_token(
        self, connection_id: uuid.UUID, oauth: HubSpotOAuth, renew: bool = False
    ) -> str:
        """Return a valid access token and refresh it when it is close to its end.

        Raises:
            ReconnectRequiredError: If the connection was removed or HubSpot
                refuses the refresh token.
        """
        refused = False
        async with self._pool.acquire() as conn, conn.transaction():
            # The row lock makes concurrent callers share one refresh
            row = await conn.fetchrow(
                """
                SELECT access_token, refresh_token, token_expires_at, status
                FROM public.crm_connections WHERE id = $1 FOR UPDATE
                """,
                connection_id,
            )
            if row is None or row["status"] != "ACTIVE":
                raise ReconnectRequiredError("The connection is not active")
            if not renew and row["token_expires_at"] > datetime.now(UTC) + _RENEW_BEFORE:
                return self._secrets.decrypt(row["access_token"])
            try:
                tokens = await oauth.refresh(self._secrets.decrypt(row["refresh_token"]))
            except HubSpotError as exc:
                if exc.status is None or exc.status == 429 or exc.status >= 500:
                    raise
                refused = True
                await conn.execute(
                    """
                    UPDATE public.crm_connections
                    SET status = 'NEEDS_RECONNECT', updated_at = NOW() WHERE id = $1
                    """,
                    connection_id,
                )
            else:
                await conn.execute(
                    """
                    UPDATE public.crm_connections
                    SET access_token = $2, refresh_token = $3, token_expires_at = $4,
                        updated_at = NOW()
                    WHERE id = $1
                    """,
                    connection_id,
                    self._secrets.encrypt(tokens.access_token),
                    self._secrets.encrypt(tokens.refresh_token),
                    tokens.expires_at,
                )
        if refused:
            raise ReconnectRequiredError("HubSpot no longer accepts the connection")
        return tokens.access_token
