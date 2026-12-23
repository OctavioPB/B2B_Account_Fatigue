"""Committee map: which departments of an account harmoni knows, and how the contact stands.

People appear by role. The map has no names or addresses.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from agents.evidence import REPLIES, department, role
from storage.tenancy import TenantDatabase

_RECENT = timedelta(days=60)
#: Departments that usually decide about a purchase
EXPECTED = ("finance", "technology", "procurement", "legal")
_SENIOR = ("C_SUITE", "VP")


def state_of(person: dict[str, Any], now: datetime) -> str:
    """Return ``REACHED``, ``SILENT``, ``NOT_CONTACTED`` or ``UNREACHABLE``."""
    reply, bounce = person["last_reply"], person["last_bounce"]
    if bounce and (reply is None or reply < bounce):
        return "UNREACHABLE"
    if reply and now - reply <= _RECENT:
        return "REACHED"
    return "SILENT" if person["contacts"] else "NOT_CONTACTED"


async def committee_map(db: TenantDatabase, account_id: str, now: datetime) -> dict[str, Any]:
    """Return the known people per department, and the departments without anyone."""
    async with db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT m.title, m.seniority_level::text AS seniority,
                   COUNT(t.id) FILTER (WHERE t.direction = 'OUTBOUND'
                       AND t.occurred_at > $2::timestamptz - $3::interval) AS contacts,
                   MAX(t.occurred_at) FILTER (WHERE t.touch_type = ANY($4::text[])) AS last_reply,
                   MAX(t.occurred_at) FILTER (WHERE t.touch_type = 'BOUNCED') AS last_bounce
            FROM committee_members m
            LEFT JOIN fct_outreach_touch t ON t.member_id = m.id AND t.occurred_at <= $2
            WHERE m.account_id = $1::uuid AND m.is_active
            GROUP BY m.id ORDER BY m.role_weight DESC, m.id LIMIT 500
            """,
            account_id,
            now,
            _RECENT,
            list(REPLIES),
        )
    groups: dict[str | None, list[dict[str, Any]]] = {name: [] for name in EXPECTED}
    for row in rows:
        person = dict(row)
        groups.setdefault(department(person["title"]), []).append(
            {
                "role": role(person["title"], person["seniority"]),
                "is_senior": person["seniority"] in _SENIOR,
                "state": state_of(person, now),
                "contacts": person["contacts"],
                "last_reply": person["last_reply"],
            }
        )
    return {
        "days": _RECENT.days,
        "departments": [
            {"department": name, "is_expected": name in EXPECTED, "people": people}
            for name, people in sorted(
                groups.items(), key=lambda g: (g[0] is None, g[0] not in EXPECTED)
            )
        ],
    }
