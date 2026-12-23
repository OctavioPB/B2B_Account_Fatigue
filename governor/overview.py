"""What the Governor page shows."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from governor.reconcile import bypasses
from governor.rules import WINDOW, account_limit
from governor.service import current_mode
from scoring.models import FatigueSeverity
from scoring.playbook import load_playbook

_ROWS = 25

_BUDGETS_SQL = """
    WITH used AS (
        SELECT account_id, CASE WHEN channel = 'PHONE' THEN 2 ELSE 1 END AS units
        FROM fct_outreach_touch t
        WHERE direction = 'OUTBOUND' AND touch_type <> 'MEETING_HELD'
          AND occurred_at > $1 AND occurred_at <= $2
          AND NOT EXISTS (SELECT 1 FROM governor_reservations r WHERE r.event_id = t.event_id)
        UNION ALL
        SELECT account_id, units FROM governor_reservations
        WHERE (state = 'CONFIRMED' AND contact_at > $1)
           OR (state = 'RESERVED' AND expires_at > $2)
    )
    SELECT a.domain, SUM(u.units)::float8 AS used, f.severity, p.paused_until
    FROM used u JOIN accounts a ON a.id = u.account_id AND a.is_active
    LEFT JOIN LATERAL (
        SELECT severity::text AS severity FROM account_fatigue_scores
        WHERE account_id = a.id AND computed_at > $2::timestamptz - INTERVAL '1 day'
        ORDER BY computed_at DESC LIMIT 1) f ON TRUE
    LEFT JOIN LATERAL (
        SELECT MAX(expires_at) AS paused_until FROM account_cooldowns
        WHERE entity_type = 'account' AND entity_id = a.id AND cleared_at IS NULL
          AND expires_at > $2) p ON TRUE
    GROUP BY a.id, f.severity, p.paused_until
"""

_DECISIONS_SQL = """
    SELECT id::text, created_at, operation, actor, COALESCE(s.name, d.actor) AS sender,
           account_domain, channel, purpose, rule_id, reason, evaluated, decision, retry_at,
           override_reason
    FROM (SELECT * FROM governor_decisions WHERE created_at > $1 AND {condition}
          ORDER BY created_at DESC LIMIT $2) d
    LEFT JOIN (SELECT id AS sid, name FROM governor_senders) s ON s.sid = d.sender_id
    ORDER BY created_at DESC
"""


async def overview(conn: Any, now: datetime) -> dict[str, Any]:
    """Return the last 7 days: budgets, conflicts, overrides and bypasses."""
    since = now - WINDOW
    playbook = (await load_playbook(conn)).playbook
    totals = await conn.fetchrow(
        """
        SELECT COUNT(*) FILTER (WHERE operation = 'RESERVE') AS requests,
               COUNT(*) FILTER (WHERE operation = 'RESERVE' AND evaluated = 'ALLOW')
                   AS within_limits,
               COUNT(*) FILTER (WHERE operation = 'RESERVE' AND evaluated = 'DELAY') AS delayed,
               COUNT(*) FILTER (WHERE operation = 'RESERVE' AND evaluated = 'DENY') AS denied,
               COUNT(*) FILTER (WHERE operation = 'OVERRIDE') AS overrides,
               COUNT(*) FILTER (WHERE operation = 'RESERVE' AND rule_id = 'essential_purpose')
                   AS essential
        FROM governor_decisions WHERE created_at > $1
        """,
        since,
    )
    budgets = []
    for r in await conn.fetch(_BUDGETS_SQL, since, now):
        severity = FatigueSeverity(r["severity"]) if r["severity"] else None
        limit = account_limit(playbook, severity)
        budgets.append(
            {
                "account_domain": r["domain"],
                "units_used": r["used"],
                "units_limit": limit,
                "paused_until": r["paused_until"],
            }
        )
    budgets.sort(key=lambda b: (-b["units_used"] / b["units_limit"], b["account_domain"]))
    upcoming = await conn.fetch(
        """
        SELECT r.id::text, d.account_domain, d.channel, d.purpose,
               COALESCE(s.name, d.actor) AS sender, r.created_at, r.expires_at
        FROM governor_reservations r JOIN governor_decisions d ON d.id = r.id
        LEFT JOIN governor_senders s ON s.id = d.sender_id
        WHERE r.state = 'RESERVED' AND r.expires_at > $1
        ORDER BY r.expires_at LIMIT $2
        """,
        now,
        _ROWS,
    )
    conflicts = _DECISIONS_SQL.format(
        condition="operation = 'RESERVE' AND evaluated IN ('DELAY', 'DENY')"
    )
    overrides = _DECISIONS_SQL.format(condition="operation = 'OVERRIDE'")
    return {
        "mode": await current_mode(conn),
        "since": since,
        **dict(totals),
        "budgets": budgets[:_ROWS],
        "upcoming": [dict(r) for r in upcoming],
        "conflicts": [dict(r) for r in await conn.fetch(conflicts, since, _ROWS)],
        "override_list": [dict(r) for r in await conn.fetch(overrides, since, _ROWS)],
        "bypasses": await bypasses(conn, now, limit=_ROWS),
    }
