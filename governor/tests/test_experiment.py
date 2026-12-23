"""The controlled comparison: random groups by account, fixed before enforcement."""

from __future__ import annotations

import uuid

import pytest

from governor import experiment
from governor.rules import Channel, Decision, Mode, Purpose
from governor.service import Caller, ContactRequest, Governor, GovernorError, set_mode
from pipelines.tests.test_transforms import add_account

ANA = Caller("Ana", user_id=str(uuid.uuid4()))


def test_groups_have_the_same_mix_of_sizes():
    accounts = [(str(uuid.uuid4()), size) for size in ("SMB", "ENTERPRISE") for _ in range(50)]
    arms = experiment.assign(accounts, 0.3, "seed")
    for size in ("SMB", "ENTERPRISE"):
        members = [a for a, s in accounts if s == size]
        assert sum(arms[a] == "CONTROL" for a in members) == 15
    assert arms == experiment.assign(accounts[::-1], 0.3, "seed")
    assert arms != experiment.assign(accounts, 0.3, "other")


def test_small_groups_still_get_controls():
    """Sizes with one account each must not all go to the same group."""
    accounts = [(str(uuid.uuid4()), f"size-{i}") for i in range(200)]
    arms = list(experiment.assign(accounts, 0.5, "seed").values())
    assert 70 < arms.count("CONTROL") < 130


async def test_only_treated_accounts_are_limited(tenant_db):
    for i in range(10):
        await add_account(tenant_db, f"c{i}.com", members=0)
    async with tenant_db.transaction() as conn:
        await experiment.start(conn, "Pilot", 0.5, "Ana")
        with pytest.raises(GovernorError, match="already running"):
            await experiment.start(conn, "Again", 0.5, "Ana")
        await set_mode(conn, Mode.ENFORCE, "Ana")
        arms = {
            r["domain"]: r["arm"]
            for r in await conn.fetch(
                "SELECT domain, arm FROM experiment_assignments x "
                "JOIN accounts a ON a.id = x.account_id"
            )
        }
    assert sorted(arms.values()) == ["CONTROL"] * 5 + ["TREATMENT"] * 5
    governor = Governor(tenant_db)
    for domain, arm in arms.items():
        request = ContactRequest(domain, Channel.EMAIL, Purpose.DEAL)
        answers = [await governor.reserve(ANA, request, f"{domain}{i}") for i in range(6)]
        expected = Decision.ALLOW if arm == "CONTROL" else Decision.DELAY
        state = await governor.account_state(domain)
        assert state["available"] is (arm == "CONTROL")
        assert (state["next_available_at"] is None) is (arm == "CONTROL")
        assert answers[-1]["decision"] == expected
        # The rules' own answer is recorded for both groups
        assert answers[-1]["evaluated"] == Decision.DELAY

    async with tenant_db.transaction() as conn:
        assert await experiment.end(conn)
        assert not await experiment.end(conn)
    domain = next(d for d, arm in arms.items() if arm == "CONTROL")
    answer = await governor.check(ANA, ContactRequest(domain, Channel.EMAIL, Purpose.DEAL))
    assert answer["decision"] == Decision.DELAY


async def test_not_after_enforcement(tenant_db):
    async with tenant_db.transaction() as conn:
        await set_mode(conn, Mode.ENFORCE, "Ana")
        with pytest.raises(GovernorError, match="before enforcing"):
            await experiment.start(conn, "Pilot", 0.5, "Ana")


async def test_new_accounts_join_and_nobody_changes_group(tenant_db):
    await add_account(tenant_db, "first.com", members=0)
    async with tenant_db.transaction() as conn:
        assert await experiment.assign_new_accounts(conn) == 0
        await experiment.start(conn, "Pilot", 0.5, "Ana")
    await add_account(tenant_db, "later.com", members=0)
    async with tenant_db.transaction() as conn:
        assert await experiment.assign_new_accounts(conn) == 1
        assert await experiment.assign_new_accounts(conn) == 0
        current = await experiment.running(conn)
    assert current is not None
    assert current["treatment"] + current["control"] == 2
    with pytest.raises(Exception, match="permission denied"):
        async with tenant_db.transaction() as conn:
            await conn.execute("UPDATE experiment_assignments SET arm = 'CONTROL'")
