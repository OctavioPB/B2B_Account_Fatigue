"""The Playbook Analyst proposes one change, and a person decides."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from agents.records import load_settings
from orchestrator import approvals
from orchestrator.approvals import ApprovalError, Person
from pipelines.transforms.analyst import best_change, candidates, run_analyst
from scoring.playbook import BUILT_IN, load_playbook, save_playbook, with_setting

NOW = datetime.now(UTC)
ANA = Person(str(uuid.uuid4()), "Ana")


def inputs(churn: float) -> dict:
    return {
        "fatigue": {"score": 10.0, "severity": "LOW"},
        "intent": None,
        "churn": {"probability": churn, "risk": "HIGH"},
        "pause": None,
    }


def row(churn: float, response: str | None) -> dict:
    return {
        "account_id": "a",
        "account_domain": "a.com",
        "decided_at": NOW,
        "rule_id": "churn_high",
        "inputs": inputs(churn),
        "response": response,
    }


# People reject escalations just above the limit of 50% and accept the clear ones
ROWS = [row(0.52, "rejected")] * 6 + [row(0.65, "accepted")] * 10


class TestBestChange:
    def test_smallest_change_that_avoids_the_rejections(self):
        found = best_change(ROWS, BUILT_IN, set())
        assert (found.path, found.before, found.after) == ("churn_thresholds.high", 0.5, 0.55)
        assert (found.rejected_avoided, found.accepted_lost, found.decisions) == (6, 0, 16)

    def test_not_what_a_person_refused(self):
        found = best_change(ROWS, BUILT_IN, {("churn_thresholds.high", 0.55)})
        assert found.after == 0.6

    def test_too_few_rejections(self):
        assert best_change(ROWS[2:], BUILT_IN, set()) is None

    def test_accepted_ones_would_be_lost_too(self):
        rows = ROWS + [row(0.53, "accepted")] * 3
        assert best_change(rows, BUILT_IN, set()) is None

    def test_every_candidate_is_allowed(self):
        found = candidates(BUILT_IN)
        assert len(found) >= 10
        assert all(p != BUILT_IN.playbook for _, _, p in found)


async def add_history(db, level=1, enabled=True):
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO agent_settings (is_enabled, monthly_budget_usd, updated_by, levels) "
            "VALUES ($1, 0, 'x', $2::jsonb)",
            enabled,
            json.dumps({"PLAYBOOK_CHANGE": level}),
        )
        for i, r in enumerate(ROWS):
            domain = f"d{i}.com"
            account = await conn.fetchval(
                "INSERT INTO accounts (domain) VALUES ($1) RETURNING id", domain
            )
            at = NOW - timedelta(days=5)
            action = await conn.fetchval(
                "INSERT INTO next_best_actions (account_id, account_domain, action_type, "
                "rationale, priority, created_at, expires_at) "
                "VALUES ($1, $2, 'EXEC_ESCALATION', 'x', 1, $3, $3) RETURNING id",
                account,
                domain,
                at,
            )
            await conn.execute(
                "INSERT INTO nba_decisions (action_id, account_id, account_domain, decided_at, "
                "rule_id, playbook_version, inputs, eligible_actions, chosen_action, "
                "selection_probability) VALUES ($1, $2, $3, $4, 'churn_high', 0, $5::jsonb, "
                "'{EXEC_ESCALATION}', 'EXEC_ESCALATION', 1)",
                action,
                account,
                domain,
                at,
                json.dumps(r["inputs"]),
            )
            is_rejected = r["response"] == "rejected"
            await conn.execute(
                "INSERT INTO nba_events (action_id, event_type, reason, actor, created_at) "
                "VALUES ($1, $2, $3, 'Ben', $4)",
                action,
                "REJECTED" if is_rejected else "ACCEPTED",
                "WRONG_TIMING" if is_rejected else None,
                at,
            )


async def proposal(db):
    async with db.acquire() as conn:
        found = await conn.fetchrow("SELECT *, id::text AS key FROM agent_proposals")
    return found


class TestRun:
    async def test_proposal_and_approval(self, tenant_db):
        await add_history(tenant_db)
        assert await run_analyst(tenant_db, NOW) == {"studied": 16, "proposed": 1}
        found = await proposal(tenant_db)
        assert (found["kind"], found["state"], found["account_id"]) == (
            "PLAYBOOK_CHANGE",
            "waiting_approval",
            None,
        )
        async with tenant_db.acquire() as conn:
            assert (await load_playbook(conn)).version == 0  # nothing changed yet
            step = await conn.fetchval("SELECT output::text FROM agent_steps")
        texts = [i["text"] for i in json.loads(step)["items"]]
        assert "6 times exec escalation was rejected: wrong timing" in texts

        result = await approvals.approve(tenant_db, found["key"], found["content_hash"], ANA)
        assert result["state"] == "done"
        async with tenant_db.acquire() as conn:
            saved = await load_playbook(conn)
        assert (saved.version, saved.created_by) == (1, "Ana")
        assert saved.playbook.churn_thresholds.high == 0.55

        # Once a month
        later = NOW + timedelta(days=10)
        assert await run_analyst(tenant_db, later) == {"studied": 0, "proposed": 0}

    async def test_a_newer_playbook_wins(self, tenant_db):
        await add_history(tenant_db)
        await run_analyst(tenant_db, NOW)
        async with tenant_db.transaction() as conn:
            other = with_setting(BUILT_IN.playbook, "high_intent_score", 75)
            await save_playbook(conn, other, 0, "Ben", None)
        found = await proposal(tenant_db)
        with pytest.raises(ApprovalError, match="playbook changed"):
            await approvals.approve(tenant_db, found["key"], found["content_hash"], ANA)
        assert (await proposal(tenant_db))["state"] == "waiting_approval"

    async def test_a_refused_change_does_not_come_back(self, tenant_db):
        await add_history(tenant_db)
        await run_analyst(tenant_db, NOW)
        found = await proposal(tenant_db)
        async with tenant_db.transaction() as conn:
            await approvals.reject(conn, found["key"], found["content_hash"], "DISAGREE", ANA)
        await run_analyst(tenant_db, NOW + timedelta(days=30))
        async with tenant_db.acquire() as conn:
            values = await conn.fetch(
                "SELECT content ->> 'after' AS after FROM agent_proposals ORDER BY created_at"
            )
        assert [v["after"] for v in values] == ["0.55", "0.6"]

    @pytest.mark.parametrize(("level", "enabled"), [(0, True), (1, False)])
    async def test_off(self, tenant_db, level, enabled):
        await add_history(tenant_db, level, enabled)
        assert await run_analyst(tenant_db, NOW) == {"studied": 0, "proposed": 0}

    async def test_never_automatic(self, tenant_db):
        async with tenant_db.acquire() as conn:
            assert (await load_settings(conn))["levels"]["PLAYBOOK_CHANGE"] == 0


@pytest.mark.parametrize("path", ["nothing", "churn_thresholds", "churn_thresholds.x", "a.b"])
def test_unknown_setting(path):
    with pytest.raises(ValueError, match="Unknown setting"):
        with_setting(BUILT_IN.playbook, path, 1)
