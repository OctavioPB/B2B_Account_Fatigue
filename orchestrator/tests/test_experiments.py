"""Controlled variation, tests by account and estimates from logged decisions."""

from __future__ import annotations

import json
import random
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import asyncpg
import numpy as np
import pytest

from orchestrator.decision_log import eligible_actions
from orchestrator.experiments import trial
from orchestrator.experiments.evaluation import action_effect, compare_with_rules
from orchestrator.experiments.log import Logged, features, fetch_decisions
from orchestrator.experiments.selection import (
    ActionTest,
    Selection,
    acceptable,
    is_treated,
    select,
)
from orchestrator.experiments.sequential import Interval, accounts_needed, difference
from orchestrator.models import ActionType
from scoring.models import AccountFatigueScore, FatigueSeverity

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
SEND, WAIT = ActionType.RE_ENGAGE, ActionType.NURTURE
RESTED = AccountFatigueScore("a", "a.com", 10.0, FatigueSeverity.LOW)
TIRED = AccountFatigueScore("a", "a.com", 40.0, FatigueSeverity.MEDIUM)
TEST = ActionTest("t1", "seed", SEND, WAIT)


def responded(outcome: dict[str, bool]) -> float:
    return float(outcome["responded"])


def pick(*args, **options) -> Selection:
    found = select(*args, **options)
    assert found is not None
    return found


def between(*args) -> Interval:
    found = difference(*args)
    assert found is not None
    return found


def simulate(
    n: int = 2000,
    accounts: int = 500,
    p_send: float = 0.7,
    effect: float = 0.15,
    seed: int = 0,
    policy: str = "variation",
) -> list[Logged]:
    """Random decisions. SEND raises the chance of a reply, more so with high intent."""
    rng = np.random.default_rng(seed)
    result = []
    for i in range(n):
        intent = float(rng.random())
        is_sent = policy == "rules" or rng.random() < p_send
        chance = 0.1 + 0.3 * intent + (effect if is_sent else 0)
        result.append(
            Logged(
                str(i),
                f"a{i % accounts}",
                NOW + timedelta(hours=i),
                policy,
                (SEND.value, WAIT.value),
                SEND.value if is_sent else WAIT.value,
                1.0 if policy == "rules" else (p_send if is_sent else 1 - p_send),
                (0.2, intent, 0.3, 0.0, 0.0, 0.0),
                False,
                {
                    "responded": bool(rng.random() < chance),
                    "met": False,
                    "opted_out": False,
                    "lost": False,
                },
                NOW + timedelta(hours=i, days=32),
            )
        )
    return result


class TestSelection:
    @pytest.mark.parametrize(
        "action", [ActionType.COOLDOWN, ActionType.DEAL_REVIEW, ActionType.EXEC_ESCALATION]
    )
    def test_protected_actions_never_vary(self, action):
        assert acceptable(action, RESTED) == (action,)
        assert select(action, "a", RESTED, 0.2) is None

    @pytest.mark.parametrize("fatigue", [None, TIRED])
    def test_no_added_pressure_without_a_low_known_fatigue(self, fatigue):
        assert select(WAIT, "a", fatigue, 0.2) is None
        assert ActionType.RE_ENGAGE in acceptable(WAIT, RESTED)

    def test_the_logged_probability_is_the_real_one(self):
        rng = random.Random(1)
        chosen = [pick(SEND, "a", RESTED, 0.2, rng=rng) for _ in range(20_000)]
        assert all(c.eligible[0] == SEND for c in chosen)
        for action in acceptable(SEND, RESTED):
            same = [c for c in chosen if c.action == action]
            assert len(same) / len(chosen) == pytest.approx(same[0].probability, abs=0.01)

    def test_off_means_the_rules(self):
        assert select(SEND, "a", RESTED, 0.0) is None

    def test_a_test_keeps_the_group_of_an_account(self):
        groups = {a: pick(SEND, a, RESTED, 0.0, TEST).action for a in map(str, range(1000))}
        assert groups == {a: pick(SEND, a, RESTED, 0.0, TEST).action for a in groups}
        assert sum(g == WAIT for g in groups.values()) == pytest.approx(500, abs=60)
        assert all((g == WAIT) == is_treated("seed", a) for a, g in groups.items())

    def test_a_test_does_not_touch_other_states(self):
        assert select(ActionType.DEAL_REVIEW, "a", RESTED, 0.0, TEST) is None


class TestInterval:
    def test_daily_looks_do_not_create_false_results(self):
        """Without any effect, at most 5% of tests ever show one. A usual interval does worse."""
        rng = np.random.default_rng(3)
        ours = usual = 0
        for _ in range(300):
            treated, y = rng.random(1000) < 0.5, (rng.random(1000) < 0.2).astype(float)
            looks = range(120, 1001, 40)
            found = [difference(treated[:n], y[:n], 1000) for n in looks]
            ours += any(f and (f.low > 0 or f.high < 0) for f in found)
            for n in looks:
                t, o = treated[:n], y[:n]
                error = np.sqrt(o[t].var() / t.sum() + o[~t].var() / (~t).sum())
                if abs(o[t].mean() - o[~t].mean()) > 1.96 * error:
                    usual += 1
                    break
        assert ours / 300 <= 0.05
        assert usual / 300 > 0.1

    def test_planned_size_finds_the_effect(self):
        rng = np.random.default_rng(4)
        n = accounts_needed(0.2, 0.15)
        found = 0
        for _ in range(200):
            treated = rng.random(n) < 0.5
            y = rng.random(n) < np.where(treated, 0.35, 0.2)
            found += between(treated, y, n).low > 0
        assert found / 200 >= 0.75

    def test_small_groups_show_nothing(self):
        assert difference(np.arange(90) % 2 == 0, np.zeros(90), 500) is None

    def test_no_event_is_not_certainty(self):
        found = between(np.arange(200) % 2 == 0, np.zeros(200), 500)
        assert found.low < -0.03 and found.high > 0.03

    def test_smaller_effects_need_more_accounts(self):
        assert accounts_needed(0.2, 0.05) > 3 * accounts_needed(0.2, 0.1)


class TestEffect:
    def test_finds_a_known_effect(self):
        covered = 0
        for seed in range(40):
            found = action_effect(simulate(seed=seed), SEND.value, WAIT.value, responded)
            assert found.low is not None and found.high is not None
            covered += found.low < 0.15 < found.high
        assert covered >= 35
        assert found.value == pytest.approx(0.15, abs=0.08)
        assert found.accounts == 500

    def test_decisions_of_the_rules_alone_say_nothing(self):
        found = action_effect(simulate(policy="rules"), SEND.value, WAIT.value, responded)
        assert (found.value, found.problem) == (None, "TOO_FEW_ACCOUNTS")

    def test_few_events(self):
        silent = [
            replace(d, outcome={**(d.outcome or {}), "responded": i < 5})
            for i, d in enumerate(simulate())
        ]
        found = action_effect(silent, SEND.value, WAIT.value, responded)
        assert (found.value, found.problem) == (None, "TOO_FEW_EVENTS")

    def test_groups_that_someone_else_chose(self):
        """The log says 50%, but accounts with high intent got the action."""
        chosen = [
            replace(d, action=SEND.value if d.features[1] > 0.5 else WAIT.value, probability=0.5)
            for d in simulate()
        ]
        found = action_effect(chosen, SEND.value, WAIT.value, responded)
        assert (found.value, found.problem) == (None, "GROUPS_NOT_COMPARABLE")


class TestPolicy:
    def test_the_rules_equal_themselves(self):
        decisions = simulate()
        policy = {d.action_id: {SEND.value: 1.0} for d in decisions}
        found = compare_with_rules(decisions, policy, responded)
        assert (found.difference.value, found.coverage) == (0.0, 1.0)

    def test_a_worse_policy(self):
        decisions = simulate(n=4000)
        policy = {d.action_id: {WAIT.value: 1.0} for d in decisions}
        found = compare_with_rules(decisions, policy, responded)
        assert found.difference.high is not None and found.difference.high < 0
        assert found.difference.value == pytest.approx(-0.15, abs=0.06)

    def test_coverage_counts_what_the_log_cannot_answer(self):
        random_ones = simulate(n=600)
        fixed = [replace(d, action_id=f"r{d.action_id}") for d in simulate(n=400, policy="rules")]
        decisions = random_ones + fixed
        policy = {d.action_id: {WAIT.value: 1.0} for d in decisions}
        assert compare_with_rules(decisions, policy, responded).coverage == 0.6

    def test_no_data(self):
        found = compare_with_rules([], {}, responded)
        assert (found.coverage, found.difference.problem) == (0.0, "TOO_FEW_ACCOUNTS")


def test_missing_scores_have_their_own_column():
    inputs = {"fatigue": {"score": 0}, "intent": None, "churn": {"probability": 0.4}}
    assert features(inputs) == (0.0, 0.5, 0.4, 0.0, 1.0, 0.0)


# --- With a database ---------------------------------------------------------------------------


async def add_decisions(db, rows, action=SEND, policy="rules", eligible=None, probability=1.0):
    """Store one decision per new account. ``rows`` are outcomes (responded, opted out)."""
    eligible = eligible or (action,)
    async with db.transaction() as conn:
        for chosen, (replied, opted_out) in rows:
            domain = f"{uuid.uuid4().hex[:12]}.com"
            account = await conn.fetchval(
                "INSERT INTO accounts (domain) VALUES ($1) RETURNING id", domain
            )
            key = await conn.fetchval(
                "INSERT INTO next_best_actions (account_id, account_domain, action_type, "
                "rationale, priority, created_at, expires_at) "
                "VALUES ($1, $2, $3::text::nba_action_type, 'x', 1, $4, $4) RETURNING id",
                account,
                domain,
                chosen.value,
                NOW,
            )
            await conn.execute(
                "INSERT INTO nba_decisions (action_id, account_id, account_domain, decided_at, "
                "policy, rule_id, playbook_version, inputs, eligible_actions, chosen_action, "
                "selection_probability) VALUES ($1, $2, $3, $4, $5, 'x', 0, $6::jsonb, $7, $8, $9)",
                key,
                account,
                domain,
                NOW,
                policy,
                json.dumps({"fatigue": None, "intent": None, "churn": None, "pause": None}),
                [a.value for a in eligible],
                chosen.value,
                probability,
            )
            if replied is not None:
                await conn.execute(
                    "INSERT INTO account_outcomes VALUES ($1, $2, 30, $3, FALSE, FALSE, $4, "
                    "FALSE, FALSE, $5)",
                    key,
                    account,
                    replied,
                    opted_out,
                    NOW + timedelta(days=32),
                )


async def begin(db, **changes):
    options = {
        "name": "Wait or write",
        "rule_action": SEND,
        "alternative": WAIT,
        "measure": "RESPONDED",
        "effect": 0.2,
        "created_by": "Ana",
        **changes,
    }
    async with db.transaction() as conn:
        await trial.start(conn, **options)
        return await trial.running(conn)


def outcomes(n, replies, opt_outs=0):
    return [(i < replies, i >= n - opt_outs) for i in range(n)]


async def add_test_groups(db, test, rules, alternative):
    rows = [(SEND, r) for r in rules] + [(WAIT, r) for r in alternative]
    await add_decisions(db, rows, SEND, f"test:{test['id']}", (SEND, WAIT), 0.5)


class TestTrial:
    async def test_the_measure_is_fixed_before_the_start(self, tenant_db):
        test = await begin(tenant_db)
        assert (test["measure"], test["horizon"], test["usual_rate"]) == ("RESPONDED", 30, None)
        assert test["accounts_needed"] == accounts_needed(0.2, 0.2)
        with pytest.raises(trial.TrialError, match="already running"):
            await begin(tenant_db)

    async def test_usual_rate_comes_from_the_history(self, tenant_db):
        await add_decisions(tenant_db, [(SEND, o) for o in outcomes(100, 40)])
        assert (await begin(tenant_db))["usual_rate"] == pytest.approx(0.4)

    @pytest.mark.parametrize("pair", [(ActionType.COOLDOWN, SEND), (SEND, ActionType.DEAL_REVIEW)])
    async def test_only_what_the_rules_accept(self, tenant_db, pair):
        with pytest.raises(trial.TrialError, match="do not accept"):
            await begin(tenant_db, rule_action=pair[0], alternative=pair[1])

    @pytest.mark.parametrize(
        ("rules", "alternative", "status"),
        [
            (outcomes(20, 2), outcomes(20, 10), "TOO_EARLY"),
            (outcomes(120, 12), outcomes(120, 72), "BETTER"),
            (outcomes(120, 72), outcomes(120, 12), "WORSE"),
            (outcomes(120, 12), outcomes(120, 60, 50), "MORE_OPT_OUTS"),
            (outcomes(60, 12), outcomes(60, 12), "RUNNING"),
            (outcomes(200, 40), outcomes(200, 40), "NO_CLEAR_DIFFERENCE"),
        ],
    )
    async def test_status(self, tenant_db, rules, alternative, status):
        test = await begin(tenant_db)
        await add_test_groups(tenant_db, test, rules, alternative)
        async with tenant_db.transaction() as conn:
            assert (await trial.results(conn, test))["status"] == status
            stopped = await trial.stop_if_harmful(conn, datetime.now(UTC))
            assert stopped == (status in ("WORSE", "MORE_OPT_OUTS"))
            last = await trial.latest(conn)
            assert last is not None
            assert (last["ended_at"] is not None) == stopped
            if stopped:
                assert last["result"]["ended_because"] == status
                assert await trial.current_test(conn) is None

    async def test_nothing_to_end(self, tenant_db):
        async with tenant_db.transaction() as conn:
            assert not await trial.end(conn, "STOPPED_BY_PERSON")
            assert not await trial.stop_if_harmful(conn, datetime.now(UTC))
            assert await trial.latest(conn) is None


async def test_outcomes_are_used_only_once_known(tenant_db):
    await add_decisions(tenant_db, [(SEND, (True, False))])
    async with tenant_db.acquire() as conn:
        early = await fetch_decisions(conn, NOW, NOW + timedelta(days=20))
        late = await fetch_decisions(conn, NOW, NOW + timedelta(days=40))
    assert early[0].outcome is None
    assert late[0].outcome is not None and late[0].outcome["responded"]
    assert (late[0].rule_choice, late[0].is_random) == ("RE_ENGAGE", False)


async def test_new_tables_cannot_be_changed(tenant_db):
    for table in ("policy_shadow", "action_effects"):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with tenant_db.acquire() as conn:
                await conn.execute(f"DELETE FROM {table}")


def test_first_eligible_is_the_choice_of_the_rules():
    assert all(eligible_actions(a)[0] == a for a in ActionType)
