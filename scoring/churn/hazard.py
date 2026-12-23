"""When a deal may be lost: a logistic regression with one row per account and week.

Deals that are still open count for every week they were open, so nothing has to be
guessed about how they will end. It exists only for tenants with enough lost deals.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from scoring.logistic import LogisticModel
from scoring.models import FEATURE_NAMES

HAZARD_NAMES = [*FEATURE_NAMES, "weeks_open", "log_weeks_open"]
WEEKS = (4, 8, 12)
_HORIZON = 52


def hazard_row(features: list[float], weeks_open: float) -> list[float]:
    """Return the inputs for one account in one week."""
    return [*features, weeks_open, float(np.log1p(weeks_open))]


def time_to_loss(model: LogisticModel, features: list[float], weeks_open: float) -> dict[str, Any]:
    """Return the probability that the deal is lost within 4, 8 and 12 weeks.

    It assumes that the behavior of the account stays as it is now.

    Returns:
        ``within_weeks`` and ``median_week``, which is None if a loss within a year is
        less probable than not.
    """
    rows = np.array([hazard_row(features, weeks_open + w) for w in range(_HORIZON)])
    lost = 1 - np.cumprod(1 - model.predict_proba(rows)[:, 1])
    reached = np.flatnonzero(lost >= 0.5)
    return {
        "within_weeks": {str(w): round(float(lost[w - 1]), 4) for w in WEEKS},
        "median_week": int(reached[0]) + 1 if len(reached) else None,
    }
