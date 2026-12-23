"""What a tenant sends to other systems. Everything is off until an administrator turns it on."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class IntegrationSettings:
    """A tenant's choices. A time means "on, for what happens after it"."""

    slack_channel: str | None = None
    slack_alerts_since: datetime | None = None
    slack_summary: bool = False
    summary_user_ids: tuple[str, ...] = ()
    hubspot_tasks_since: datetime | None = None
    hubspot_state_since: datetime | None = None


async def load_settings(conn: Any) -> IntegrationSettings:
    """Return the tenant's settings."""
    row = await conn.fetchrow("SELECT * FROM integration_settings")
    if row is None:
        return IntegrationSettings()
    return IntegrationSettings(
        row["slack_channel"],
        row["slack_alerts_since"],
        row["slack_summary"],
        tuple(str(u) for u in row["summary_user_ids"]),
        row["hubspot_tasks_since"],
        row["hubspot_state_since"],
    )


async def save_settings(
    conn: Any,
    *,
    slack_channel: str | None,
    slack_alerts: bool,
    slack_summary: bool,
    summary_user_ids: list[str],
    hubspot_tasks: bool,
    hubspot_state: bool,
    updated_by: str,
) -> None:
    """Store the settings. Turning something on does not send what happened before."""
    await conn.execute(
        """
        INSERT INTO integration_settings AS s (slack_channel, slack_alerts_since, slack_summary,
            summary_user_ids, hubspot_tasks_since, hubspot_state_since, updated_by)
        VALUES ($1, CASE WHEN $2 THEN NOW() END, $3, $4::uuid[], CASE WHEN $5 THEN NOW() END,
                CASE WHEN $6 THEN NOW() END, $7)
        ON CONFLICT (only_row) DO UPDATE SET
            slack_channel = EXCLUDED.slack_channel,
            slack_alerts_since = CASE WHEN $2 THEN COALESCE(s.slack_alerts_since, NOW()) END,
            slack_summary = EXCLUDED.slack_summary,
            summary_user_ids = EXCLUDED.summary_user_ids,
            hubspot_tasks_since = CASE WHEN $5 THEN COALESCE(s.hubspot_tasks_since, NOW()) END,
            hubspot_state_since = CASE WHEN $6 THEN COALESCE(s.hubspot_state_since, NOW()) END,
            updated_by = EXCLUDED.updated_by, updated_at = NOW()
        """,
        slack_channel,
        slack_alerts,
        slack_summary,
        summary_user_ids,
        hubspot_tasks,
        hubspot_state,
        updated_by,
    )
