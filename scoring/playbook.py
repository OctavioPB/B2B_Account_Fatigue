"""Playbook: the settings that a customer can change for scores and decisions.

A playbook never changes in place. Each change is a new version, and every
score and action records the version that produced it. Version 0 is the
built-in default.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from identity.models import ROLE_WEIGHTS, SeniorityLevel
from scoring.churn.model import CHURN_RISK_THRESHOLDS
from scoring.fatigue.cooldown import COOLDOWN_TTL_SECONDS
from scoring.fatigue.engine import _DEFAULT_WEIGHTS, _SEGMENT_WEIGHTS, _SEVERITY_THRESHOLDS
from scoring.models import ChurnRiskLevel, FatigueSeverity

_DAY = 86_400

# Limits for every customer. A playbook cannot switch off the protection of accounts.
MIN_NEGATIVE_SIGNAL_WEIGHT = 0.15
LIMITS: dict[str, dict[str, float]] = {
    "fatigue_thresholds.medium": {"min": 10, "max": 50},
    "fatigue_thresholds.high": {"min": 30, "max": 75},
    "fatigue_thresholds.critical": {"min": 50, "max": 90},
    "churn_thresholds.medium": {"min": 0.05, "max": 0.5},
    "churn_thresholds.high": {"min": 0.2, "max": 0.75},
    "churn_thresholds.critical": {"min": 0.4, "max": 0.95},
    "pause_days.high": {"min": 3, "max": 30},
    "pause_days.critical": {"min": 14, "max": 90},
    "contact_budget.account_per_week": {"min": 2, "max": 50},
    "contact_budget.person_per_week": {"min": 1, "max": 10},
    "team.weekly_hours": {"min": 1, "max": 5000},
    "team.hourly_cost": {"min": 0, "max": 1000},
    "variation_share": {"min": 0, "max": 0.2},
    "high_intent_score": {"min": 50, "max": 95},
    "fatigue_weights.negative_signal": {"min": MIN_NEGATIVE_SIGNAL_WEIGHT, "max": 1},
    "role_weights": {"min": 0, "max": 1},
}


def _limited(path: str) -> Any:
    limit = LIMITS[path]
    return Field(ge=limit["min"], le=limit["max"])


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Ordered(_Settings):
    """Three lower bounds that must rise."""

    @model_validator(mode="after")
    def _rising(self) -> Self:
        values = list(self.model_dump().values())
        if values != sorted(set(values)):
            raise ValueError("thresholds must rise: medium < high < critical")
        return self


class FatigueThresholds(_Ordered):
    """Lowest score of each severity."""

    medium: float = _limited("fatigue_thresholds.medium")
    high: float = _limited("fatigue_thresholds.high")
    critical: float = _limited("fatigue_thresholds.critical")


class ChurnThresholds(_Ordered):
    """Lowest probability of each risk level."""

    medium: float = _limited("churn_thresholds.medium")
    high: float = _limited("churn_thresholds.high")
    critical: float = _limited("churn_thresholds.critical")


class PauseDays(_Settings):
    """Length of the pause that a severity starts."""

    high: int = _limited("pause_days.high")
    critical: int = _limited("pause_days.critical")

    @model_validator(mode="after")
    def _critical_is_longer(self) -> Self:
        if self.critical <= self.high:
            raise ValueError("a critical pause must be longer than a high pause")
        return self


class ContactBudget(_Settings):
    """Limits of the Outreach Governor in any 7 days. One email to one person is one unit."""

    account_per_week: int = _limited("contact_budget.account_per_week")
    person_per_week: int = _limited("contact_budget.person_per_week")


_DEFAULT_BUDGET = ContactBudget(account_per_week=10, person_per_week=3)


class Team(_Settings):
    """Time that the whole team has for recommended actions, and what an hour costs."""

    weekly_hours: float = _limited("team.weekly_hours")
    hourly_cost: float = _limited("team.hourly_cost")


_DEFAULT_TEAM = Team(weekly_hours=40, hourly_cost=75)


class Playbook(_Settings):
    """All settings of one version."""

    fatigue_thresholds: FatigueThresholds
    fatigue_weights: dict[str, dict[str, float]]
    churn_thresholds: ChurnThresholds
    pause_days: PauseDays
    high_intent_score: float = _limited("high_intent_score")
    role_weights: dict[str, float]
    # Versions from before the Governor do not have it
    contact_budget: ContactBudget = _DEFAULT_BUDGET
    team: Team = _DEFAULT_TEAM
    #: Part of the decisions that choose another acceptable action (ADR 0012)
    variation_share: float = Field(
        0, ge=LIMITS["variation_share"]["min"], le=LIMITS["variation_share"]["max"]
    )

    @model_validator(mode="after")
    def _weights_are_complete(self) -> Self:
        if set(self.fatigue_weights) != {"DEFAULT", *_SEGMENT_WEIGHTS}:
            raise ValueError("fatigue_weights needs every segment and no others")
        for segment, weights in self.fatigue_weights.items():
            if set(weights) != set(_DEFAULT_WEIGHTS):
                raise ValueError(f"{segment} needs every fatigue component and no others")
            if any(not 0 <= w <= 1 for w in weights.values()):
                raise ValueError(f"{segment} weights must be between 0 and 1")
            if abs(sum(weights.values()) - 1) > 1e-6:
                raise ValueError(f"{segment} weights must total 1")
            if weights["negative_signal"] < MIN_NEGATIVE_SIGNAL_WEIGHT:
                raise ValueError(
                    f"{segment} negative_signal must be at least {MIN_NEGATIVE_SIGNAL_WEIGHT}"
                )
        if set(self.role_weights) != {level.value for level in SeniorityLevel}:
            raise ValueError("role_weights needs every seniority level and no others")
        if any(not 0 <= w <= 1 for w in self.role_weights.values()):
            raise ValueError("role_weights must be between 0 and 1")
        return self

    def weights_for(self, segment: str) -> dict[str, float]:
        """Return the fatigue weights of an account segment."""
        return self.fatigue_weights.get(segment, self.fatigue_weights["DEFAULT"])

    def severity(self, score: float) -> FatigueSeverity:
        """Return the severity of a fatigue score."""
        limits = self.fatigue_thresholds
        if score >= limits.critical:
            return FatigueSeverity.CRITICAL
        if score >= limits.high:
            return FatigueSeverity.HIGH
        return FatigueSeverity.MEDIUM if score >= limits.medium else FatigueSeverity.LOW

    def churn_risk(self, probability: float) -> ChurnRiskLevel:
        """Return the risk level of a churn probability."""
        limits = self.churn_thresholds
        if probability >= limits.critical:
            return ChurnRiskLevel.CRITICAL
        if probability >= limits.high:
            return ChurnRiskLevel.HIGH
        return ChurnRiskLevel.MEDIUM if probability >= limits.medium else ChurnRiskLevel.LOW

    @property
    def pause_seconds(self) -> dict[FatigueSeverity, int]:
        """Pause length per severity, in the form the cooldown engine uses."""
        return {
            **COOLDOWN_TTL_SECONDS,
            FatigueSeverity.HIGH: self.pause_days.high * _DAY,
            FatigueSeverity.CRITICAL: self.pause_days.critical * _DAY,
        }


def _built_in() -> Playbook:
    severity = {level: lower for lower, level in _SEVERITY_THRESHOLDS}
    # CHURN_RISK_THRESHOLDS holds upper bounds, so each one starts the next level
    churn = CHURN_RISK_THRESHOLDS
    return Playbook(
        fatigue_thresholds=FatigueThresholds(
            medium=severity[FatigueSeverity.MEDIUM],
            high=severity[FatigueSeverity.HIGH],
            critical=severity[FatigueSeverity.CRITICAL],
        ),
        fatigue_weights={"DEFAULT": _DEFAULT_WEIGHTS, **_SEGMENT_WEIGHTS},
        churn_thresholds=ChurnThresholds(
            medium=churn[ChurnRiskLevel.LOW],
            high=churn[ChurnRiskLevel.MEDIUM],
            critical=churn[ChurnRiskLevel.HIGH],
        ),
        pause_days=PauseDays(
            high=COOLDOWN_TTL_SECONDS[FatigueSeverity.HIGH] // _DAY,
            critical=COOLDOWN_TTL_SECONDS[FatigueSeverity.CRITICAL] // _DAY,
        ),
        high_intent_score=70,
        role_weights={level.value: weight for level, weight in ROLE_WEIGHTS.items()},
    )


DEFAULT_PLAYBOOK = _built_in()


def with_setting(playbook: Playbook, path: str, value: float) -> Playbook:
    """Return a copy with one other setting, such as ``fatigue_thresholds.high``.

    Raises:
        ValueError: If there is no such setting or the value is not allowed.
    """
    data = playbook.model_dump()
    *parents, name = path.split(".")
    node: Any = data
    for key in parents:
        node = node.get(key) if isinstance(node, dict) else None
    if not isinstance(node, dict) or isinstance(node.get(name, {}), dict):
        raise ValueError(f"Unknown setting: {path}")
    node[name] = value
    return Playbook.model_validate(data)


class PlaybookConflictError(RuntimeError):
    """Someone else saved a version first."""


@dataclass(frozen=True)
class PlaybookVersion:
    """A stored playbook."""

    version: int
    playbook: Playbook
    note: str | None = None
    created_by: str | None = None
    created_at: datetime | None = None


BUILT_IN = PlaybookVersion(0, DEFAULT_PLAYBOOK, note="Built-in default")

_COLUMNS = "version, settings::text AS settings, note, created_by, created_at"


def playbook_from_row(row: Any) -> PlaybookVersion:
    """Read a version from a row with the columns of ``tenant_playbooks``."""
    return PlaybookVersion(
        version=row["version"],
        playbook=Playbook.model_validate_json(row["settings"]),
        note=row["note"],
        created_by=row["created_by"],
        created_at=row["created_at"],
    )


async def load_playbook(conn: Any) -> PlaybookVersion:
    """Return the current version: the last one stored, or the built-in default."""
    row = await conn.fetchrow(
        f"SELECT {_COLUMNS} FROM tenant_playbooks ORDER BY version DESC LIMIT 1"  # noqa: S608
    )
    return playbook_from_row(row) if row else BUILT_IN


async def playbook_history(conn: Any, limit: int = 50) -> list[PlaybookVersion]:
    """Return the versions, newest first, ending with the built-in default."""
    rows = await conn.fetch(
        f"SELECT {_COLUMNS} FROM tenant_playbooks ORDER BY version DESC LIMIT $1",  # noqa: S608
        limit,
    )
    return [*map(playbook_from_row, rows), BUILT_IN]


async def save_playbook(
    conn: Any, playbook: Playbook, base_version: int, created_by: str, note: str | None = None
) -> PlaybookVersion:
    """Store a new version. Must run in a transaction.

    Args:
        conn: A tenant connection.
        playbook: Validated settings.
        base_version: The version that the change was made on.
        created_by: The person or token that made the change.
        note: Reason for the change.

    Raises:
        PlaybookConflictError: If ``base_version`` is no longer the current one.
    """
    conflict = f"Another version was saved after you opened version {base_version}"
    if (await load_playbook(conn)).version != base_version:
        raise PlaybookConflictError(conflict)
    row = await conn.fetchrow(
        f"""
        INSERT INTO tenant_playbooks (version, settings, note, created_by)
        VALUES ($1, $2::jsonb, $3, $4)
        ON CONFLICT (version) DO NOTHING RETURNING {_COLUMNS}
        """,  # noqa: S608
        base_version + 1,
        json.dumps(playbook.model_dump()),
        note,
        created_by,
    )
    if row is None:  # both saved at the same moment
        raise PlaybookConflictError(conflict)
    return playbook_from_row(row)
