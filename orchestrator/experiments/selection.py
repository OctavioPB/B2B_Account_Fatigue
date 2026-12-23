"""Chooses between actions that the rules accept, with a known probability (ADR 0012).

Only for states where the rules leave a choice. A pause, a deal review and an executive
escalation never vary.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass
from typing import Any

from orchestrator.decision_log import eligible_actions
from orchestrator.models import ActionType
from scoring.models import AccountFatigueScore, FatigueSeverity

VARIATION = "variation"


@dataclass(frozen=True, slots=True)
class ActionTest:
    """A running test of one action against the choice of the rules."""

    id: str
    seed: str
    rule_action: ActionType
    alternative: ActionType

    @property
    def policy(self) -> str:
        """Its name in the decision log."""
        return f"test:{self.id}"


@dataclass(frozen=True, slots=True)
class Selection:
    """The chosen action, and the real probability that it was chosen.

    Every action in ``eligible`` had a probability above zero. The first is the choice of
    the rules.
    """

    action: ActionType
    policy: str
    eligible: tuple[ActionType, ...]
    probability: float


def is_treated(seed: str, account_id: str) -> bool:
    """Return the group of an account. It never changes during a test."""
    digest = hashlib.sha256(f"{seed}|{account_id}".encode()).digest()
    return digest[0] < 128


def acceptable(
    rule_choice: ActionType, fatigue: AccountFatigueScore | None
) -> tuple[ActionType, ...]:
    """Return the actions that can replace the rules' choice, which comes first.

    More pressure than the rules chose needs a fatigue score that is known and low.
    """
    is_rested = fatigue is not None and fatigue.severity == FatigueSeverity.LOW
    options = eligible_actions(rule_choice)
    if rule_choice == ActionType.NURTURE and not is_rested:
        return options[:1]
    return options


def select(
    rule_choice: ActionType,
    account_id: str,
    fatigue: AccountFatigueScore | None,
    share: float,
    test: ActionTest | None = None,
    rng: random.Random | None = None,
) -> Selection | None:
    """Choose an action for a state. Returns None if the rules decide.

    Args:
        rule_choice: What the rules recommend.
        account_id: The account.
        fatigue: Its fatigue score, if known.
        share: Part of the decisions that differ from the rules.
        test: The running test, which comes before the variation.
        rng: Source of chance. Default: the operating system.
    """
    options = acceptable(rule_choice, fatigue)
    if test and test.rule_action == rule_choice and test.alternative in options:
        chosen = test.alternative if is_treated(test.seed, account_id) else rule_choice
        return Selection(chosen, test.policy, (rule_choice, test.alternative), 0.5)
    if share <= 0 or len(options) == 1:
        return None
    rng = rng or random.SystemRandom()
    if rng.random() < share:
        others = options[1:]
        return Selection(rng.choice(others), VARIATION, options, share / len(others))
    return Selection(rule_choice, VARIATION, options, 1 - share)


def to_log(selection: Selection, rule: str) -> dict[str, Any]:
    """Return what the decision log stores about a selection."""
    return {
        "policy": selection.policy,
        "eligible": [a.value for a in selection.eligible],
        "probability": selection.probability,
        "rule_id": rule,
    }
