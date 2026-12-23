"""Learns the half-life from replies: an account that is loaded answers less often.

    logit P(reply within 7 days) = α + account effect − γ · relative load before the contact

Accounts have few contacts, so each one starts from its segment and moves away from it only
as far as its own replies support. Segments start from the hand-set half-life. Data of
different tenants is never combined.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from scoring.recovery.model import GRID, HALF_LIFE_DAYS, RecoveryModel, prior

MIN_CONTACTS = 150
MIN_REPLIES = 20
MIN_ACCOUNT_CONTACTS = 5
#: How much the half-lives of accounts in one segment differ, on a log scale
ACCOUNT_SPREAD = 0.3
_ACCOUNT_EFFECTS = (0.2, 0.4, 0.7, 1.0, 1.5)
_NODES, _NODE_WEIGHTS = np.polynomial.hermite_e.hermegauss(9)


@dataclass(frozen=True)
class Observations:
    """One row per day on which an account was contacted.

    Attributes:
        account: Account ids.
        segment: Segments.
        day: Days since any fixed date. Used to split by time.
        load: Relative load right before the contact, one column per half-life.
        score: The current fatigue score at that moment.
        replied: A reply or meeting followed within 7 days.
        opted_out: An unsubscribe or a spam report followed within 7 days.
    """

    account: np.ndarray
    segment: np.ndarray
    day: np.ndarray
    load: np.ndarray
    score: np.ndarray
    replied: np.ndarray
    opted_out: np.ndarray

    def where(self, mask: np.ndarray) -> Observations:
        """Return the rows of a mask."""
        return Observations(*(getattr(self, name)[mask] for name in self.__dataclass_fields__))

    def __len__(self) -> int:
        return len(self.account)


@dataclass(frozen=True)
class Fit:
    """A logistic regression with one slope and one effect per account."""

    intercept: float
    slope: float
    slope_error: float
    spread: float
    effects: dict[str, float]
    effect_errors: dict[str, float]
    evidence: float

    def probability(self, x: np.ndarray, accounts: np.ndarray) -> np.ndarray:
        """Return the probabilities. An unknown account has no effect."""
        effect = np.array([self.effects.get(a, 0.0) for a in accounts])
        return np.asarray(_sigmoid(self.intercept + self.slope * x + effect))


def _sigmoid(z: np.ndarray | float) -> np.ndarray:
    return np.asarray(1 / (1 + np.exp(-np.clip(z, -30, 30))))


def fit(x: np.ndarray, y: np.ndarray, accounts: np.ndarray) -> Fit:
    """Fit by maximum probability, with the best spread of the account effects."""
    names, index = np.unique(accounts, return_inverse=True)
    fits = [_fit(x, y, names, index, spread) for spread in _ACCOUNT_EFFECTS]
    return max(fits, key=lambda f: f.evidence)


def _fit(x: np.ndarray, y: np.ndarray, names: np.ndarray, index: np.ndarray, spread: float) -> Fit:
    """Newton's method. The account effects are eliminated, so it stays fast."""
    count = len(names)
    design = np.column_stack([np.ones_like(x), x])
    # Weak priors, so that a segment without replies still gives finite values
    precision = np.diag([1 / 9, 1 / 4])
    beta = np.array([np.log((y.mean() + 0.01) / (1.01 - y.mean())), 0.0])
    effect = np.zeros(count)
    penalty = 1 / spread**2
    for step in range(50):
        p = _sigmoid(design @ beta + effect[index])
        w = np.maximum(p * (1 - p), 1e-9)
        gradient = design.T @ (y - p) - precision @ beta
        gradient_effect = np.bincount(index, y - p, count) - penalty * effect
        diagonal = np.bincount(index, w, count) + penalty
        cross = np.stack([np.bincount(index, w * column, count) for column in design.T])
        schur = design.T @ (w[:, None] * design) + precision - (cross / diagonal) @ cross.T
        move = np.linalg.solve(schur, gradient - cross @ (gradient_effect / diagonal))
        move_effect = (gradient_effect - cross.T @ move) / diagonal
        if step == 49 or max(np.abs(move).max(), np.abs(move_effect).max()) < 1e-6:
            break
        scale = min(1.0, 2.0 / max(np.abs(move).max(), 1e-9))
        beta, effect = beta + scale * move, effect + scale * move_effect
    z = design @ beta + effect[index]
    likelihood = float((y * z - np.logaddexp(0, z)).sum())
    log_prior = -0.5 * (beta @ precision @ beta + penalty * (effect**2).sum())
    determinant = np.log(diagonal).sum() + np.linalg.slogdet(schur)[1]
    evidence = likelihood + log_prior + 0.5 * count * np.log(penalty) - 0.5 * determinant
    covariance = np.linalg.inv(schur)
    return Fit(
        intercept=float(beta[0]),
        slope=float(beta[1]),
        slope_error=float(np.sqrt(covariance[1, 1])),
        spread=spread,
        effects=dict(zip(names.tolist(), effect.tolist(), strict=True)),
        effect_errors=dict(zip(names.tolist(), (diagonal**-0.5).tolist(), strict=True)),
        evidence=float(evidence),
    )


@dataclass(frozen=True)
class Learned:
    """A model, and for each segment what was learned or why nothing was."""

    model: RecoveryModel
    notes: dict[str, str]


def learn(data: Observations, version: str) -> Learned:
    """Learn the half-lives of one tenant.

    A segment keeps the hand-set values if it has little data, or if replies do not clearly
    fall with load. Then there is nothing to learn a recovery from.
    """
    segments = {s: prior(s) for s in HALF_LIFE_DAYS}
    accounts: dict[str, np.ndarray] = {}
    notes: dict[str, str] = {}
    for segment in HALF_LIFE_DAYS:
        rows = data.where(data.segment == segment)
        replies = int(rows.replied.sum())
        if len(rows) < MIN_CONTACTS or replies < MIN_REPLIES:
            notes[segment] = f"too little data: {len(rows)} contact days, {replies} replies"
            continue
        y = rows.replied.astype(float)
        fits = [fit(rows.load[:, g], y, rows.account) for g in range(len(GRID))]
        log_weights = np.array([f.evidence for f in fits]) + np.log(prior(segment))
        weights = np.exp(log_weights - log_weights.max())
        weights /= weights.sum()
        best = fits[int(np.argmax(weights))]
        if best.slope + 1.28 * best.slope_error > 0:
            notes[segment] = "replies do not clearly fall with load"
            continue
        segments[segment] = weights
        notes[segment] = f"learned from {len(rows)} contact days, {replies} replies"
        accounts |= _accounts(rows, y, weights, best)
    return Learned(RecoveryModel(version, segments, accounts), notes)


def _accounts(
    rows: Observations, y: np.ndarray, weights: np.ndarray, best: Fit
) -> dict[str, np.ndarray]:
    """Return the half-lives of accounts with enough contacts of their own."""
    distance = np.log(GRID)[:, None] - np.log(GRID)[None, :]
    kernel = np.exp(-0.5 * (distance / ACCOUNT_SPREAD) ** 2)
    start = np.log((kernel / kernel.sum(axis=0)) @ weights + 1e-12)
    result = {}
    for name in np.unique(rows.account):
        mine = rows.account == name
        if mine.sum() < MIN_ACCOUNT_CONTACTS:
            continue
        # rows × half-lives × values of the account's own reply rate
        z = (best.intercept + best.slope * rows.load[mine])[:, :, None] + best.spread * _NODES
        z = np.clip(z, -30, 30)
        likelihood = (y[mine][:, None, None] * z - np.logaddexp(0, z)).sum(axis=0)
        top = likelihood.max()
        log_post = start + np.log(np.exp(likelihood - top) @ _NODE_WEIGHTS + 1e-300)
        post = np.exp(log_post - log_post.max())
        result[str(name)] = post / post.sum()
    return result


def median_load(data: Observations, model: RecoveryModel) -> np.ndarray:
    """Return each row's load at the expected half-life of its account."""
    result = np.empty(len(data))
    cache: dict[tuple[str, str], np.ndarray] = {}
    for i, key in enumerate(zip(data.segment.tolist(), data.account.tolist(), strict=True)):
        if key not in cache:
            cache[key] = model.weights(*key)
        result[i] = data.load[i] @ cache[key]
    return result


def as_array(values: Sequence[str]) -> np.ndarray:
    """Return strings as an array that keeps their full length."""
    return np.array(list(values), dtype=object)
