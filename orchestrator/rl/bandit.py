"""Contextual bandit: learns which acceptable action gets the best reaction.

One Bayesian linear regression per action and Thompson sampling. The probability of an
action is how often it looks best when the uncertain weights are drawn at random. It
chooses only among the actions that the rules accept in that state.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from orchestrator.experiments.log import Logged, matrix

VERSION = "bandit-1"
MIN_DECISIONS = 200
#: An opt-out ends the relation by email, so it weighs more than a reply. Set by hand
OPT_OUT_COST = 3.0
_DRAWS = 1000
_PRIOR = 5.0


def reward(outcome: dict[str, bool]) -> float:
    """Return the value of what happened in 30 days."""
    return float(outcome["responded"]) - OPT_OUT_COST * float(outcome["opted_out"])


class Bandit:
    """A policy learned from decisions with a known outcome."""

    def __init__(self, decisions: Sequence[Logged], seed: int = 0) -> None:
        """Learn from past decisions.

        Raises:
            ValueError: If there are too few.
        """
        known = [d for d in decisions if d.outcome is not None and len(d.eligible) > 1]
        if len(known) < MIN_DECISIONS:
            raise ValueError(f"{MIN_DECISIONS} decisions with an outcome are needed")
        y = np.array([reward(d.outcome or {}) for d in known])
        rows = matrix(known)
        self._rng = np.random.default_rng(seed)
        self._centre, self._mean = rows.mean(axis=0), float(y.mean())
        self._noise = max(float(y.var()), 0.01)
        self._weights: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        design = self._design(rows)
        for action in sorted({a for d in known for a in d.eligible}):
            chosen = np.array([d.action == action for d in known])
            z = design[chosen]
            spread = np.linalg.inv(z.T @ z + _PRIOR * np.eye(design.shape[1]))
            self._weights[action] = (spread @ z.T @ (y[chosen] - self._mean), self._noise * spread)

    def _design(self, values: np.ndarray) -> np.ndarray:
        return np.column_stack([np.ones(len(values)), values - self._centre])

    def probabilities(self, decision: Logged) -> dict[str, float]:
        """Return the probability of each eligible action."""
        known = [a for a in decision.eligible if a in self._weights]
        if decision.is_limited or not known:
            return {decision.rule_choice: 1.0}
        x = self._design(matrix([decision]))[0]
        draws = np.stack(
            [
                self._rng.normal(x @ mean, np.sqrt(x @ spread @ x), _DRAWS)
                for mean, spread in (self._weights[a] for a in known)
            ]
        )
        shares = np.bincount(draws.argmax(axis=0), minlength=len(known)) / _DRAWS
        return {a: float(p) for a, p in zip(known, shares, strict=True) if p > 0}
