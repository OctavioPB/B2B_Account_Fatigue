"""Regular check of who has access. An auditor asks for proof that it happened."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import asyncpg

REVIEW_EVERY = timedelta(days=90)
_UNUSED = timedelta(days=90)
_INVITE_WAIT = timedelta(days=14)


class ReviewOutdatedError(RuntimeError):
    """The access changed after the reviewer loaded the list."""


def findings(person: dict[str, Any], now: datetime) -> list[str]:
    """Return what the reviewer should look at: ``UNUSED`` or ``NEVER_SIGNED_IN``."""
    last = person["last_login_at"]
    if last is None:
        return ["NEVER_SIGNED_IN"] if now - person["created_at"] > _INVITE_WAIT else []
    return ["UNUSED"] if now - last > _UNUSED else []


async def _people(conn: Any, tenant_id: str) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT id::text, name, email, role, last_login_at, created_at FROM public.users "
        "WHERE tenant_id = $1::uuid AND is_active ORDER BY name, id",
        tenant_id,
    )
    return [dict(r) for r in rows]


async def review_state(pool: asyncpg.Pool, tenant_id: str, now: datetime) -> dict[str, Any]:
    """Return the people with access, and when the last review was."""
    async with pool.acquire() as conn:
        people = await _people(conn, tenant_id)
        history = await conn.fetch(
            "SELECT r.created_at, u.name AS reviewed_by, jsonb_array_length(r.people) AS people "
            "FROM public.access_reviews r JOIN public.users u ON u.id = r.reviewed_by "
            "WHERE r.tenant_id = $1::uuid ORDER BY r.created_at DESC LIMIT 12",
            tenant_id,
        )
    last = history[0]["created_at"] if history else None
    return {
        "people": [{**p, "findings": findings(p, now)} for p in people],
        "history": [dict(r) for r in history],
        "is_due": last is None or now - last > REVIEW_EVERY,
    }


async def confirm_review(
    pool: asyncpg.Pool, tenant_id: str, user_id: str, seen: Mapping[str, str]
) -> None:
    """Store that the access is right.

    Args:
        pool: Database connections.
        tenant_id: The tenant.
        user_id: The administrator.
        seen: Role by user id, as the administrator saw it.

    Raises:
        ReviewOutdatedError: If the access is different now.
    """
    async with pool.acquire() as conn, conn.transaction():
        # Nobody can change access between the comparison and the record
        await conn.execute(
            "SELECT 1 FROM public.users WHERE tenant_id = $1::uuid FOR SHARE", tenant_id
        )
        people = await _people(conn, tenant_id)
        if {p["id"]: p["role"] for p in people} != seen:
            raise ReviewOutdatedError("Access changed in the meantime. Check the list again")
        kept = [
            {
                "id": p["id"],
                "role": p["role"],
                "last_login_at": p["last_login_at"] and p["last_login_at"].isoformat(),
            }
            for p in people
        ]
        await conn.execute(
            "INSERT INTO public.access_reviews (tenant_id, reviewed_by, people) "
            "VALUES ($1::uuid, $2::uuid, $3::jsonb)",
            tenant_id,
            user_id,
            json.dumps(kept),
        )
