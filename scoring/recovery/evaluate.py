"""Tests a recovery model on later data, next to the current fatigue score (ADR 0011).

Everything is learned before a date and measured after it. Each contender gets the same
regression on the same rows, so only the way of measuring load differs.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from scoring.recovery.learn import Learned, Observations, fit, learn, median_load
from scoring.recovery.model import RecoveryModel

#: Days after a contact in which a reply or an opt-out counts
OUTCOME_DAYS = 7
MIN_LATER = {"contacts": 200, "accounts": 30, "replies": 30, "opt_outs": 10}
COVERAGE = (0.75, 0.85)
_SPLIT = 0.7
_SAMPLES = 1000


@dataclass(frozen=True)
class Evaluation:
    """Result on later data. Positive gains mean better than the current score."""

    data_source: str
    contacts: int
    accounts: int
    replies: int
    opt_outs: int
    reply_gain: float | None = None
    reply_gain_low: float | None = None
    opt_out_gain: float | None = None
    coverage: float | None = None
    auc: dict[str, float] | None = None
    problems: tuple[str, ...] = ()

    @property
    def is_accepted(self) -> bool:
        """Whether the model may set the length of pauses."""
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        """Return a form that can be stored as JSON."""
        return {**asdict(self), "problems": list(self.problems), "is_accepted": self.is_accepted}


def log_loss(y: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Return the loss of each row."""
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.asarray(-(y * np.log(p) + (1 - y) * np.log(1 - p)))


def auc(y: np.ndarray, p: np.ndarray) -> float:
    """Return the area under the ROC curve, or 0.5 if there is only one class."""
    from sklearn.metrics import roc_auc_score

    return float(roc_auc_score(y, p)) if 0 < y.sum() < len(y) else 0.5


def mean_gain(
    gain: np.ndarray, groups: np.ndarray, seed: int = 0, confidence: float = 0.95
) -> tuple[float, float]:
    """Return a mean and its one-sided lower bound. Rows of one account belong together."""
    _, index = np.unique(groups, return_inverse=True)
    totals, sizes = np.bincount(index, gain), np.bincount(index).astype(float)
    picks = np.random.default_rng(seed).integers(0, len(sizes), (_SAMPLES, len(sizes)))
    means = totals[picks].sum(axis=1) / sizes[picks].sum(axis=1)
    return float(gain.mean()), float(np.quantile(means, 1 - confidence))


def evaluate(
    data: Observations, data_source: str, model: RecoveryModel | None = None
) -> Evaluation:
    """Compare a model with the current score on the last part of the data.

    Args:
        data: Observations of one tenant.
        data_source: ``SYNTHETIC`` or ``TENANT``. Shown with every result.
        model: A fixed model. If not given, one is learned from the first part.
    """
    cut = np.quantile(data.day, _SPLIT) if len(data) else 0.0
    # The outcome of an early row must be known before the cut
    early = data.where(data.day < cut - OUTCOME_DAYS)
    later = data.where(data.day >= cut)
    replied, opted_out = later.replied.astype(float), later.opted_out.astype(float)
    counts = {
        "contacts": len(later),
        "accounts": len(np.unique(later.account.astype(str))),
        "replies": int(replied.sum()),
        "opt_outs": int(opted_out.sum()),
    }
    problems = [
        f"too little later data: {counts[name]} {name.replace('_', '-')}, {needed} needed"
        for name, needed in MIN_LATER.items()
        if counts[name] < needed
    ]
    if problems or early.replied.sum() < 1 or early.opted_out.sum() < 1:
        reasons = tuple(problems) or ("no earlier data",)
        return Evaluation(
            data_source,
            contacts=counts["contacts"],
            accounts=counts["accounts"],
            replies=counts["replies"],
            opt_outs=counts["opt_outs"],
            problems=reasons,
        )

    chosen = model or learn(early, "evaluation").model
    features = {
        "current": (early.score / 100, later.score / 100),
        "model": (median_load(early, chosen), median_load(later, chosen)),
    }
    losses: dict[str, np.ndarray] = {}
    areas: dict[str, float] = {}
    coverage = 0.0
    for name, (x_early, x_later) in features.items():
        for target, y_early, y in (
            ("replies", early.replied, replied),
            ("opt_outs", early.opted_out, opted_out),
        ):
            fitted = fit(x_early, y_early.astype(float), early.account)
            p = fitted.probability(x_later, later.account)
            losses[f"{name}_{target}"] = log_loss(y, p)
            areas[f"{name}_{target}"] = round(auc(y, p), 4)
            if (name, target) == ("model", "replies"):
                coverage = _coverage(fitted, x_later, y, later.account)
    gain, low = mean_gain(losses["current_replies"] - losses["model_replies"], later.account)
    opt_out_gain = float((losses["current_opt_outs"] - losses["model_opt_outs"]).mean())
    if low <= 0:
        problems.append("replies are not predicted clearly better than by the current score")
    if opt_out_gain <= 0:
        problems.append("opt-outs are not predicted better than by the current score")
    if not COVERAGE[0] <= coverage <= COVERAGE[1]:
        problems.append(f"80% ranges hold {coverage:.0%} of the results")
    return Evaluation(
        data_source,
        contacts=counts["contacts"],
        accounts=counts["accounts"],
        replies=counts["replies"],
        opt_outs=counts["opt_outs"],
        reply_gain=round(gain, 5),
        reply_gain_low=round(low, 5),
        opt_out_gain=round(opt_out_gain, 5),
        coverage=round(coverage, 3),
        auc=areas,
        problems=tuple(problems),
    )


def _coverage(fitted: Any, x: np.ndarray, y: np.ndarray, accounts: np.ndarray) -> float:
    """Return how often an account's number of replies is inside its 80% range.

    Counts are whole numbers, so a range can hold more than 80% by construction. A result
    on the edge therefore counts in proportion to the part of its probability in the range.
    """
    rng = np.random.default_rng(0)
    inside = []
    for name in np.unique(accounts.astype(str)):
        mine = accounts == name
        spread = fitted.effect_errors.get(name, fitted.spread)
        effect = fitted.effects.get(name, 0.0) + spread * rng.standard_normal(_SAMPLES)
        z = fitted.intercept + fitted.slope * x[mine][:, None] + effect
        draws = (rng.random(z.shape) < 1 / (1 + np.exp(-z))).sum(axis=0)
        below = float((draws < y[mine].sum()).mean())
        equal = float((draws == y[mine].sum()).mean())
        if equal == 0:
            inside.append(float(0.1 <= below <= 0.9))
        else:
            overlap = min(below + equal, 0.9) - max(below, 0.1)
            inside.append(max(0.0, overlap) / equal)
    return float(np.mean(inside))


def learn_and_evaluate(
    data: Observations, data_source: str, version: str
) -> tuple[Learned, Evaluation]:
    """Return a model learned from all data, and the test of the same method on later data."""
    return learn(data, version), evaluate(data, data_source)
