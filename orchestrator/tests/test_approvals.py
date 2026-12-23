"""Nothing happens without an approval of exactly the content that is carried out."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from agents.proposals import CONTENT, Kind, content_hash
from governor.rules import Mode
from governor.service import set_mode
from orchestrator import approvals
from orchestrator.approvals import ApprovalError, BlockedByGovernorError, Person
from pipelines.tests.test_transforms import add_account, add_touch
from storage.tenancy import TenantDatabase

ANA = Person(str(uuid.uuid4()), "Ana")
BEN = Person(str(uuid.uuid4()), "Ben")


async def propose(db, kind, content, account=None, action=None, workflow="DEAL_REVIEW"):
    """Store a proposal as a run would. Returns its id and fingerprint."""
    data = CONTENT[kind].model_validate(content).model_dump(mode="json")
    key = str(uuid.uuid4())
    async with db.transaction() as conn:
        run = await conn.fetchval(
            "INSERT INTO agent_runs (workflow, account_id, version, state, requested_by, "
            "expires_at, action_id) VALUES ($1, $2, 'x', 'completed', 'x', NOW(), $3::uuid) "
            "RETURNING id",
            workflow,
            account,
            action,
        )
        await conn.execute(
            "INSERT INTO agent_proposals (id, run_id, account_id, kind, content, content_hash, "
            "expires_at) VALUES ($1::uuid, $2, $3, $4, $5::jsonb, $6, NOW() + INTERVAL '1 day')",
            key,
            run,
            account,
            kind.value,
            json.dumps(data),
            content_hash(key, kind.value, data),
        )
    return key, content_hash(key, kind.value, data)


async def value(db, query, *args):
    async with db.acquire() as conn:
        return await conn.fetchval(query, *args)


async def state(db, key):
    return await value(db, "SELECT state FROM agent_proposals WHERE id = $1::uuid", key)


TASK = {"title": "Deal review", "items": ["Who decides?"]}


@pytest.fixture
async def acme(tenant_db):
    return await add_account(tenant_db, members=2)


class TestExactContent:
    async def test_an_edit_needs_a_new_approval(self, tenant_db, acme):
        key, digest = await propose(tenant_db, Kind.CRM_TASK, TASK, acme[0])
        async with tenant_db.transaction() as conn:
            changed = await approvals.edit(conn, key, digest, {"items": ["Who pays?"]}, BEN)
        with pytest.raises(ApprovalError, match="Someone changed"):
            await approvals.approve(tenant_db, key, digest, ANA)
        assert (await approvals.approve(tenant_db, key, changed, ANA))["state"] == "approved"
        async with tenant_db.transaction() as conn:
            with pytest.raises(ApprovalError, match="already approved"):
                await approvals.edit(conn, key, changed, {"items": ["Later"]}, BEN)
            row = await conn.fetchrow("SELECT * FROM agent_approvals")
        assert (row["version"], row["content_hash"], row["actor"]) == (2, changed, "Ana")
        assert json.loads(row["content"])["items"] == ["Who pays?"]

    async def test_a_change_in_the_database_is_not_carried_out(self, tenant_db, acme):
        key, digest = await propose(tenant_db, Kind.CRM_TASK, TASK, acme[0])
        await approvals.approve(tenant_db, key, digest, ANA)
        tampered = {"title": "Deal review", "items": ["Give a discount"]}
        async with tenant_db.transaction() as conn:
            await conn.execute("UPDATE agent_proposals SET content = $1", json.dumps(tampered))
            with pytest.raises(ApprovalError, match="fingerprint"):
                await approvals.approved_task(conn, key)
            # Even with a matching fingerprint, this content was never approved
            await conn.execute(
                "UPDATE agent_proposals SET content_hash = $1",
                content_hash(key, "CRM_TASK", tampered),
            )
            with pytest.raises(ApprovalError, match="not approved"):
                await approvals.approved_task(conn, key)

    async def test_only_text_can_be_edited(self, tenant_db, acme):
        content = {"member_id": str(acme[1][0]), "role": "x", "subject": "a", "body": "b"}
        key, digest = await propose(tenant_db, Kind.MESSAGE_DRAFT, content, acme[0])
        async with tenant_db.transaction() as conn:
            with pytest.raises(ApprovalError, match="cannot be changed: member_id"):
                await approvals.edit(conn, key, digest, {"member_id": str(acme[1][1])}, ANA)
            with pytest.raises(ApprovalError, match="subject"):
                await approvals.edit(conn, key, digest, {"subject": ""}, ANA)

    async def test_two_approvals_at_once_act_once(self, tenant_db, acme):
        content = {"member_id": str(acme[1][0]), "role": "x", "subject": "a", "body": "b"}
        key, digest = await propose(tenant_db, Kind.MESSAGE_DRAFT, content, acme[0])
        results = await asyncio.gather(
            *(approvals.approve(tenant_db, key, digest, p) for p in (ANA, BEN)),
            return_exceptions=True,
        )
        assert sum(isinstance(r, dict) for r in results) == 1
        assert await value(tenant_db, "SELECT COUNT(*) FROM agent_approvals") == 1
        query = "SELECT COUNT(*) FROM governor_reservations WHERE state = 'RESERVED'"
        assert await value(tenant_db, query) == 1

    async def test_expired(self, tenant_db, acme):
        key, digest = await propose(tenant_db, Kind.CRM_TASK, TASK, acme[0])
        async with tenant_db.transaction() as conn:
            await conn.execute("UPDATE agent_proposals SET expires_at = NOW()")
            assert await approvals.inbox(conn) == []
        with pytest.raises(ApprovalError, match="already expired"):
            await approvals.approve(tenant_db, key, digest, ANA)

    async def test_other_tenant(self, tenant_db, acme, pg_pool, make_tenant):
        key, digest = await propose(tenant_db, Kind.CRM_TASK, TASK, acme[0])
        other = TenantDatabase(pg_pool, make_tenant())
        with pytest.raises(approvals.UnknownProposalError):
            await approvals.approve(other, key, digest, ANA)


class TestRejection:
    async def test_reason_is_recorded(self, tenant_db, acme):
        key, digest = await propose(tenant_db, Kind.CRM_TASK, TASK, acme[0])
        async with tenant_db.transaction() as conn:
            with pytest.raises(ApprovalError, match="Unknown reason"):
                await approvals.reject(conn, key, digest, "BECAUSE", ANA)
            await approvals.reject(conn, key, digest, "WRONG_DATA", ANA)
            (shown,) = await approvals.inbox(conn, only_waiting=False)
        assert (shown["state"], shown["decision"], shown["reason"], shown["decided_by"]) == (
            "rejected",
            "REJECTED",
            "WRONG_DATA",
            "Ana",
        )
        with pytest.raises(ApprovalError, match="already rejected"):
            await approvals.approve(tenant_db, key, digest, ANA)


class TestMessage:
    async def _draft(self, db, acme):
        content = {
            "member_id": str(acme[1][0]),
            "role": "finance executive",
            "subject": "Our meeting",
            "body": "Hello {first_name}, shall we talk?",
        }
        return await propose(db, Kind.MESSAGE_DRAFT, content, acme[0], workflow="RE_ENGAGEMENT")

    async def test_sent_message_counts_as_a_contact(self, tenant_db, acme):
        key, digest = await self._draft(tenant_db, acme)
        result = await approvals.approve(tenant_db, key, digest, ANA)
        assert result["state"] == "approved"
        with pytest.raises(ApprovalError, match="Only the person who approved"):
            await approvals.close_message(tenant_db, key, True, BEN)
        await approvals.close_message(tenant_db, key, True, ANA)
        assert await state(tenant_db, key) == "done"
        reservation = await value(tenant_db, "SELECT state FROM governor_reservations")
        assert reservation == "CONFIRMED"

    async def test_unsent_message_needs_a_new_approval(self, tenant_db, acme):
        key, digest = await self._draft(tenant_db, acme)
        await approvals.approve(tenant_db, key, digest, ANA)
        await approvals.close_message(tenant_db, key, False, ANA)
        assert await state(tenant_db, key) == "waiting_approval"
        await approvals.approve(tenant_db, key, digest, BEN)
        async with tenant_db.acquire() as conn:
            rows = await conn.fetch(
                "SELECT decision, actor FROM agent_approvals ORDER BY created_at"
            )
        assert [tuple(r) for r in rows] == [
            ("APPROVED", "Ana"),
            ("WITHDRAWN", "Ana"),
            ("APPROVED", "Ben"),
        ]

    async def test_a_pause_blocks_the_approval(self, tenant_db, acme):
        key, digest = await self._draft(tenant_db, acme)
        async with tenant_db.transaction() as conn:
            await set_mode(conn, Mode.ENFORCE, "Ana")
            await conn.execute(
                "INSERT INTO account_cooldowns (entity_type, entity_id, account_domain, severity, "
                "expires_at) VALUES ('account', $1, 'acme.com', 'HIGH', $2)",
                acme[0],
                datetime.now(UTC) + timedelta(days=3),
            )
        with pytest.raises(BlockedByGovernorError) as error:
            await approvals.approve(tenant_db, key, digest, ANA)
        assert error.value.retry_at is not None
        assert await state(tenant_db, key) == "waiting_approval"
        assert await value(tenant_db, "SELECT COUNT(*) FROM agent_approvals") == 0

    async def test_an_opt_out_blocks_in_every_mode(self, tenant_db, acme):
        key, digest = await self._draft(tenant_db, acme)
        await add_touch(tenant_db, acme[0], acme[1][0], "UNSUBSCRIBED", datetime.now(UTC))
        with pytest.raises(BlockedByGovernorError):  # the mode is "observe"
            await approvals.approve(tenant_db, key, digest, ANA)
        query = "SELECT COUNT(*) FROM governor_reservations WHERE state = 'RESERVED'"
        assert await value(tenant_db, query) == 0


class TestInternalChanges:
    async def test_committee_update(self, tenant_db, acme):
        content = {
            "member_id": str(acme[1][0]),
            "role": "manager",
            "change": "DEACTIVATE",
            "reason": "BOUNCED",
            "evidence": ["E1"],
        }
        key, digest = await propose(tenant_db, Kind.COMMITTEE_UPDATE, content, acme[0])
        query = "SELECT is_active FROM committee_members WHERE id = $1"
        assert await value(tenant_db, query, acme[1][0]) is True
        assert (await approvals.approve(tenant_db, key, digest, ANA))["state"] == "done"
        assert await value(tenant_db, query, acme[1][0]) is False
        assert await value(tenant_db, query, acme[1][1]) is True

    async def test_import_again(self, tenant_db):
        async with tenant_db.transaction() as conn:
            for name in ("calls", "deals"):
                await conn.execute(
                    "INSERT INTO import_progress (source, object_type, window_start, window_end, "
                    "status) VALUES ('HUBSPOT', $1, NOW(), NOW(), 'FAILED')",
                    name,
                )
        content = {"fix": "IMPORT_AGAIN", "object_types": ["calls"]}
        key, digest = await propose(tenant_db, Kind.DATA_FIX, content)
        await approvals.approve(tenant_db, key, digest, ANA)
        assert await value(tenant_db, "SELECT object_type FROM import_progress") == "deals"

    async def test_level_two_is_only_for_tasks(self, tenant_db, acme):
        task, _ = await propose(tenant_db, Kind.CRM_TASK, TASK, acme[0])
        content = {"member_id": str(acme[1][0]), "role": "x", "subject": "a", "body": "b"}
        draft, _ = await propose(tenant_db, Kind.MESSAGE_DRAFT, content, acme[0])
        async with tenant_db.transaction() as conn:
            assert await approvals.approve_automatic(conn, {"CRM_TASK": 1}) == 0
            every = {k.value: 2 for k in Kind}  # as if someone changed the settings by hand
            assert await approvals.approve_automatic(conn, every) == 1
            row = await conn.fetchrow("SELECT actor, user_id FROM agent_approvals")
        assert tuple(row) == ("harmoni (level 2)", None)
        assert await state(tenant_db, task) == "approved"
        assert await state(tenant_db, draft) == "waiting_approval"


class TestConclusion:
    async def test_conclusion_closes_the_recommendation(self, tenant_db, acme):
        async with tenant_db.transaction() as conn:
            action = await conn.fetchval(
                "INSERT INTO next_best_actions (account_id, account_domain, action_type, priority,"
                " rationale, expires_at) VALUES ($1, 'acme.com', 'DEAL_REVIEW', 2, 'x', "
                "NOW() + INTERVAL '1 day') RETURNING id",
                acme[0],
            )
        await propose(tenant_db, Kind.CRM_TASK, TASK, acme[0], action)
        run = str(await value(tenant_db, "SELECT id FROM agent_runs"))
        async with tenant_db.transaction() as conn:
            for _ in range(2):
                await approvals.conclude(
                    conn, run, "CLOSE_LOST", "SPONSOR_SILENT", "NO_BUDGET", ANA
                )
            events = await conn.fetch("SELECT event_type, actor FROM nba_events")
            with pytest.raises(approvals.UnknownProposalError):
                await approvals.conclude(conn, str(uuid.uuid4()), "PAUSE", "OTHER", None, ANA)
        assert [tuple(e) for e in events] == [("EXECUTED", "Ana")]
