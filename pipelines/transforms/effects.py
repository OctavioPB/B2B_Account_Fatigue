"""Weekly: how each action changes results, from decisions that were made at random."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from orchestrator.experiments.evaluation import Estimate, Reward, action_effect
from orchestrator.experiments.log import fetch_decisions
from orchestrator.models import ActionType
from storage.tenancy import TenantDatabase

#: The action with the least pressure. Every other one is compared with it
REFERENCE = ActionType.NURTURE
ACTIONS = (ActionType.RE_ENGAGE, ActionType.PRICING_TRIGGER, ActionType.ACCELERATE)
OUTCOMES = (("responded", 30), ("opted_out", 30), ("lost", 90))
_HISTORY = timedelta(days=365)


def _happened(name: str) -> Reward:
    return lambda outcome: float(outcome[name])


async def run_effects(db: TenantDatabase, as_of: datetime) -> int:
    """Estimate and store the effects. Returns how many could be published."""
    rows: list[tuple[Any, ...]] = []
    published = 0
    async with db.transaction() as conn:
        decisions = {
            days: await fetch_decisions(conn, as_of - _HISTORY, as_of, days)
            for days in sorted({days for _, days in OUTCOMES})
        }
        for action in ACTIONS:
            for outcome, days in OUTCOMES:
                found: Estimate = action_effect(
                    decisions[days],
                    action.value,
                    REFERENCE.value,
                    _happened(outcome),
                )
                published += found.value is not None
                rows.append(
                    (action.value, REFERENCE.value, outcome, days, as_of, found.decisions)
                    + (found.accounts, found.value, found.low, found.high, found.problem)
                )
        await conn.executemany(
            """
            INSERT INTO action_effects (action, reference, outcome, horizon_days, computed_at,
                                        decisions, accounts, estimate, low, high, problem)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) ON CONFLICT DO NOTHING
            """,
            rows,
        )
    return published


async def latest_effects(conn: Any) -> list[dict[str, Any]]:
    """Return the last estimate of each effect, or the reason why there is none."""
    rows = await conn.fetch(
        "SELECT DISTINCT ON (action, outcome) action, reference, outcome, horizon_days, "
        "computed_at, decisions, accounts, estimate, low, high, problem FROM action_effects "
        "ORDER BY action, outcome, computed_at DESC"
    )
    return [dict(r) for r in rows]
