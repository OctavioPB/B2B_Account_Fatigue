"""Contact load of an account: it rises with each contact and halves in a fixed time.

    load(t) = Σ units of a contact · 2^(−days since the contact / half-life)

100 × (1 − 2^(−load / normal load)) turns the load into a level from 0 to 100. The normal
load is what the usual contact rate of a segment settles at, so that rate gives level 50.
The severities of the playbook apply to the level as they do to the fatigue score.

The half-life is not known exactly. A model holds a probability for each value of a fixed
grid, and every date and level is computed for all of them. That gives the ranges.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from scoring.fatigue.components import _FREQUENCY_BASELINES

WEEKLY_CONTACTS = _FREQUENCY_BASELINES

GRID = np.round(np.geomspace(2, 60, 25), 3)
#: Set by hand. There was no data to measure them (ADR 0011)
HALF_LIFE_DAYS = {"SMB": 7.0, "MID_MARKET": 10.0, "DEFAULT": 10.0, "ENTERPRISE": 14.0}
#: Spread of the half-life on a log scale: 80% of the values are within a factor of 1.6
SPREAD = 0.37
#: After this many days, a contact has less than 3% of its load even at a long half-life
MEMORY_DAYS = 180
RANGE = (0.1, 0.9)

UNITS = {"PHONE": 2.0, "EMAIL": 1.0, "LINKEDIN": 1.0, "WEBINAR": 1.0, "OTHER": 1.0}
#: In weeks of normal contact. A bounce does not reach a person, so it adds nothing
NEGATIVE_WEEKS = {"UNSUBSCRIBED": 1.0, "SPAM_REPORTED": 2.0}


@dataclass(frozen=True, slots=True)
class Contact:
    """Something that adds load."""

    at: datetime
    units: float


def contact_units(channel: str, touch_type: str, is_outbound: bool, segment: str) -> float:
    """Return the load that an event adds. A meeting is wanted by both sides and adds none."""
    if weeks := NEGATIVE_WEEKS.get(touch_type):
        return weeks * WEEKLY_CONTACTS.get(segment, WEEKLY_CONTACTS["DEFAULT"])
    if not is_outbound or channel == "MEETING":
        return 0.0
    return UNITS.get(channel, 1.0)


def normal_load(segment: str) -> np.ndarray:
    """Return the load that the usual contact rate settles at, per half-life of the grid."""
    weekly = WEEKLY_CONTACTS.get(segment, WEEKLY_CONTACTS["DEFAULT"])
    return np.asarray(weekly / 7 * GRID / np.log(2))


def relative_load(contacts: Sequence[Contact], at: datetime, segment: str) -> np.ndarray:
    """Return the load at a time as a multiple of the normal load, per half-life."""
    past = [(max(0.0, (at - c.at).total_seconds() / 86_400), c.units) for c in contacts]
    if not past:
        return np.zeros(len(GRID))
    days, units = np.array(past).T
    decay = np.exp2(-days[:, None] / GRID[None, :])
    return np.asarray((units[:, None] * decay).sum(axis=0) / normal_load(segment))


def level(load: Any) -> Any:
    """Turn a relative load into a level from 0 to 100."""
    return 100 * (1 - np.exp2(-np.asarray(load)))


def prior(segment: str) -> np.ndarray:
    """Return the probabilities of the hand-set half-life of a segment."""
    centre = HALF_LIFE_DAYS.get(segment, HALF_LIFE_DAYS["DEFAULT"])
    weights = np.exp(-0.5 * (np.log(GRID / centre) / SPREAD) ** 2)
    return np.asarray(weights / weights.sum())


def quantile(values: np.ndarray, weights: np.ndarray, q: float) -> float:
    """Return a quantile of values that have probabilities."""
    order = np.argsort(values, kind="stable")
    middle = np.cumsum(weights[order]) - weights[order] / 2
    return float(np.interp(q, middle / weights.sum(), values[order]))


@dataclass(frozen=True, slots=True)
class Forecast:
    """What the model expects for an account. The ranges hold 80% of the probability."""

    level: float
    level_low: float
    level_high: float
    half_life_days: float
    ready_at: datetime
    ready_low: datetime
    ready_high: datetime


@dataclass(frozen=True)
class RecoveryModel:
    """Probabilities of the half-life per segment, and per account where it was learned."""

    version: str
    segments: dict[str, np.ndarray]
    accounts: dict[str, np.ndarray]

    @staticmethod
    def built_in() -> RecoveryModel:
        """Return version 1, which has only hand-set values."""
        return RecoveryModel("built-in", {s: prior(s) for s in HALF_LIFE_DAYS}, {})

    def weights(self, segment: str, account_id: str | None = None) -> np.ndarray:
        """Return the probabilities for an account, or for its segment if it is not known."""
        if account_id in self.accounts:
            return self.accounts[account_id]
        return self.segments.get(segment, self.segments["DEFAULT"])

    def forecast(
        self,
        contacts: Sequence[Contact],
        at: datetime,
        segment: str,
        ready_level: float,
        account_id: str | None = None,
        planned: Sequence[Contact] = (),
    ) -> Forecast:
        """Return the level now, and when it falls to ``ready_level``.

        Args:
            contacts: Past contacts and negative signals.
            at: The current time.
            segment: Segment of the account.
            ready_level: Level at which the account can be contacted again.
            account_id: Uses what was learned about this account.
            planned: Future contacts. The date is then after the last of them, and the
                level is the one right after it.
        """
        weights = self.weights(segment, account_id)
        start = max([at, *(c.at for c in planned)])
        load = relative_load([*contacts, *planned], start, segment)
        target = -np.log2(1 - ready_level / 100)
        with np.errstate(divide="ignore"):
            days = np.where(load > target, GRID * np.log2(np.maximum(load, 1e-12) / target), 0.0)
        levels = level(load)
        low, high = RANGE

        def _date(q: float) -> datetime:
            return start + timedelta(days=quantile(days, weights, q))

        return Forecast(
            level=round(quantile(levels, weights, 0.5), 2),
            level_low=round(quantile(levels, weights, low), 2),
            level_high=round(quantile(levels, weights, high), 2),
            half_life_days=round(quantile(GRID, weights, 0.5), 2),
            ready_at=_date(0.5),
            ready_low=_date(low),
            ready_high=_date(high),
        )

    def curve(
        self,
        contacts: Sequence[Contact],
        days: Sequence[datetime],
        segment: str,
        account_id: str | None = None,
    ) -> list[tuple[float, float, float]]:
        """Return the level and its range at each time. Later contacts do not count yet."""
        weights = self.weights(segment, account_id)
        points = []
        for day in days:
            values = level(relative_load([c for c in contacts if c.at <= day], day, segment))
            points.append(
                (
                    round(quantile(values, weights, 0.5), 2),
                    round(quantile(values, weights, RANGE[0]), 2),
                    round(quantile(values, weights, RANGE[1]), 2),
                )
            )
        return points

    def to_dict(self) -> dict[str, Any]:
        """Return a form that can be stored as JSON."""

        def _lists(values: dict[str, np.ndarray]) -> dict[str, list[float]]:
            return {key: [round(float(w), 5) for w in value] for key, value in values.items()}

        return {
            "grid": GRID.tolist(),
            "segments": _lists(self.segments),
            "accounts": _lists(self.accounts),
        }

    @staticmethod
    def from_dict(version: str, data: dict[str, Any]) -> RecoveryModel:
        """Read the stored form.

        Raises:
            ValueError: If it was made with another grid.
        """
        if data["grid"] != GRID.tolist():
            raise ValueError("This recovery model uses another grid. Train it again")

        def _arrays(values: dict[str, list[float]]) -> dict[str, np.ndarray]:
            return {k: np.array(v) / sum(v) for k, v in values.items()}

        return RecoveryModel(version, _arrays(data["segments"]), _arrays(data["accounts"]))
