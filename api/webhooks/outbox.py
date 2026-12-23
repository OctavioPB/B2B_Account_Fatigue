"""Webhook outbox: turns stored changes into deliveries and sends them.

Events are found by reading what the jobs stored, not by calling the outbox from
the jobs. A crash between the two therefore loses nothing: the next run finds the
same events and stores each one once per webhook.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import asyncpg
import httpx

from api.webhooks.dispatcher import WebhookTarget, _build_payload, _deliver_once, _sign_payload
from storage.crypto import EncryptionError, SecretBox
from storage.tenancy import Tenant, TenantDatabase

logger = logging.getLogger(__name__)

LOOKBACK = timedelta(days=2)
MAX_ATTEMPTS = 8  # about 4 hours in total
_LEASE = timedelta(minutes=2)

# Every row: a stable event id, the type, the time and the data to send
_EVENTS_SQL = """
    SELECT 'nba.created:' || id AS event_id, 'nba.created' AS event_type, created_at AS at,
           jsonb_build_object('id', id, 'account_domain', account_domain,
               'action_type', action_type, 'priority', priority, 'rationale', rationale,
               'expires_at', expires_at) AS data
    FROM next_best_actions WHERE created_at >= $1
    UNION ALL
    SELECT 'nba.superseded:' || o.id, 'nba.superseded', n.created_at,
           jsonb_build_object('id', o.id, 'account_domain', o.account_domain,
               'action_type', o.action_type, 'superseded_by', n.id)
    FROM next_best_actions o JOIN next_best_actions n ON n.id = o.superseded_by
    WHERE n.created_at >= $1
    UNION ALL
    SELECT 'cooldown.set:' || id, 'cooldown.set', created_at,
           jsonb_build_object('account_domain', account_domain, 'severity', severity,
               'expires_at', expires_at)
    FROM account_cooldowns WHERE entity_type = 'account' AND created_at >= $1
    UNION ALL
    SELECT 'cooldown.cleared:' || c.id, 'cooldown.cleared', c.expires_at,
           jsonb_build_object('account_domain', c.account_domain, 'severity', c.severity)
    FROM account_cooldowns c
    WHERE c.entity_type = 'account' AND c.cleared_at IS NULL
      AND c.expires_at BETWEEN $1 AND NOW()
    UNION ALL
    SELECT 'fatigue:' || id, 'fatigue.' || lower(severity::text), computed_at,
           jsonb_build_object('account_domain', account_domain, 'score', score,
               'severity', severity)
    FROM (SELECT *, LAG(severity) OVER (PARTITION BY account_id ORDER BY computed_at) AS previous
          FROM account_fatigue_scores WHERE computed_at >= $1 - INTERVAL '1 day') f
    WHERE severity IN ('HIGH', 'CRITICAL') AND severity IS DISTINCT FROM previous
      AND computed_at >= $1
    UNION ALL
    SELECT 'churn:' || id, 'churn.' || lower(risk_level::text), computed_at,
           jsonb_build_object('account_domain', account_domain, 'churn_probability', score,
               'risk_level', risk_level)
    FROM (SELECT *, LAG(risk_level) OVER (PARTITION BY account_id ORDER BY computed_at) AS previous
          FROM account_scores
          WHERE score_type = 'CHURN' AND computed_at >= $1 - INTERVAL '1 day') s
    WHERE risk_level IN ('HIGH', 'CRITICAL') AND risk_level IS DISTINCT FROM previous
      AND computed_at >= $1
"""


async def enqueue_events(pool: asyncpg.Pool, db: TenantDatabase) -> int:
    """Queue recent changes for the webhooks subscribed to them. Safe to repeat.

    Returns:
        Number of new deliveries.
    """
    tenant: Tenant = db.tenant
    async with db.acquire() as conn:
        events = await conn.fetch(_EVENTS_SQL, datetime.now(UTC) - LOOKBACK)
    if not events:
        return 0
    # A new webhook does not receive events from before it was registered
    rows = await pool.fetch(
        """
        INSERT INTO public.webhook_delivery_log
            (webhook_id, tenant_id, event_type, event_id, payload)
        SELECT w.id, w.tenant_id, e.event_type::public.webhook_event_type, e.event_id,
               jsonb_build_object('occurred_at', e.at, 'data', e.data::jsonb)
        FROM unnest($2::text[], $3::text[], $4::timestamptz[], $5::text[])
             AS e (event_id, event_type, at, data)
        JOIN public.webhook_registrations w
          ON w.tenant_id = $1::uuid AND w.is_active AND e.at >= w.created_at
         AND e.event_type::public.webhook_event_type = ANY (w.event_types)
        ON CONFLICT (webhook_id, event_id) DO NOTHING
        RETURNING id
        """,
        tenant.id,
        [e["event_id"] for e in events],
        [e["event_type"] for e in events],
        [e["at"] for e in events],
        [e["data"] for e in events],
    )
    return len(rows)


async def is_public_url(url: str) -> bool:
    """Return True if every address of the host is on the public internet.

    Stops a webhook from reaching internal services or cloud metadata.
    """
    host = urlsplit(url).hostname
    if not host:
        return False
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(found) and all(ipaddress.ip_address(f[4][0]).is_global for f in found)


async def deliver_due(
    pool: asyncpg.Pool,
    secrets: SecretBox,
    client: httpx.AsyncClient,
    limit: int = 50,
) -> dict[str, int]:
    """Send the deliveries that are due and schedule retries for the ones that fail.

    Several workers can run at once: each delivery is claimed for a short time.
    """
    rows = await pool.fetch(
        """
        UPDATE public.webhook_delivery_log d
        SET status = 'retrying', attempt_count = attempt_count + 1, last_attempt_at = NOW(),
            next_attempt_at = NOW() + $2::interval
        FROM public.webhook_registrations w
        WHERE w.id = d.webhook_id AND d.id IN (
            SELECT id FROM public.webhook_delivery_log
            WHERE status IN ('pending', 'retrying') AND next_attempt_at <= NOW()
              AND event_id IS NOT NULL
            ORDER BY next_attempt_at LIMIT $1 FOR UPDATE SKIP LOCKED)
        RETURNING d.id, d.webhook_id, d.tenant_id, d.event_type::text AS event_type, d.event_id,
                  d.payload::text AS payload, d.attempt_count, w.target_url, w.secret, w.is_active
        """,
        limit,
        _LEASE,
    )
    outcomes = await asyncio.gather(*(_deliver(pool, secrets, client, r) for r in rows))
    return {name: outcomes.count(name) for name in ("success", "retrying", "failed")}


async def _deliver(
    pool: asyncpg.Pool, secrets: SecretBox, client: httpx.AsyncClient, row: Any
) -> str:
    http_status: int | None = None
    error: str | None
    if not row["is_active"]:
        success, error, final = False, "The webhook was removed", True
    elif not await is_public_url(row["target_url"]):
        success, error, final = False, "The host does not resolve to a public address", False
    else:
        try:
            secret = secrets.decrypt(row["secret"])
        except EncryptionError as exc:
            success, error, final = False, str(exc), True
        else:
            stored = json.loads(row["payload"])
            target = WebhookTarget(str(row["webhook_id"]), row["target_url"], secret, [])
            body = _build_payload(
                row["event_type"],
                str(row["tenant_id"]),
                stored["data"],
                occurred_at=stored["occurred_at"],
                event_id=row["event_id"],
            )
            success, http_status, error = await _deliver_once(
                client, target, body, _sign_payload(body, secret)
            )
            final = False

    attempts = row["attempt_count"]
    status = "success" if success else "failed" if final or attempts >= MAX_ATTEMPTS else "retrying"
    delay = timedelta(seconds=min(30 * 4 ** (attempts - 1), 3600))
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE public.webhook_delivery_log
            SET status = $2::public.webhook_delivery_status, http_status = $3, error_detail = $4,
                delivered_at = CASE WHEN $2 = 'success' THEN NOW() END,
                next_attempt_at = NOW() + $5::interval
            WHERE id = $1
            """,
            row["id"],
            status,
            http_status,
            error,
            delay,
        )
        await conn.execute(
            """
            UPDATE public.webhook_registrations
            SET last_triggered_at = NOW(),
                failure_count   = CASE WHEN $2 THEN 0 ELSE failure_count + 1 END,
                last_success_at = CASE WHEN $2 THEN NOW() ELSE last_success_at END,
                last_failure_at = CASE WHEN $2 THEN last_failure_at ELSE NOW() END
            WHERE id = $1
            """,
            row["webhook_id"],
            success,
        )
    return status
