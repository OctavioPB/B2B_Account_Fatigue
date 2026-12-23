"""Weekly summary for leadership, by Slack and email."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any

from orchestrator.actions.hubspot import ACTION_LABELS
from orchestrator.models import ActionType
from pipelines.reports.value import count_figures
from storage.config import StorageSettings
from storage.tenancy import TenantDatabase

_FIGURES = {
    "contacts": "Contacts recorded",
    "recommendations": "New recommendations",
    "accepted": "Accepted",
    "rejected": "Rejected",
    "held_back": "Contacts held back by a limit",
    "overrides": "Limits overridden by a person",
    "opt_outs": "Opt-outs",
}
_LISTED = 5


async def weekly_summary(db: TenantDatabase, week_start: datetime) -> dict[str, Any]:
    """Return the week's figures, the week before, and the accounts that need a decision."""
    week = timedelta(days=7)
    names = tuple(_FIGURES)
    async with db.acquire() as conn:
        current = await count_figures(conn, names, week_start, week_start + week)
        before = await count_figures(conn, names, week_start - week, week_start)
        paused = await conn.fetchval(
            """
            SELECT COUNT(DISTINCT entity_id) FROM account_cooldowns
            WHERE entity_type = 'account' AND cleared_at IS NULL AND expires_at > NOW()
            """
        )
        waiting = await conn.fetch(
            """
            SELECT account_domain, action_type::text AS action_type FROM next_best_actions n
            WHERE is_active AND expires_at > NOW()
              AND action_type IN ('DEAL_REVIEW', 'EXEC_ESCALATION')
              AND NOT EXISTS (SELECT 1 FROM nba_events e WHERE e.action_id = n.id
                              AND e.event_type IN ('ACCEPTED', 'CHANGED', 'REJECTED'))
            ORDER BY priority, created_at LIMIT $1
            """,
            _LISTED,
        )
    return {
        "week_start": week_start,
        "figures": [(label, current[n], before[n]) for n, label in _FIGURES.items()],
        "paused": paused,
        "waiting": [
            (r["account_domain"], ACTION_LABELS[ActionType(r["action_type"])]) for r in waiting
        ],
    }


def as_text(summary: dict[str, Any], app_url: str) -> str:
    """Return the summary as plain text, for email and Slack."""
    lines = [
        f"harmoni, week of {summary['week_start']:%d %B %Y}",
        "",
        *(f"{label}: {now} (week before: {old})" for label, now, old in summary["figures"]),
        f"Accounts paused now: {summary['paused']}",
        "",
    ]
    if summary["waiting"]:
        lines += ["Waiting for a decision:"]
        lines += [f"- {domain}: {label}" for domain, label in summary["waiting"]]
    else:
        lines += ["No deal review or executive escalation is waiting for an answer."]
    lines += ["", "These are counts of what was recorded, not effects.", f"{app_url}/value"]
    return "\n".join(lines)


async def send_email(settings: StorageSettings, recipient: str, subject: str, text: str) -> None:
    """Send a plain-text email over an encrypted connection."""
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = settings.smtp_from, recipient, subject
    message.set_content(text)

    def _send() -> None:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
            server.starttls(context=ssl.create_default_context())
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(message)

    await asyncio.to_thread(_send)
