"""Priority list: where the team's time changes the most, and which accounts to leave alone.

    net value = deal amount × lower risk of losing it − cost of the time − fatigue cost

Accounts are sorted by net value and planned until the team's weekly hours are used.
Every part of the formula is returned, so each line can be checked by hand.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from orchestrator.models import ActionType
from pipelines.transforms.accounts import fetch_active_accounts
from pipelines.transforms.effects import latest_effects
from pipelines.transforms.nba import latest_scores
from scoring.playbook import Team, load_playbook
from storage.tenancy import TenantDatabase

#: Team hours that an action takes. Set by hand
HOURS = {
    ActionType.DEAL_REVIEW: 3.0,
    ActionType.EXEC_ESCALATION: 2.0,
    ActionType.PRICING_TRIGGER: 1.0,
    ActionType.ACCELERATE: 1.0,
    ActionType.RE_ENGAGE: 0.5,
    ActionType.NURTURE: 0.25,
}
#: Part of the risk that an action removes. Set by hand until it is measured
ASSUMED_REDUCTION = {
    ActionType.DEAL_REVIEW: 0.20,
    ActionType.EXEC_ESCALATION: 0.15,
    ActionType.PRICING_TRIGGER: 0.05,
    ActionType.ACCELERATE: 0.05,
    ActionType.RE_ENGAGE: 0.08,
    ActionType.NURTURE: 0.02,
}
#: Added risk of losing the deal by contacting an account with fatigue 100. Set by hand
CONTACT_HARM = 0.01
#: An unknown fatigue score is not a good one. This is where a pause would start
_UNKNOWN_FATIGUE = 60.0


@dataclass(frozen=True, slots=True)
class Candidate:
    """An account with an active recommendation."""

    domain: str
    name: str | None
    action: ActionType
    expires_at: datetime
    amount: float | None
    churn: float | None
    fatigue: float | None
    evidence: str | None = None
    is_accepted: bool = False


def value_of(c: Candidate, team: Team, measured: dict[ActionType, float]) -> dict[str, Any]:
    """Return every part of the formula for one account.

    Args:
        c: The account.
        team: Cost of an hour.
        measured: Lower risk by action, where it was measured.
    """
    amount, churn = c.amount or 0.0, c.churn or 0.0
    if is_measured := c.action in measured:
        # Measured next to NURTURE, which has a small effect itself
        usual = churn * ASSUMED_REDUCTION[ActionType.NURTURE]
        effect = min(churn, usual + measured[c.action])
    else:
        effect = churn * ASSUMED_REDUCTION[c.action]
    fatigue = _UNKNOWN_FATIGUE if c.fatigue is None else c.fatigue
    is_contact = c.action != ActionType.DEAL_REVIEW
    hours = HOURS[c.action]
    parts = {
        "gain": amount * effect,
        "time_cost": hours * team.hourly_cost,
        "fatigue_cost": amount * CONTACT_HARM * fatigue / 100 if is_contact else 0.0,
    }
    return {
        "risk_before": churn,
        "risk_after": churn - effect,
        "is_measured": is_measured,
        "hours": hours,
        **{k: round(v, 2) for k, v in parts.items()},
        "net_value": round(parts["gain"] - parts["time_cost"] - parts["fatigue_cost"], 2),
    }


def _why_leave(line: dict[str, Any]) -> str:
    if line["gain"] <= 0:
        return "NO_EFFECT"
    if line["gain"] <= line["fatigue_cost"]:
        return "FATIGUE"
    return "COST"


def plan(
    candidates: list[Candidate], team: Team, hours_used: float, measured: dict[ActionType, float]
) -> list[dict[str, Any]]:
    """Return one line per account, most valuable first.

    ``status`` is ``THIS_WEEK``, ``LATER`` if the hours are used, ``ACCEPTED`` if someone
    is on it, ``LEAVE`` with a reason, ``PAUSED``, or ``UNKNOWN`` if the deal amount or the
    risk is missing.
    """
    lines: list[dict[str, Any]] = []
    for c in candidates:
        base: dict[str, Any] = {
            "account_domain": c.domain,
            "account_name": c.name,
            "action_type": c.action.value,
            "amount": c.amount,
            "fatigue_score": c.fatigue,
            "evidence": c.evidence,
            "until": c.expires_at,
            "reason": None,
        }
        if c.action == ActionType.COOLDOWN:
            lines.append({**base, "status": "PAUSED", "net_value": None})
        elif c.amount is None or c.churn is None:
            reason = "NO_AMOUNT" if c.amount is None else "NO_RISK"
            lines.append({**base, "status": "UNKNOWN", "reason": reason, "net_value": None})
        else:
            line = {**base, **value_of(c, team, measured)}
            if c.is_accepted:
                line["status"] = "ACCEPTED"
            elif line["net_value"] <= 0:
                line |= {"status": "LEAVE", "reason": _why_leave(line)}
            else:
                line["status"] = "OPEN"
            lines.append(line)
    lines.sort(key=lambda x: (x["net_value"] is None, -(x["net_value"] or 0), x["account_domain"]))
    left = team.weekly_hours - hours_used
    for line in lines:
        if line["status"] == "OPEN":
            # A shorter task can still fit after one that did not
            line["status"] = "THIS_WEEK" if line["hours"] <= left else "LATER"
            left -= line["hours"] if line["status"] == "THIS_WEEK" else 0
    return lines


async def priority_list(db: TenantDatabase, as_of: datetime) -> dict[str, Any]:
    """Return the plan of the week for a tenant."""
    async with db.transaction() as conn:
        team = (await load_playbook(conn)).playbook.team
        accounts = await fetch_active_accounts(conn)
        fatigue, _, churn = await latest_scores(conn, accounts, as_of)
        rows = await conn.fetch(
            """
            SELECT n.account_id::text, a.domain, a.name, n.action_type::text AS action_type,
                   n.expires_at, d.amount, s.status AS evidence,
                   EXISTS (SELECT 1 FROM nba_events e WHERE e.action_id = n.id
                           AND e.event_type IN ('ACCEPTED', 'EXECUTED')) AS is_accepted
            FROM accounts a
            JOIN LATERAL (SELECT * FROM next_best_actions
                          WHERE account_id = a.id AND is_active AND expires_at > $1
                          ORDER BY created_at DESC LIMIT 1) n ON TRUE
            LEFT JOIN LATERAL (SELECT SUM(amount_usd)::float8 AS amount FROM v_current_deals
                               WHERE account_id = a.id AND result = 'OPEN') d ON TRUE
            LEFT JOIN LATERAL (SELECT signal_breakdown -> 'evidence' ->> 'status' AS status
                               FROM account_scores
                               WHERE account_id = a.id AND score_type = 'CHURN'
                                 AND computed_at <= $1
                               ORDER BY computed_at DESC LIMIT 1) s ON TRUE
            WHERE a.is_active
            """,
            as_of,
        )
        used = await conn.fetch(
            """
            SELECT n.action_type::text AS action_type, COUNT(DISTINCT n.id) AS n
            FROM nba_events e JOIN next_best_actions n ON n.id = e.action_id
            WHERE e.event_type IN ('ACCEPTED', 'EXECUTED')
              AND e.created_at > $1::timestamptz - INTERVAL '7 days' AND e.created_at <= $1
            GROUP BY 1
            """,
            as_of,
        )
        effects = await latest_effects(conn)
    measured = {
        ActionType(e["action"]): -e["estimate"]
        for e in effects
        if e["outcome"] == "lost" and e["estimate"] is not None
    }
    hours_used = sum(HOURS.get(ActionType(r["action_type"]), 0.0) * r["n"] for r in used)
    candidates = [
        Candidate(
            r["domain"],
            r["name"],
            ActionType(r["action_type"]),
            r["expires_at"],
            r["amount"],
            churn[r["account_id"]].churn_probability if r["account_id"] in churn else None,
            fatigue[r["account_id"]].score if r["account_id"] in fatigue else None,
            r["evidence"],
            r["is_accepted"],
        )
        for r in rows
    ]
    return {
        "computed_at": as_of,
        "weekly_hours": team.weekly_hours,
        "hourly_cost": team.hourly_cost,
        "hours_used": hours_used,
        "items": plan(candidates, team, hours_used, measured),
        "effects": effects,
        "assumptions": [
            {"action_type": a.value, "hours": HOURS[a], "risk_reduction": ASSUMED_REDUCTION[a]}
            for a in HOURS
        ],
        "contact_harm": CONTACT_HARM,
    }
