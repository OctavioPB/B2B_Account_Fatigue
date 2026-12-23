"""From a decision to its response, outcome and replay."""

from __future__ import annotations

import copy
import json
from datetime import timedelta

import asyncpg
import fakeredis
import pytest

from orchestrator.decision_log import record_event, record_outcomes
from pipelines.replay import replay
from pipelines.tests.test_transforms import NOW, add_account, add_touch, fetchrow, ignored_account
from pipelines.transforms.fatigue import run_fatigue
from pipelines.transforms.nba import run_nba
from scoring.playbook import BUILT_IN, DEFAULT_PLAYBOOK, Playbook, PlaybookVersion


@pytest.fixture
def redis():
    return fakeredis.FakeRedis(decode_responses=True)


async def _decide(db, redis, when=NOW):
    await run_fatigue(db, redis, when)
    return await run_nba(db, redis, when)


async def test_action_stays_until_it_expires(tenant_db, redis):
    await add_account(tenant_db)
    assert len(await _decide(tenant_db, redis)) == 1
    assert await _decide(tenant_db, redis, NOW + timedelta(hours=1)) == []
    assert len(await _decide(tenant_db, redis, NOW + timedelta(hours=25))) == 1
    row = await fetchrow(tenant_db, "SELECT COUNT(*) AS n FROM nba_decisions")
    assert row["n"] == 2


async def test_decision_keeps_its_inputs(tenant_db, redis):
    await ignored_account(tenant_db)
    await _decide(tenant_db, redis)
    row = await fetchrow(tenant_db, "SELECT * FROM nba_decisions")
    assert (row["chosen_action"], row["rule_id"]) == ("COOLDOWN", "fatigue_limit")
    assert row["eligible_actions"] == ["COOLDOWN"]
    assert row["selection_probability"] == 1
    inputs = json.loads(row["inputs"])
    assert inputs["intent"] is None
    assert len(inputs["fatigue"]["components"]) == 5


async def test_log_cannot_be_changed(tenant_db, redis):
    await add_account(tenant_db)
    await _decide(tenant_db, redis)
    for statement in ("UPDATE nba_decisions SET policy = 'x'", "DELETE FROM nba_events"):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with tenant_db.acquire() as conn:
                await conn.execute(statement)


async def test_only_unanswered_actions_expire(tenant_db, redis):
    await add_account(tenant_db, "a.com")
    await add_account(tenant_db, "b.com")
    await _decide(tenant_db, redis)
    async with tenant_db.acquire() as conn:
        answered = await conn.fetchval(
            "SELECT id::text FROM next_best_actions WHERE account_domain = 'a.com'"
        )
        await record_event(conn, answered, "ACCEPTED", "Ana")
        await conn.execute("UPDATE accounts SET is_active = FALSE")
    await run_nba(tenant_db, redis, NOW + timedelta(hours=30))
    async with tenant_db.acquire() as conn:
        rows = await conn.fetch(
            "SELECT n.account_domain, e.event_type FROM nba_events e "
            "JOIN next_best_actions n ON n.id = e.action_id ORDER BY 1"
        )
    assert [tuple(r) for r in rows] == [("a.com", "ACCEPTED"), ("b.com", "EXPIRED")]


async def test_outcomes(tenant_db, redis):
    account, people = await add_account(tenant_db)
    async with tenant_db.acquire() as conn:
        for days, stage, result in (
            (-5, "demo", "OPEN"),
            (3, "contract", "OPEN"),
            (20, "x", "WON"),
        ):
            await conn.execute(
                """
                INSERT INTO deals (event_id, crm_source, external_id, account_id, account_domain,
                                   stage, result, occurred_at)
                VALUES ($1, 'HUBSPOT', '1', $2, 'acme.com', $3, $4, $5)
                """,
                f"d{days}",
                account,
                stage,
                result,
                NOW + timedelta(days=days),
            )
    await add_touch(tenant_db, account, people[0], "EMAIL_REPLIED", NOW - timedelta(days=1))
    await add_touch(tenant_db, account, people[0], "UNSUBSCRIBED", NOW + timedelta(days=2))
    await _decide(tenant_db, redis)

    async def _outcomes(after):
        async with tenant_db.acquire() as conn:
            return await record_outcomes(conn, NOW + timedelta(days=after))

    assert await _outcomes(8) == 0  # late updates can still arrive
    assert await _outcomes(9) == 1
    assert await _outcomes(33) == 1
    assert await _outcomes(33) == 0
    week = await fetchrow(tenant_db, "SELECT * FROM account_outcomes WHERE horizon_days = 7")
    month = await fetchrow(tenant_db, "SELECT * FROM account_outcomes WHERE horizon_days = 30")
    # The reply came before the decision
    assert (week["replied"], week["opted_out"], week["stage_changed"], week["won"]) == (
        False,
        True,
        True,
        False,
    )
    assert month["won"]


async def test_replay(tenant_db, redis):
    await ignored_account(tenant_db)
    await _decide(tenant_db, redis)
    since = NOW - timedelta(days=1)
    same = await replay(tenant_db, BUILT_IN, since)
    assert (same["decisions"], same["changed"]) == (1, 0)

    # Little weight on what this account suffers from
    settings = copy.deepcopy(DEFAULT_PLAYBOOK.model_dump())
    settings["fatigue_weights"]["DEFAULT"] = {
        "outreach_frequency": 0.0,
        "negative_signal": 0.15,
        "engagement_decay": 0.0,
        "contact_concentration": 0.85,
        "recency": 0.0,
    }
    other = PlaybookVersion(1, Playbook.model_validate(settings))
    assert (await replay(tenant_db, other, since))["changes"] == {"COOLDOWN → NURTURE": 1}
