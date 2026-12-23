"""The bandit learns only from the past, and nothing follows it."""

from __future__ import annotations

import importlib
import sys
from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.experiments.log import Logged
from orchestrator.models import ActionType
from orchestrator.tests.test_experiments import NOW, SEND, WAIT, add_decisions, outcomes, simulate


@pytest.fixture
def rl(monkeypatch):
    """The isolated package, with its flag. Unloaded afterwards."""
    monkeypatch.setenv("FEATURE_RL_ORCHESTRATOR", "true")
    names = ("orchestrator.rl", "orchestrator.rl.bandit", "orchestrator.rl.shadow")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    yield importlib.import_module("orchestrator.rl.shadow")
    for name in names:
        sys.modules.pop(name, None)


def test_learns_the_better_action(rl):
    bandit = rl.Bandit(simulate(n=3000, effect=0.3))
    chosen = bandit.probabilities(simulate(n=1, seed=9)[0])
    assert chosen[SEND.value] > 0.95
    worse = rl.Bandit(simulate(n=3000, effect=-0.1, p_send=0.5))
    assert worse.probabilities(simulate(n=1, seed=9)[0])[WAIT.value] > 0.9


def test_an_opt_out_outweighs_a_reply(rl):
    outcome = {"responded": True, "opted_out": True}
    assert rl.reward(outcome) == -2.0


def test_a_limited_account_stays_with_the_rules(rl):
    bandit = rl.Bandit(simulate())
    pause = replace(
        simulate(n=1)[0], eligible=(ActionType.COOLDOWN.value, SEND.value), is_limited=True
    )
    assert bandit.probabilities(pause) == {"COOLDOWN": 1.0}


def test_unknown_actions_are_not_chosen(rl):
    bandit = rl.Bandit(simulate())
    other = replace(simulate(n=1)[0], eligible=("PRICING_TRIGGER", "ACCELERATE"))
    assert bandit.probabilities(other) == {"PRICING_TRIGGER": 1.0}


def test_too_little_history(rl):
    with pytest.raises(ValueError, match="200"):
        rl.Bandit(simulate(n=199))


def test_each_week_uses_only_known_outcomes(rl, monkeypatch):
    seen: list[tuple[int, object]] = []
    genuine = rl.Bandit

    def spy(past: list[Logged]):
        bandit = genuine(past)
        seen.append((len(past), max(d.known_at for d in past if d.known_at)))
        return bandit

    monkeypatch.setattr(rl, "Bandit", spy)
    decisions = simulate(n=2000)
    chosen = rl.choose(decisions, {decisions[-1].action_id})
    assert len(seen) == len({week for _, _, week in chosen}) > 3
    for (_, last), week in zip(seen, sorted({w for _, _, w in chosen}), strict=True):
        assert last <= week
    assert all(d.known_at > week and d.decided_at >= week for d, _, week in chosen)
    assert decisions[-1].action_id not in {d.action_id for d, _, _ in chosen}


async def test_run_and_report(rl, tenant_db):
    """SEND gets no replies and WAIT many, so the bandit is better than the rules."""
    both = {"action": SEND, "policy": "variation", "eligible": (SEND, WAIT), "probability": 0.5}
    rows = [(SEND, o) for o in outcomes(150, 10)] + [(WAIT, o) for o in outcomes(150, 100)]
    await add_decisions(tenant_db, rows, **both)
    empty = await rl.report(tenant_db, NOW + timedelta(days=33))
    assert empty["criteria"]["covers_90_percent"] is False
    assert empty["next_step"] == "Stay with the rules"

    async with tenant_db.transaction() as conn:  # the same accounts, two months later
        await conn.execute(
            """
            WITH old AS (SELECT * FROM nba_decisions), added AS (
                INSERT INTO next_best_actions (id, account_id, account_domain, action_type,
                    rationale, priority, created_at, expires_at)
                SELECT md5(action_id::text)::uuid, account_id, account_domain,
                       chosen_action::nba_action_type, 'x', 1, decided_at, decided_at
                FROM old RETURNING id)
            SELECT COUNT(*) FROM added
            """
        )
        await conn.execute(
            """
            INSERT INTO nba_decisions SELECT md5(action_id::text)::uuid, account_id,
                account_domain, decided_at + INTERVAL '60 days', policy, rule_id,
                playbook_version, inputs, eligible_actions, chosen_action, selection_probability
            FROM nba_decisions
            """
        )
        await conn.execute(
            """
            INSERT INTO account_outcomes SELECT md5(action_id::text)::uuid, account_id,
                horizon_days, replied, met, stage_changed, opted_out, won, lost,
                computed_at + INTERVAL '60 days' FROM account_outcomes
            """
        )
    later = NOW + timedelta(days=100)
    assert await rl.run(tenant_db, later) == {"decisions": 600, "chosen": 300}
    assert (await rl.run(tenant_db, later))["chosen"] == 0  # stored once
    found = await rl.report(tenant_db, later)
    assert (found["coverage"], found["violations"], found["open_decisions"]) == (1.0, 0, 300)
    assert found["difference"]["low"] > 0.3
    assert all(found["criteria"].values())
    assert "new ADR" in found["next_step"]
