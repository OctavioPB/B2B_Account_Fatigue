"""The priority list, line by line, and the effects that it uses."""

from __future__ import annotations

from datetime import timedelta

import fakeredis
import pytest

from orchestrator.decision_log import record_event
from orchestrator.experiments import trial
from orchestrator.models import ActionType
from orchestrator.tests.test_experiments import NOW as DECIDED
from orchestrator.tests.test_experiments import SEND, WAIT, add_decisions, outcomes
from pipelines import jobs
from pipelines.reports.priority import Candidate, plan, priority_list, value_of
from pipelines.tests.test_transforms import NOW, add_account, fetchrow
from pipelines.transforms.effects import latest_effects, run_effects
from pipelines.transforms.nba import run_nba
from scoring.playbook import DEFAULT_PLAYBOOK, Team, save_playbook

TEAM = Team(weekly_hours=4, hourly_cost=100)


def candidate(domain="a.com", action=ActionType.DEAL_REVIEW, **values) -> Candidate:
    fields = {"amount": 100_000.0, "churn": 0.5, "fatigue": 20.0, **values}
    return Candidate(domain, None, action, NOW, **fields)


class TestFormula:
    def test_every_part(self):
        line = value_of(candidate(action=ActionType.EXEC_ESCALATION), TEAM, {})
        # 100,000 × 0.5 × 15%, 2 hours, and 1% × 20/100 of the amount
        assert (line["gain"], line["time_cost"], line["fatigue_cost"]) == (7500, 200, 200)
        assert line["net_value"] == 7100
        assert line["risk_after"] == pytest.approx(0.425)

    def test_a_review_is_not_a_contact(self):
        assert value_of(candidate(), TEAM, {})["fatigue_cost"] == 0

    def test_unknown_fatigue_is_not_good_news(self):
        lines = [
            value_of(candidate(action=SEND, fatigue=f), TEAM, {})["fatigue_cost"]
            for f in (None, 20)
        ]
        assert lines[0] > lines[1]

    def test_a_measured_effect_replaces_the_assumption(self):
        line = value_of(candidate(action=SEND), TEAM, {SEND: 0.1})
        assert line["is_measured"]
        assert line["risk_before"] - line["risk_after"] == pytest.approx(0.1 + 0.5 * 0.02)
        harm = value_of(candidate(action=SEND), TEAM, {SEND: -0.1})
        assert harm["net_value"] < 0


class TestPlan:
    def test_respects_the_hours_and_fills_what_is_left(self):
        lines = plan(
            [
                candidate("big.com", amount=900_000),
                candidate("second.com", amount=500_000),
                candidate("small.com", ActionType.RE_ENGAGE, amount=100_000),
            ],
            TEAM,
            0,
            {},
        )
        assert [(x["account_domain"], x["status"]) for x in lines] == [
            ("big.com", "THIS_WEEK"),
            ("second.com", "LATER"),  # 3 more hours do not fit in 4
            ("small.com", "THIS_WEEK"),
        ]
        used = sum(x["hours"] for x in lines if x["status"] == "THIS_WEEK")
        assert used <= TEAM.weekly_hours

    def test_hours_already_used(self):
        assert plan([candidate()], TEAM, 2, {})[0]["status"] == "LATER"

    @pytest.mark.parametrize(
        ("values", "status", "reason"),
        [
            ({"churn": 0.0}, "LEAVE", "NO_EFFECT"),
            ({"amount": 1000.0}, "LEAVE", "COST"),
            ({"action": SEND, "churn": 0.05, "fatigue": 90.0}, "LEAVE", "FATIGUE"),
            ({"action": ActionType.COOLDOWN}, "PAUSED", None),
            ({"amount": None}, "UNKNOWN", "NO_AMOUNT"),
            ({"churn": None}, "UNKNOWN", "NO_RISK"),
            ({"is_accepted": True}, "ACCEPTED", None),
        ],
    )
    def test_status(self, values, status, reason):
        line = plan([candidate(**values)], TEAM, 0, {})[0]
        assert (line["status"], line["reason"]) == (status, reason)


async def test_list_of_a_tenant(tenant_db):
    account, _ = await add_account(tenant_db, "acme.com")
    other, _ = await add_account(tenant_db, "no-deal.com")
    async with tenant_db.transaction() as conn:
        for key, domain in ((account, "acme.com"), (other, "no-deal.com")):
            await conn.execute(
                "INSERT INTO next_best_actions (account_id, account_domain, action_type, "
                "rationale, priority, created_at, expires_at) VALUES ($1, $2, 'DEAL_REVIEW', "
                "'x', 1, $3, $3::timestamptz + INTERVAL '1 day')",
                key,
                domain,
                NOW - timedelta(hours=1),
            )
            await conn.execute(
                "INSERT INTO account_scores (account_id, account_domain, score_type, score, "
                "risk_level, signal_breakdown, model_version, computed_at) VALUES ($1, $2, "
                "'CHURN', 0.8, 'CRITICAL', '{\"evidence\": {\"status\": \"weak\"}}', 'x', $3)",
                key,
                domain,
                NOW - timedelta(hours=1),
            )
        for number, amount in (("1", 60_000), ("2", 40_000)):
            await conn.execute(
                "INSERT INTO deals (event_id, crm_source, external_id, account_id, "
                "account_domain, stage, amount_usd, result, occurred_at) "
                "VALUES ($1, 'HUBSPOT', $1, $2, 'acme.com', 'demo', $3, 'OPEN', $4)",
                number,
                account,
                amount,
                NOW - timedelta(days=9),
            )
    found = await priority_list(tenant_db, NOW)
    first, second = found["items"]
    assert (first["account_domain"], first["status"]) == ("acme.com", "THIS_WEEK")
    assert (first["amount"], first["evidence"], first["gain"]) == (100_000, "weak", 16_000)
    assert (second["status"], second["reason"]) == ("UNKNOWN", "NO_AMOUNT")

    # Once accepted, its hours are used
    async with tenant_db.transaction() as conn:
        action = await conn.fetchval(
            "SELECT id::text FROM next_best_actions WHERE account_id = $1", account
        )
        await record_event(conn, action, "ACCEPTED", "Ana")
    found = await priority_list(tenant_db, NOW + timedelta(days=400))
    assert found["items"] == []
    async with tenant_db.acquire() as conn:
        at = await conn.fetchval("SELECT MAX(created_at) FROM nba_events")
        await conn.execute("UPDATE next_best_actions SET expires_at = NOW() + INTERVAL '9 day'")
    found = await priority_list(tenant_db, at)
    assert found["hours_used"] == 3.0


class TestEffects:
    async def test_published_or_with_a_reason(self, tenant_db):
        rows = [(SEND, o) for o in outcomes(100, 60)] + [(WAIT, o) for o in outcomes(100, 20)]
        await add_decisions(tenant_db, rows, SEND, "variation", (SEND, WAIT), 0.5)
        assert await run_effects(tenant_db, DECIDED + timedelta(days=40)) == 1
        async with tenant_db.acquire() as conn:
            found = {(e["action"], e["outcome"]): e for e in await latest_effects(conn)}
        reply = found["RE_ENGAGE", "responded"]
        assert reply["low"] < reply["estimate"] < reply["high"]
        assert reply["estimate"] == pytest.approx(0.4, abs=0.05)
        assert found["RE_ENGAGE", "opted_out"]["problem"] == "TOO_FEW_EVENTS"
        assert found["ACCELERATE", "lost"]["problem"] == "TOO_FEW_ACCOUNTS"


class TestVariationInTheJob:
    async def _accounts(self, db, share, n=30):
        for i in range(n):
            await add_account(db, f"c{i}.com", members=1)
        settings = DEFAULT_PLAYBOOK.model_copy(update={"variation_share": share})
        async with db.transaction() as conn:
            await save_playbook(conn, settings, 0, "Ana", None)
            await conn.execute(
                "INSERT INTO account_fatigue_scores (account_id, account_domain, score, "
                "severity, components, computed_at) "
                "SELECT id, domain, 5, 'LOW', '[]', $1 FROM accounts",
                NOW,
            )

    async def test_varies_and_stays(self, tenant_db):
        redis = fakeredis.FakeRedis(decode_responses=True)
        await self._accounts(tenant_db, 0.2, 60)
        assert len(await run_nba(tenant_db, redis, NOW, with_variation=True)) == 60
        async with tenant_db.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM nba_decisions")
        assert {r["policy"] for r in rows} == {"variation"}
        assert {tuple(r["eligible_actions"]) for r in rows} == {("NURTURE", "RE_ENGAGE")}
        for r in rows:
            expected = 0.8 if r["chosen_action"] == "NURTURE" else 0.2
            assert float(r["selection_probability"]) == expected
        assert {r["chosen_action"] for r in rows} == {"NURTURE", "RE_ENGAGE"}
        # Another draw each hour would make the logged probability wrong
        again = await run_nba(tenant_db, redis, NOW + timedelta(hours=1), with_variation=True)
        assert again == []

    async def test_off(self, tenant_db):
        redis = fakeredis.FakeRedis(decode_responses=True)
        await self._accounts(tenant_db, 0.2, 10)
        await run_nba(tenant_db, redis, NOW)
        row = await fetchrow(tenant_db, "SELECT DISTINCT policy FROM nba_decisions")
        assert row["policy"] == "rules"

    async def test_a_test_records_its_groups(self, tenant_db):
        redis = fakeredis.FakeRedis(decode_responses=True)
        await self._accounts(tenant_db, 0.0, 30)
        async with tenant_db.transaction() as conn:
            await trial.start(conn, "Write", WAIT, SEND, "RESPONDED", 0.2, "Ana")
        await run_nba(tenant_db, redis, NOW, with_variation=True)
        async with tenant_db.acquire() as conn:
            rows = await conn.fetch(
                "SELECT x.arm, d.chosen_action FROM experiment_assignments x "
                "JOIN nba_decisions d ON d.account_id = x.account_id"
            )
        assert len(rows) == 30
        assert {tuple(r) for r in rows} == {("TREATMENT", "RE_ENGAGE"), ("CONTROL", "NURTURE")}


def test_separate_jobs_are_not_part_of_all(monkeypatch):
    done = []
    monkeypatch.setattr(jobs, "list_tenants", lambda: ["a"])
    monkeypatch.setattr(jobs, "run_job", lambda name, *_: done.append(name) or {})
    monkeypatch.setattr("sys.argv", ["jobs", "all"])
    assert jobs.main() == 0
    assert not {"dbt", "learn", "analyze"} & set(done)
