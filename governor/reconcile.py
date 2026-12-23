"""Compares the contact history with reservations (ADR 0009).

A contact without a reservation bypassed the Governor. It still uses the
account's budget.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

# Clocks differ slightly between systems
_BEFORE = timedelta(minutes=1)
_AFTER = timedelta(hours=48)
# Contacts arrive in batches, so a new one may still find its reservation
_GRACE = timedelta(hours=1)
_LOOKBACK = timedelta(days=14)

_MATCH_SQL = """
    WITH candidates AS (
        SELECT r.id, t.event_id, t.occurred_at,
               abs(extract(epoch FROM t.occurred_at - COALESCE(r.contact_at, r.created_at))) AS gap
        FROM governor_reservations r
        JOIN fct_outreach_touch t
          ON t.account_id = r.account_id AND t.channel = r.channel AND t.direction = 'OUTBOUND'
         AND t.touch_type <> 'MEETING_HELD'
         AND (r.member_id IS NULL OR t.member_id IS NULL OR r.member_id = t.member_id)
         AND t.occurred_at BETWEEN COALESCE(r.contact_at, r.created_at) - $2::interval
                               AND COALESCE(r.contact_at, r.created_at) + $3::interval
         -- A contact that was known before cannot be the one that was reserved, unless the
         -- reservation records a past contact. Otherwise it would free budget.
         AND (t.ingested_at > r.created_at OR r.contact_at < r.created_at)
        WHERE r.event_id IS NULL AND r.state <> 'RELEASED' AND r.created_at > $1
          AND ($4::uuid IS NULL OR r.account_id = $4::uuid)
          AND NOT EXISTS (SELECT 1 FROM governor_reservations o WHERE o.event_id = t.event_id)
    ), per_reservation AS (
        SELECT DISTINCT ON (id) * FROM candidates ORDER BY id, gap, event_id
    ), pairs AS (
        SELECT DISTINCT ON (event_id) * FROM per_reservation ORDER BY event_id, gap, id
    )
    UPDATE governor_reservations r
    SET event_id = p.event_id, state = 'CONFIRMED', contact_at = p.occurred_at
    FROM pairs p WHERE r.id = p.id
"""


async def match_contacts(conn: Any, now: datetime, account_id: str | None = None) -> int:
    """Link contacts to their reservations, closest in time first.

    A reservation whose contact is in the CRM counts as confirmed, even if its
    sender never said so.

    Args:
        conn: A tenant connection.
        now: Time of the run.
        account_id: Only this account. Every account if not given.

    Returns:
        Number of new links.
    """
    total = 0
    while True:
        status = await conn.execute(_MATCH_SQL, now - _LOOKBACK, _BEFORE, _AFTER, account_id)
        found = int(status.split()[-1])
        if not found:
            return total
        total += found


_BYPASS_FILTER = """
    t.direction = 'OUTBOUND' AND t.touch_type <> 'MEETING_HELD'
    AND t.occurred_at > GREATEST($1, (SELECT MIN(created_at) FROM governor_senders))
    AND t.ingested_at < $2
    AND NOT EXISTS (SELECT 1 FROM governor_reservations r WHERE r.event_id = t.event_id)
"""


async def bypasses(conn: Any, now: datetime, days: int = 7, limit: int = 50) -> dict[str, Any]:
    """Return the contacts without a reservation since the first sender was registered."""
    window = (now - timedelta(days=days), now - _GRACE)
    # GREATEST ignores a missing date, so say explicitly that nothing is registered
    if not await conn.fetchval("SELECT EXISTS (SELECT 1 FROM governor_senders)"):
        return {"total": 0, "contacts": 0, "by_sender": [], "examples": []}
    contacts = await conn.fetchval(
        """
        SELECT COUNT(*) FROM fct_outreach_touch t
        WHERE t.direction = 'OUTBOUND' AND t.touch_type <> 'MEETING_HELD'
          AND t.occurred_at > GREATEST($1, (SELECT MIN(created_at) FROM governor_senders))
          AND t.ingested_at < $2
        """,
        *window,
    )
    by_sender = await conn.fetch(
        f"""
        SELECT t.sender_system, t.sender_type, COUNT(*) AS contacts,
               COUNT(DISTINCT t.account_id) AS accounts
        FROM fct_outreach_touch t WHERE {_BYPASS_FILTER}
        GROUP BY 1, 2 ORDER BY contacts DESC
        """,  # noqa: S608 - built from the constant above
        *window,
    )
    examples = await conn.fetch(
        f"""
        SELECT t.account_domain, t.channel, t.sender_system, t.sender_type, t.occurred_at,
               m.title AS role
        FROM fct_outreach_touch t LEFT JOIN committee_members m ON m.id = t.member_id
        WHERE {_BYPASS_FILTER} ORDER BY t.occurred_at DESC LIMIT $3
        """,  # noqa: S608 - built from the constant above
        *window,
        limit,
    )
    return {
        "total": sum(r["contacts"] for r in by_sender),
        "contacts": contacts,
        "by_sender": [dict(r) for r in by_sender],
        "examples": [dict(r) for r in examples],
    }
