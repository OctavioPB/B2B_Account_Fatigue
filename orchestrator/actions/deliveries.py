"""Queue of messages to other systems. Each one is stored before it is sent.

What to send is found by reading what the jobs and people stored, so a crash loses
nothing, and the unique key of a message prevents a second copy.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from orchestrator.actions.settings import IntegrationSettings
from orchestrator.models import ActionType

MAX_ATTEMPTS = 6  # about 3 hours in total
_LEASE = timedelta(minutes=5)
_MAX_AGE = timedelta(days=1)
_SUMMARY_HOUR = 8
#: The other actions are routine, and a channel with too many messages is muted
ALERTED = (
    ActionType.COOLDOWN,
    ActionType.DEAL_REVIEW,
    ActionType.EXEC_ESCALATION,
    ActionType.PRICING_TRIGGER,
)


def last_week(now: datetime) -> datetime:
    """Return the Monday on which the last complete week began, in UTC."""
    today = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=today.weekday() + 7)


async def enqueue(conn: Any, settings: IntegrationSettings, now: datetime) -> None:
    """Add what is new since the tenant turned each message on. Safe to repeat."""
    if settings.slack_alerts_since and settings.slack_channel:
        await conn.execute(
            """
            INSERT INTO action_deliveries (destination, key)
            SELECT 'SLACK_ALERT', id::text FROM next_best_actions
            WHERE is_active AND expires_at > $2 AND created_at >= GREATEST($1::timestamptz, $3)
              AND action_type::text = ANY($4::text[])
            ON CONFLICT DO NOTHING
            """,
            settings.slack_alerts_since,
            now,
            now - _MAX_AGE,
            [a.value for a in ALERTED],
        )
    if settings.hubspot_tasks_since:
        # A pause is not a task. HubSpot shows it as the company's status
        await conn.execute(
            """
            INSERT INTO action_deliveries (destination, key)
            SELECT DISTINCT 'HUBSPOT_TASK', n.id::text
            FROM nba_events e JOIN next_best_actions n ON n.id = e.action_id
            WHERE e.event_type IN ('ACCEPTED', 'CHANGED') AND n.action_type <> 'COOLDOWN'
              AND e.created_at >= GREATEST($1::timestamptz, $2)
            ON CONFLICT DO NOTHING
            """,
            settings.hubspot_tasks_since,
            now - _MAX_AGE,
        )
    # An approval is a request by itself, so this needs no other switch
    await conn.execute(
        """
        INSERT INTO action_deliveries (destination, key)
        SELECT 'HUBSPOT_AGENT_TASK', id::text FROM agent_proposals
        WHERE kind = 'CRM_TASK' AND state = 'approved' ON CONFLICT DO NOTHING
        """
    )
    # Only on Monday, so that turning the summary on later does not send an old one
    if now.weekday() == 0 and now.hour >= _SUMMARY_HOUR:
        week = last_week(now).date().isoformat()
        rows = [("EMAIL_SUMMARY", f"{week}:{user}") for user in settings.summary_user_ids]
        if settings.slack_summary and settings.slack_channel:
            rows.append(("SLACK_SUMMARY", week))
        await conn.executemany(
            "INSERT INTO action_deliveries (destination, key) VALUES ($1, $2) "
            "ON CONFLICT DO NOTHING",
            rows,
        )


async def claim(conn: Any, now: datetime, limit: int = 20) -> list[dict[str, Any]]:
    """Reserve the messages that are due, so two workers do not send the same one."""
    rows = await conn.fetch(
        """
        UPDATE action_deliveries
        SET attempts = attempts + 1, next_attempt_at = $1::timestamptz + $2::interval
        WHERE id IN (SELECT id FROM action_deliveries
                     WHERE state = 'PENDING' AND next_attempt_at <= $1
                     ORDER BY next_attempt_at LIMIT $3 FOR UPDATE SKIP LOCKED)
        RETURNING id, destination, key, attempts
        """,
        now,
        _LEASE,
        limit,
    )
    return [dict(r) for r in rows]


async def finish(
    conn: Any,
    delivery: dict[str, Any],
    now: datetime,
    external_id: str | None = None,
    error: str | None = None,
    is_final: bool = False,
) -> str:
    """Record the result, and plan the next attempt after a failure. Returns the state."""
    attempts = delivery["attempts"]
    if error is None:
        state = "SENT"
    else:
        state = "FAILED" if is_final or attempts >= MAX_ATTEMPTS else "PENDING"
    await conn.execute(
        """
        UPDATE action_deliveries
        SET state = $2, external_id = $3, error = $4, next_attempt_at = $5,
            sent_at = CASE WHEN $2 = 'SENT' THEN $6::timestamptz END
        WHERE id = $1
        """,
        delivery["id"],
        state,
        external_id,
        error and error[:500],
        now + timedelta(seconds=min(60 * 3 ** (attempts - 1), 7200)),
        now,
    )
    return state
