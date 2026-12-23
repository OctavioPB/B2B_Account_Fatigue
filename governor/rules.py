"""The Governor's rules. Pure functions, without a database or a clock."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum

from scoring.models import FatigueSeverity
from scoring.playbook import Playbook

WINDOW = timedelta(days=7)
DAY = timedelta(days=1)


class Channel(str, Enum):
    """How the account is contacted. Same values as the contact history."""

    EMAIL = "EMAIL"
    PHONE = "PHONE"
    LINKEDIN = "LINKEDIN"
    MEETING = "MEETING"
    WEBINAR = "WEBINAR"


class Purpose(str, Enum):
    """Why the account is contacted, as declared by the sender."""

    PROSPECTING = "PROSPECTING"
    MARKETING = "MARKETING"
    DEAL = "DEAL"
    CUSTOMER_SUCCESS = "CUSTOMER_SUCCESS"
    REPLY = "REPLY"
    SUPPORT = "SUPPORT"
    SECURITY = "SECURITY"
    BILLING = "BILLING"
    LEGAL = "LEGAL"


ESSENTIAL = frozenset({Purpose.SUPPORT, Purpose.SECURITY, Purpose.BILLING, Purpose.LEGAL})


class Decision(str, Enum):
    """Answer to a sender."""

    ALLOW = "ALLOW"
    DELAY = "DELAY"
    DENY = "DENY"


class Mode(str, Enum):
    """How much a tenant lets the Governor decide."""

    OBSERVE = "observe"
    WARN = "warn"
    ENFORCE = "enforce"


OVERRIDE_REASONS = (
    "CUSTOMER_ASKED",
    "AGREED_MEETING",
    "DEAL_DEADLINE",
    "WRONG_DATA",
    "SERVICE_UNAVAILABLE",
)

# A person cannot override these, and they apply in every mode
ABSOLUTE_RULES = frozenset({"opted_out", "sender_not_permitted"})


def contact_units(channel: Channel, purpose: Purpose) -> float:
    """Return how much of the budget a contact with one person uses."""
    if purpose in ESSENTIAL:
        return 0.0
    units = 2.0 if channel == Channel.PHONE else 1.0
    return units / 2 if purpose == Purpose.REPLY else units


@dataclass(frozen=True, slots=True)
class Load:
    """A past or reserved contact, which uses the budget until ``frees_at``."""

    units: float
    frees_at: datetime
    person_key: str | None = None


@dataclass(frozen=True, slots=True)
class SenderLimits:
    """What a registered sender may do, and when it contacted accounts in the last day."""

    channels: frozenset[str]
    purposes: frozenset[str]
    daily_limit: int | None = None
    recent: Sequence[datetime] = ()


@dataclass(frozen=True, slots=True)
class AccountState:
    """What is known about an account at the moment of the decision."""

    severity: FatigueSeverity | None = None
    paused_until: datetime | None = None
    opted_out: bool = False
    loads: Sequence[Load] = ()


@dataclass(frozen=True, slots=True)
class Evaluation:
    """Result of the rules, before the mode is applied."""

    decision: Decision
    rule_id: str
    reason: str
    retry_at: datetime | None = None
    usage: dict[str, float] = field(default_factory=dict)


def account_limit(playbook: Playbook, severity: FatigueSeverity | None) -> float:
    """Return the account's limit for 7 days. Unknown fatigue counts as medium."""
    limit = float(playbook.contact_budget.account_per_week)
    return limit if severity == FatigueSeverity.LOW else limit / 2


def _free_at(loads: Sequence[Load], units: float, limit: float) -> datetime | None:
    """Return when the units fit, or None if they fit now."""
    used = sum(load.units for load in loads)
    if used + units <= limit:
        return None
    for load in sorted(loads, key=lambda item: item.frees_at):
        used -= load.units
        if used + units <= limit:
            return load.frees_at
    raise ValueError("units exceed the limit")  # the caller checks this first


def evaluate(
    channel: Channel,
    purpose: Purpose,
    person_key: str | None,
    account: AccountState,
    playbook: Playbook,
    sender: SenderLimits | None = None,
) -> Evaluation:
    """Apply the rules in the order of ADR 0009.

    Args:
        channel: Requested channel.
        purpose: Declared purpose.
        person_key: Who would be contacted, or None if the sender did not say.
        account: State of the account. ``loads`` must contain only what still counts.
        playbook: The tenant's limits.
        sender: Limits of the registered sender, or None for a person.
    """
    units = contact_units(channel, purpose)
    limit = account_limit(playbook, account.severity)
    person_limit = float(playbook.contact_budget.person_per_week)
    of_person = [x for x in account.loads if person_key and x.person_key == person_key]
    usage = {
        "account_used": round(sum(x.units for x in account.loads), 2),
        "account_limit": limit,
        "person_used": round(sum(x.units for x in of_person), 2),
        "person_limit": person_limit,
        "units": units,
    }

    def _result(
        decision: Decision, rule: str, reason: str, retry_at: datetime | None = None
    ) -> Evaluation:
        return Evaluation(decision, rule, reason, retry_at, usage)

    if sender is not None and (
        channel.value not in sender.channels or purpose.value not in sender.purposes
    ):
        return _result(
            Decision.DENY,
            "sender_not_permitted",
            f"This sender is not registered for {channel.value} with purpose {purpose.value}",
        )
    if purpose in ESSENTIAL:
        return _result(Decision.ALLOW, "essential_purpose", "Essential messages have no limit")
    if account.opted_out:
        return _result(Decision.DENY, "opted_out", "This person asked not to be contacted")
    if sender is not None and sender.daily_limit is not None:
        recent = sorted(sender.recent)
        if len(recent) >= sender.daily_limit:
            return _result(
                Decision.DELAY,
                "sender_limit",
                f"This sender reached its limit of {sender.daily_limit} contacts per day",
                recent[len(recent) - sender.daily_limit] + DAY,
            )
    if account.paused_until is not None:
        return _result(
            Decision.DELAY,
            "account_paused",
            "Outreach to this account is paused because its fatigue is high",
            account.paused_until,
        )
    if units > min(limit, person_limit if person_key else limit):
        return _result(Decision.DENY, "over_limit", "This contact is larger than the whole limit")
    if free_at := _free_at(account.loads, units, limit):
        return _result(
            Decision.DELAY,
            "account_limit",
            f"The account's limit of {limit:g} units in 7 days would be exceeded",
            free_at,
        )
    if person_key and (free_at := _free_at(of_person, units, person_limit)):
        return _result(
            Decision.DELAY,
            "person_limit",
            f"The limit of {person_limit:g} units per person in 7 days would be exceeded",
            free_at,
        )
    return _result(Decision.ALLOW, "within_limits", "The contact is within the limits")


def apply_mode(evaluation: Evaluation, mode: Mode) -> Decision:
    """Return the answer for the sender."""
    if mode == Mode.ENFORCE or evaluation.rule_id in ABSOLUTE_RULES:
        return evaluation.decision
    return Decision.ALLOW
