"""Intervals that stay valid no matter how often someone looks at a running test.

A usual 95% interval is right for one look. With a look each day, a test without any
effect shows a "significant" one far more often than in 5% of cases. The interval here is
the asymptotic confidence sequence of Waudby-Smith et al. (2021), which is right at all
times together, for the price of being about 1.5 times as wide.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, log, sqrt

import numpy as np

ALPHA = 0.05
#: Before this many accounts per group, the interval is not reliable and is not shown
MIN_PER_GROUP = 50
_POWER_Z = 0.84


@dataclass(frozen=True, slots=True)
class Interval:
    """A difference between two groups."""

    estimate: float
    low: float
    high: float


def _tuning(planned: int, alpha: float) -> float:
    """Return the parameter that makes the interval narrowest at the planned size."""
    return (-2 * log(alpha) + log(1 - 2 * log(alpha))) / planned


def radius(n: int, deviation: float, planned: int, alpha: float = ALPHA) -> float:
    """Return half the width of the interval after ``n`` accounts."""
    grown = n * _tuning(planned, alpha) + 1
    return deviation * sqrt(2 * grown / (n * (grown - 1)) * log(sqrt(grown) / alpha))


def difference(
    treated: np.ndarray, outcome: np.ndarray, planned: int, alpha: float = ALPHA
) -> Interval | None:
    """Return the effect in a test where each account had a chance of one half.

    Args:
        treated: Whether each account is in the group with the alternative.
        outcome: What happened, as 0 or 1.
        planned: Planned number of accounts, in both groups together.
        alpha: Chance that the interval ever leaves out the true effect.

    Returns:
        None while a group is too small.
    """
    treated = np.asarray(treated, dtype=bool)
    outcome = np.asarray(outcome, dtype=float)
    if min(treated.sum(), (~treated).sum()) < MIN_PER_GROUP:
        return None
    # Subtracting the average of both groups removes noise without changing the effect
    centre = (outcome[treated].mean() + outcome[~treated].mean()) / 2
    scores = (outcome - centre) * np.where(treated, 2.0, -2.0)
    estimate = float(outcome[treated].mean() - outcome[~treated].mean())
    # With no event at all the deviation is 0, which would claim certainty
    deviation = max(float(scores.std()), 2 / sqrt(len(scores)))
    width = radius(len(scores), deviation, planned, alpha)
    return Interval(estimate, estimate - width, estimate + width)


def accounts_needed(baseline: float, effect: float, alpha: float = ALPHA) -> int:
    """Return how many accounts a test needs in both groups together.

    Args:
        baseline: Usual share of accounts with the outcome.
        effect: Smallest difference that the test must find, in 80% of cases.
        alpha: As in ``difference``.
    """
    rate = min(max(baseline + effect / 2, 0.02), 0.98)
    deviation = 2 * sqrt(rate * (1 - rate))
    # radius(n) falls with the square root of n, so the size at n=1 is enough
    factor = radius(1, 1.0, 1, alpha)
    return max(2 * MIN_PER_GROUP, ceil(((factor + _POWER_Z) * deviation / effect) ** 2))
