"""Register of the agents and tools that may ask to contact accounts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from governor.rules import Channel, Purpose

CREDENTIAL_DAYS = 365

_COLUMNS = (
    "id::text, name, kind, channels, purposes, daily_limit, rate_limit_rpm, credential_version, "
    "is_active, created_by, created_at"
)


async def list_senders(conn: Any, now: datetime) -> list[dict[str, Any]]:
    """Return every sender with its activity in the last 7 days."""
    rows = await conn.fetch(
        f"""
        SELECT {", ".join(f"s.{c.strip()}" for c in _COLUMNS.split(","))},
               COUNT(d.id) FILTER (WHERE d.operation = 'RESERVE') AS requests_7d,
               COUNT(d.id) FILTER (WHERE d.operation = 'RESERVE' AND d.evaluated = 'ALLOW')
                   AS within_limits_7d,
               COUNT(d.id) FILTER (WHERE d.rule_id = 'essential_purpose') AS essential_7d,
               MAX(d.created_at) AS last_request_at
        FROM governor_senders s
        LEFT JOIN governor_decisions d ON d.sender_id = s.id AND d.created_at > $1
        GROUP BY s.id ORDER BY s.is_active DESC, s.name
        """,  # noqa: S608 - built from the constant above
        now - timedelta(days=7),
    )
    return [dict(r) for r in rows]


async def register_sender(
    conn: Any,
    name: str,
    kind: str,
    channels: list[Channel],
    purposes: list[Purpose],
    daily_limit: int | None,
    rate_limit_rpm: int,
    created_by: str,
) -> dict[str, Any] | None:
    """Add a sender. Returns None if the name is taken."""
    row = await conn.fetchrow(
        f"""
        INSERT INTO governor_senders (name, kind, channels, purposes, daily_limit, rate_limit_rpm,
                                      created_by)
        VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (name) DO NOTHING RETURNING {_COLUMNS}
        """,  # noqa: S608 - built from the constant above
        name,
        kind,
        sorted({c.value for c in channels}),
        sorted({p.value for p in purposes}),
        daily_limit,
        rate_limit_rpm,
        created_by,
    )
    return dict(row) if row else None


async def set_active(conn: Any, sender_id: str, is_active: bool) -> dict[str, Any] | None:
    """Revoke or restore a sender. Takes effect on its next request."""
    row = await conn.fetchrow(
        f"UPDATE governor_senders SET is_active = $2 WHERE id = $1::uuid RETURNING {_COLUMNS}",  # noqa: S608
        sender_id,
        is_active,
    )
    return dict(row) if row else None


async def renew_credential(conn: Any, sender_id: str) -> dict[str, Any] | None:
    """Make every earlier credential of a sender invalid."""
    row = await conn.fetchrow(
        f"""
        UPDATE governor_senders SET credential_version = credential_version + 1
        WHERE id = $1::uuid AND is_active RETURNING {_COLUMNS}
        """,  # noqa: S608 - built from the constant above
        sender_id,
    )
    return dict(row) if row else None


def issue_credential(tenant_id: str, sender: dict[str, Any], secret: str, algorithm: str) -> str:
    """Return a signed credential that works only for the Governor."""
    now = datetime.now(UTC)
    claims = {
        "sub": tenant_id,
        "sender": sender["id"],
        "name": sender["name"],
        "ver": sender["credential_version"],
        "rpm": sender["rate_limit_rpm"],
        "iat": now,
        "exp": now + timedelta(days=CREDENTIAL_DAYS),
    }
    return jwt.encode(claims, secret, algorithm=algorithm)
