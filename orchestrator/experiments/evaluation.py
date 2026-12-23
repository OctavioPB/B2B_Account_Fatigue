"""What other choices would have achieved, estimated from logged decisions.

Doubly robust: a simple model predicts the outcome of each action, and the logged
decisions correct it, weighted by one over their real probability. The result is right if
the probabilities are right, and they are, because harmoni chose at random itself.

Decisions that the rules made alone say nothing about alternatives, so they are not used
for one. No estimate is better than one that rests on an assumption nobody can check.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from math import sqrt

import numpy as np

from orchestrator.experiments.log import FEATURES, Logged, matrix

MIN_ACCOUNTS = 50
MIN_EVENTS = 10
#: Largest difference between two groups, in standard deviations
MAX_IMBALANCE = 0.25
_FOLDS = 5
_RIDGE = 10.0
_Z95 = 1.96

Reward = Callable[[dict[str, bool]], float]


@dataclass(frozen=True, slots=True)
class Estimate:
    """An average difference with its 95% interval, or the reason why there is none."""

    decisions: int
    accounts: int
    value: float | None = None
    low: float | None = None
    high: float | None = None
    problem: str | None = None


def _outcomes(decisions: Sequence[Logged], reward: Reward) -> np.ndarray:
    return np.array([reward(d.outcome or {}) for d in decisions], dtype=float)


def _folds(decisions: Sequence[Logged]) -> np.ndarray:
    """Give every decision of an account the same fold."""
    order = {a: i % _FOLDS for i, a in enumerate(dict.fromkeys(d.account_id for d in decisions))}
    return np.array([order[d.account_id] for d in decisions])


def _predict(rows: np.ndarray, y: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Predict with a ridge regression, or the average if there is nothing to learn from."""
    if not len(y):
        return np.zeros(len(target))
    mean, centre = y.mean(), rows.mean(axis=0)
    z = rows - centre
    weights = np.linalg.solve(z.T @ z + _RIDGE * np.eye(rows.shape[1]), z.T @ (y - mean))
    return np.asarray(mean + (target - centre) @ weights)


def _expected(decisions: Sequence[Logged], y: np.ndarray, action: str) -> np.ndarray:
    """Predict the outcome of an action for every decision, from other accounts only."""
    rows, folds = matrix(list(decisions)), _folds(decisions)
    is_action = np.array([d.action == action for d in decisions])
    result = np.zeros(len(decisions))
    for fold in range(_FOLDS):
        train = (folds != fold) & is_action
        result[folds == fold] = _predict(rows[train], y[train], rows[folds == fold])
    return result


def _average(scores: np.ndarray, decisions: Sequence[Logged]) -> tuple[float, float]:
    """Return the average and its standard error. Decisions of one account are related."""
    mean = float(scores.mean())
    totals: dict[str, float] = {}
    for d, score in zip(decisions, scores, strict=True):
        totals[d.account_id] = totals.get(d.account_id, 0.0) + score - mean
    groups = len(totals)
    error = sqrt(sum(t * t for t in totals.values()) * groups / max(groups - 1, 1)) / len(scores)
    return mean, error


def imbalance(decisions: Sequence[Logged], action: str, reference: str) -> float:
    """Return the largest difference between the accounts of two actions.

    With the right probabilities the weighted groups are alike. A large difference means
    that something else decided who got which action.
    """
    rows = matrix(list(decisions))
    weights = np.array([1 / d.probability for d in decisions])
    groups = [np.array([d.action == a for d in decisions]) for a in (action, reference)]
    means = [np.average(rows[g], axis=0, weights=weights[g]) for g in groups]
    deviation = rows.std(axis=0)
    varies = deviation > 1e-9
    if not varies.any():
        return 0.0
    return float((np.abs(means[0] - means[1])[varies] / deviation[varies]).max())


def action_effect(
    decisions: Sequence[Logged], action: str, reference: str, reward: Reward
) -> Estimate:
    """Estimate how an action changes an outcome, next to another action.

    Only decisions in which both had a chance count.
    """
    used = [
        d
        for d in decisions
        if d.is_random and d.outcome is not None and {action, reference} <= set(d.eligible)
    ]
    accounts = {a: {d.account_id for d in used if d.action == a} for a in (action, reference)}
    total = len({d.account_id for d in used})
    if min(len(group) for group in accounts.values()) < MIN_ACCOUNTS:
        return Estimate(len(used), total, problem="TOO_FEW_ACCOUNTS")
    y = _outcomes(used, reward)
    if min((y != 0).sum(), (y == 0).sum()) < MIN_EVENTS:
        return Estimate(len(used), total, problem="TOO_FEW_EVENTS")
    if imbalance(used, action, reference) > MAX_IMBALANCE:
        return Estimate(len(used), total, problem="GROUPS_NOT_COMPARABLE")
    weight = np.array([1 / d.probability for d in used])
    scores = np.zeros(len(used))
    for name, sign in ((action, 1.0), (reference, -1.0)):
        expected = _expected(used, y, name)
        was_chosen = np.array([d.action == name for d in used])
        scores += sign * (expected + was_chosen * weight * (y - expected))
    value, error = _average(scores, used)
    return Estimate(len(used), total, value, value - _Z95 * error, value + _Z95 * error)


@dataclass(frozen=True, slots=True)
class PolicyResult:
    """A policy next to the rules, on the same past decisions."""

    #: Decisions where more than one action was acceptable
    open_decisions: int
    #: Those for which the log can say what the policy would have achieved
    supported: int
    difference: Estimate

    @property
    def coverage(self) -> float:
        """Share of open decisions that the estimate rests on."""
        return self.supported / self.open_decisions if self.open_decisions else 0.0


def is_supported(decision: Logged, probabilities: Mapping[str, float]) -> bool:
    """Return whether every action that the policy could choose had a chance."""
    possible = set(decision.eligible) if decision.is_random else {decision.action}
    return all(action in possible for action, p in probabilities.items() if p > 0)


def compare_with_rules(
    decisions: Sequence[Logged], policy: Mapping[str, Mapping[str, float]], reward: Reward
) -> PolicyResult:
    """Estimate how much better a policy is than the rules.

    Args:
        decisions: Logged decisions with known outcomes.
        policy: Probability of each action, by decision. They must come from data that
            was known before the decision.
        reward: Value of an outcome.
    """
    known = [d for d in decisions if d.outcome is not None and len(d.eligible) > 1]
    used = [d for d in known if d.action_id in policy and is_supported(d, policy[d.action_id])]
    total = len({d.account_id for d in used})
    if total < MIN_ACCOUNTS:
        empty = Estimate(len(used), total, problem="TOO_FEW_ACCOUNTS")
        return PolicyResult(len(known), len(used), empty)
    y = _outcomes(used, reward)
    scores = np.zeros(len(used))
    for name in sorted({a for d in used for a in d.eligible}):
        # How much more often the policy chooses this action than the rules do
        change = np.array(
            [policy[d.action_id].get(name, 0.0) - float(d.rule_choice == name) for d in used]
        )
        expected = _expected(used, y, name)
        was_chosen = np.array([d.action == name for d in used])
        weight = np.array([1 / d.probability for d in used])
        scores += change * (expected + was_chosen * weight * (y - expected))
    value, error = _average(scores, used)
    estimate = Estimate(len(used), total, value, value - _Z95 * error, value + _Z95 * error)
    return PolicyResult(len(known), len(used), estimate)


__all__ = [
    "FEATURES",
    "Estimate",
    "PolicyResult",
    "action_effect",
    "compare_with_rules",
    "imbalance",
    "is_supported",
]
