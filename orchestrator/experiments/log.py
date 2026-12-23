"""Reads logged decisions in the form that the evaluations use."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np

#: Inputs of a decision that can explain its outcome. Missing scores get their own column
FEATURES = (
    "fatigue",
    "intent",
    "churn",
    "fatigue_unknown",
    "intent_unknown",
    "churn_unknown",
)
#: Usual values, in place of a missing score
_USUAL = {"fatigue": 0.3, "intent": 0.5, "churn": 0.3}


@dataclass(frozen=True, slots=True)
class Logged:
    """One decision and what happened in the days after it."""

    action_id: str
    account_id: str
    decided_at: datetime
    policy: str
    eligible: tuple[str, ...]
    action: str
    probability: float
    features: tuple[float, ...]
    is_limited: bool
    outcome: dict[str, bool] | None
    known_at: datetime | None

    @property
    def rule_choice(self) -> str:
        """What the rules recommended."""
        return self.eligible[0]

    @property
    def is_random(self) -> bool:
        """Whether every eligible action had a chance."""
        return self.policy != "rules"


def features(inputs: dict[str, Any]) -> tuple[float, ...]:
    """Return the features of the inputs of a decision."""
    found = {
        "fatigue": inputs["fatigue"] and inputs["fatigue"]["score"] / 100,
        "intent": inputs["intent"] and inputs["intent"]["score"] / 100,
        "churn": inputs["churn"] and inputs["churn"]["probability"],
    }
    values = [_USUAL[k] if v is None else float(v) for k, v in found.items()]
    return (*values, *(float(v is None) for v in found.values()))


async def fetch_decisions(
    conn: Any, since: datetime, until: datetime, horizon: int = 30
) -> list[Logged]:
    """Return the decisions of a period in order, with outcomes that are already known."""
    rows = await conn.fetch(
        """
        SELECT d.action_id::text, d.account_id::text, d.decided_at, d.policy, d.eligible_actions,
               d.chosen_action, d.selection_probability::float8 AS probability,
               d.inputs::text AS inputs, o.computed_at,
               o.replied OR o.met AS responded, o.met, o.opted_out, o.lost
        FROM nba_decisions d
        LEFT JOIN account_outcomes o ON o.action_id = d.action_id AND o.horizon_days = $3::int
                                     AND o.computed_at <= $2
        WHERE d.decided_at >= $1 AND d.decided_at <= $2
        ORDER BY d.decided_at, d.action_id
        """,
        since,
        until,
        horizon,
    )
    result = []
    for r in rows:
        inputs = json.loads(r["inputs"])
        fatigue = inputs["fatigue"]
        outcome = None
        if r["computed_at"]:
            outcome = {k: bool(r[k]) for k in ("responded", "met", "opted_out", "lost")}
        result.append(
            Logged(
                r["action_id"],
                r["account_id"],
                r["decided_at"],
                r["policy"],
                tuple(r["eligible_actions"]),
                r["chosen_action"],
                r["probability"],
                features(inputs),
                bool(inputs["pause"])
                or bool(fatigue and fatigue["severity"] in ("HIGH", "CRITICAL")),
                outcome,
                r["computed_at"],
            )
        )
    return result


def matrix(decisions: list[Logged]) -> np.ndarray:
    """Return the features of decisions, one row each."""
    return np.array([d.features for d in decisions], dtype=float).reshape(-1, len(FEATURES))
