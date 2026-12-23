"""The Governor's rules, without a database."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest

from governor.rules import (
    ABSOLUTE_RULES,
    ESSENTIAL,
    WINDOW,
    AccountState,
    Channel,
    Decision,
    Load,
    Mode,
    Purpose,
    SenderLimits,
    apply_mode,
    contact_units,
    evaluate,
)
from scoring.models import FatigueSeverity
from scoring.playbook import DEFAULT_PLAYBOOK, Playbook

NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)
LOW = FatigueSeverity.LOW
ANY = SenderLimits(frozenset(c.value for c in Channel), frozenset(p.value for p in Purpose))


def _loads(*days_ago: float, person: str | None = None, units: float = 1) -> list[Load]:
    return [Load(units, NOW - timedelta(days=d) + WINDOW, person) for d in days_ago]


def _ask(account: AccountState, channel=Channel.EMAIL, purpose=Purpose.DEAL, person=None, **kw):
    return evaluate(channel, purpose, person, account, DEFAULT_PLAYBOOK, **kw)


def test_units():
    assert contact_units(Channel.EMAIL, Purpose.DEAL) == 1
    assert contact_units(Channel.PHONE, Purpose.DEAL) == 2
    assert contact_units(Channel.PHONE, Purpose.REPLY) == 1
    assert contact_units(Channel.PHONE, Purpose.BILLING) == 0


def test_last_unit_is_allowed_and_the_next_one_waits():
    assert _ask(AccountState(LOW, loads=_loads(*[1] * 9))).rule_id == "within_limits"
    full = _ask(AccountState(LOW, loads=_loads(6, *[1] * 9)))
    assert (full.decision, full.rule_id) == (Decision.DELAY, "account_limit")
    assert full.retry_at == NOW + timedelta(days=1)  # when the oldest contact is 7 days old


def test_a_call_waits_for_two_units():
    result = _ask(AccountState(LOW, loads=_loads(6, 5, *[1] * 8)), Channel.PHONE)
    assert result.retry_at == NOW + timedelta(days=2)


@pytest.mark.parametrize("severity", [None, FatigueSeverity.MEDIUM, FatigueSeverity.HIGH])
def test_limit_is_halved_when_fatigue_is_unknown_or_higher(severity):
    result = _ask(AccountState(severity, loads=_loads(*[1] * 5)))
    assert (result.rule_id, result.usage["account_limit"]) == ("account_limit", 5)


def test_person_limit():
    loads = _loads(3, 2, 1, person="cfo")
    assert _ask(AccountState(LOW, loads=loads), person="cfo").rule_id == "person_limit"
    assert _ask(AccountState(LOW, loads=loads), person="cto").rule_id == "within_limits"
    assert _ask(AccountState(LOW, loads=loads)).rule_id == "within_limits"


def test_pause_and_opt_out():
    until = NOW + timedelta(days=6)
    paused = _ask(AccountState(LOW, paused_until=until))
    assert (paused.decision, paused.retry_at) == (Decision.DELAY, until)
    both = _ask(AccountState(LOW, paused_until=until, opted_out=True))
    assert (both.decision, both.rule_id) == (Decision.DENY, "opted_out")


@pytest.mark.parametrize("purpose", sorted(ESSENTIAL))
def test_essential_messages_are_never_stopped(purpose):
    worst = AccountState(
        FatigueSeverity.CRITICAL, NOW + timedelta(days=30), True, _loads(*[1] * 50)
    )
    assert _ask(worst, purpose=purpose).decision == Decision.ALLOW


class TestSender:
    def test_only_registered_channels_and_purposes(self):
        sender = SenderLimits(frozenset({"EMAIL"}), frozenset({"MARKETING"}))
        account = AccountState(LOW)
        assert _ask(account, purpose=Purpose.MARKETING, sender=sender).decision == Decision.ALLOW
        for channel, purpose in (
            (Channel.PHONE, Purpose.MARKETING),
            (Channel.EMAIL, Purpose.LEGAL),  # cannot declare itself essential
        ):
            result = _ask(account, channel, purpose, sender=sender)
            assert (result.decision, result.rule_id) == (Decision.DENY, "sender_not_permitted")

    def test_daily_limit(self):
        recent = [NOW - timedelta(hours=h) for h in (20, 10, 1)]
        sender = SenderLimits(ANY.channels, ANY.purposes, 2, recent)
        result = _ask(AccountState(LOW), sender=sender)
        assert result.rule_id == "sender_limit"
        # One of the last two has to be a day old
        assert result.retry_at == NOW + timedelta(hours=14)


def test_contact_larger_than_the_limit_is_denied():
    settings = DEFAULT_PLAYBOOK.model_dump()
    settings["contact_budget"] = {"account_per_week": 2, "person_per_week": 1}
    result = evaluate(
        Channel.PHONE,
        Purpose.DEAL,
        None,
        AccountState(FatigueSeverity.MEDIUM),
        Playbook.model_validate(settings),
    )
    assert (result.decision, result.rule_id) == (Decision.DENY, "over_limit")


def test_old_playbooks_get_the_default_budget():
    settings = DEFAULT_PLAYBOOK.model_dump()
    del settings["contact_budget"]
    assert Playbook.model_validate(settings) == DEFAULT_PLAYBOOK


def test_modes():
    paused = _ask(AccountState(LOW, paused_until=NOW + timedelta(days=1)))
    assert apply_mode(paused, Mode.OBSERVE) == apply_mode(paused, Mode.WARN) == Decision.ALLOW
    assert apply_mode(paused, Mode.ENFORCE) == Decision.DELAY
    opted_out = _ask(AccountState(LOW, opted_out=True))
    assert opted_out.rule_id in ABSOLUTE_RULES
    assert all(apply_mode(opted_out, mode) == Decision.DENY for mode in Mode)


def test_retry_date_is_always_enough():
    """At the returned date, the same request is allowed, and never earlier."""
    rng = random.Random(7)
    for _ in range(500):
        people = ["a", "b", None]
        loads = [
            Load(rng.choice([0.5, 1, 2]), NOW + timedelta(hours=rng.randint(1, 168)), p)
            for p in rng.choices(people, k=rng.randint(0, 25))
        ]
        severity, person = rng.choice([LOW, None]), rng.choice(people)
        channel = rng.choice(list(Channel))
        result = _ask(AccountState(severity, loads=loads), channel, person=person)
        when = NOW
        for _ in range(3):  # the person's limit can apply after the account's
            if result.decision == Decision.ALLOW:
                break
            assert result.retry_at > when
            when = result.retry_at
            left = [x for x in loads if x.frees_at > when]
            result = _ask(AccountState(severity, loads=left), channel, person=person)
        assert result.decision == Decision.ALLOW
