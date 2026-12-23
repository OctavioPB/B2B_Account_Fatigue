"""Guided setup: what a new customer still has to do before the scores mean something."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from storage.tenancy import TenantDatabase

#: With a larger share, many contacts are missing from the scores
MAX_UNMATCHED = 0.2
#: The priority list needs amounts
MIN_WITH_AMOUNT = 0.5
MIN_CONTACTS = 50


def steps(facts: dict[str, Any], connection: str | None, now: datetime) -> list[dict[str, Any]]:
    """Return each step with its state: ``DONE``, ``RUNNING``, ``PROBLEM`` or ``OPEN``."""
    imports = facts["imports"]
    if "FAILED" in imports:
        imported = "PROBLEM"
    elif "RUNNING" in imports:
        imported = "RUNNING"
    elif imports:
        imported = "DONE"
    else:
        imported = "RUNNING" if connection == "ACTIVE" else "OPEN"

    accounts, unmatched = facts["accounts"], facts["unmatched"]
    signals = facts["matched"] + unmatched
    matched = "DONE" if accounts else "OPEN"
    if signals and unmatched / signals > MAX_UNMATCHED:
        matched = "PROBLEM"

    deals, with_amount = facts["deals"], facts["deals_with_amount"]
    amounts = "OPEN"
    if deals:
        amounts = "DONE" if with_amount / deals >= MIN_WITH_AMOUNT else "PROBLEM"

    scored = facts["scored_at"]
    is_fresh = scored is not None and (now - scored).total_seconds() < 86_400
    scores = "DONE" if is_fresh else ("PROBLEM" if scored else "RUNNING" if accounts else "OPEN")
    crm = {"ACTIVE": "DONE", "NEEDS_RECONNECT": "PROBLEM"}.get(connection or "", "OPEN")
    people = "OPEN"
    if facts["people"] > 1:
        people = "DONE" if facts["people_ready"] > 1 else "RUNNING"
    return [
        {"key": "CRM", "state": crm, "count": None, "total": None},
        {"key": "IMPORT", "state": imported, "count": facts["contacts"], "total": None},
        {"key": "ACCOUNTS", "state": matched, "count": unmatched, "total": signals},
        {"key": "AMOUNTS", "state": amounts, "count": with_amount, "total": deals},
        {"key": "SCORES", "state": scores, "count": facts["scored"], "total": accounts},
        {
            "key": "REPORT",
            "state": "DONE" if facts["contacts"] >= MIN_CONTACTS else "OPEN",
            "count": facts["contacts"],
            "total": MIN_CONTACTS,
        },
        {
            "key": "PEOPLE",
            "state": people,
            "count": facts["people_ready"],
            "total": facts["people"],
        },
    ]


async def setup_state(
    db: TenantDatabase,
    connection: str | None,
    people: dict[str, int],
    now: datetime,
) -> dict[str, Any]:
    """Return the steps of a tenant.

    Args:
        db: The tenant's database.
        connection: State of the CRM connection.
        people: Number of ``people`` with access and ``people_ready`` with a password.
        now: Current time.
    """
    async with db.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT ARRAY(SELECT status FROM import_progress) AS imports,
                   (SELECT COUNT(*) FROM accounts WHERE is_active) AS accounts,
                   (SELECT COUNT(*) FROM fct_outreach_touch) AS matched,
                   (SELECT COUNT(*) FROM fct_outreach_touch
                    WHERE direction = 'OUTBOUND') AS contacts,
                   (SELECT COUNT(*) FROM resolution_quarantine
                    WHERE status = 'PENDING') AS unmatched,
                   (SELECT COUNT(*) FROM v_current_deals WHERE result = 'OPEN') AS deals,
                   (SELECT COUNT(*) FROM v_current_deals
                    WHERE result = 'OPEN' AND amount_usd > 0) AS deals_with_amount,
                   (SELECT MAX(computed_at) FROM account_fatigue_scores) AS scored_at,
                   (SELECT COUNT(DISTINCT account_id) FROM account_fatigue_scores
                    WHERE computed_at > $1::timestamptz - INTERVAL '1 day') AS scored
            """,
            now,
        )
    found = steps({**dict(row), **people}, connection, now)
    return {"steps": found, "is_complete": all(s["state"] == "DONE" for s in found)}
