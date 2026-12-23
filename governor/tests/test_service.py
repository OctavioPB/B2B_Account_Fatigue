"""The Governor on a real database, with many callers at the same time."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from governor.overview import overview
from governor.reconcile import bypasses, match_contacts
from governor.rules import Channel, Decision, Mode, Purpose
from governor.senders import list_senders, register_sender, renew_credential, set_active
from governor.service import (
    Caller,
    ContactRequest,
    Governor,
    GovernorError,
    NotFoundError,
    UnknownSenderError,
    set_mode,
)
from pipelines.tests.test_transforms import add_account, add_touch

NOW = datetime.now(UTC)
ANA = Caller("Ana", user_id="11111111-1111-1111-1111-111111111111")
EMAIL = ContactRequest("acme.com", Channel.EMAIL, Purpose.DEAL)


@pytest.fixture
async def account(tenant_db):
    """An account with little fatigue and five people, in a tenant that enforces."""
    account_id, people = await add_account(tenant_db)
    async with tenant_db.transaction() as conn:
        await set_mode(conn, Mode.ENFORCE, "test")
        await conn.execute(
            "INSERT INTO account_fatigue_scores (account_id, account_domain, score, severity, "
            "components, computed_at) VALUES ($1, 'acme.com', 5, 'LOW', '[]', $2)",
            account_id,
            NOW,
        )
    return account_id, people


async def _sender(db, name="agent", daily_limit=None) -> Caller:
    async with db.transaction() as conn:
        row = await register_sender(
            conn, name, "AGENT", list(Channel), list(Purpose), daily_limit, 600, "test"
        )
    assert row is not None
    return Caller(name, row["id"], row["credential_version"])


async def _pause(db, account_id, days=5):
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO account_cooldowns (entity_type, entity_id, account_domain, severity, "
            "expires_at, created_at) VALUES ('account', $1, 'acme.com', 'HIGH', $2, $3)",
            account_id,
            NOW + timedelta(days=days),
            NOW,
        )


class TestSimultaneous:
    async def test_one_approval_for_the_last_unit(self, tenant_db, account):
        """100 requests at once for the last available contact."""
        for i in range(9):
            await add_touch(tenant_db, account[0], account[1][i % 5], "EMAIL_SENT", NOW)
        caller = await _sender(tenant_db)
        answers = await asyncio.gather(
            *(Governor(tenant_db).reserve(caller, EMAIL, f"k{i}") for i in range(100))
        )
        assert sum(a["decision"] == Decision.ALLOW for a in answers) == 1

    async def test_unknown_account_from_many_senders(self, tenant_db, account):
        """The account is created once, and its limit for unknown fatigue holds."""
        callers = [await _sender(tenant_db, f"s{i}") for i in range(4)]
        request = ContactRequest("new-company.com", Channel.EMAIL, Purpose.PROSPECTING)
        answers = await asyncio.gather(
            *(Governor(tenant_db).reserve(callers[i % 4], request, f"k{i}") for i in range(40))
        )
        assert sum(a["decision"] == Decision.ALLOW for a in answers) == 5

    async def test_same_key_at_the_same_time_reserves_once(self, tenant_db, account):
        caller = await _sender(tenant_db)
        answers = await asyncio.gather(
            *(Governor(tenant_db).reserve(caller, EMAIL, "same") for _ in range(20))
        )
        assert len({a["id"] for a in answers}) == 1

    async def test_sender_limit_across_accounts(self, tenant_db, account):
        caller = await _sender(tenant_db, daily_limit=3)
        answers = await asyncio.gather(
            *(
                Governor(tenant_db).reserve(
                    caller, ContactRequest(f"c{i}.com", Channel.EMAIL, Purpose.DEAL), f"k{i}"
                )
                for i in range(20)
            )
        )
        assert sum(a["decision"] == Decision.ALLOW for a in answers) == 3


class TestReservation:
    async def test_release_and_expiry_return_the_budget(self, tenant_db, account):
        governor, caller = Governor(tenant_db), await _sender(tenant_db)
        call = ContactRequest("acme.com", Channel.PHONE, Purpose.DEAL)
        first = [await governor.reserve(caller, call, f"k{i}", now=NOW) for i in range(5)]
        assert all(a["decision"] == Decision.ALLOW for a in first)
        blocked = await governor.reserve(caller, EMAIL, "k5", now=NOW)
        assert (blocked["rule_id"], blocked["retry_at"]) == (
            "account_limit",
            first[0]["expires_at"],
        )
        await governor.release(caller, first[0]["id"])
        await governor.release(caller, first[0]["id"])  # repeating it changes nothing
        assert (await governor.check(caller, call, now=NOW))["decision"] == Decision.ALLOW
        later = NOW + timedelta(minutes=16)
        state = await governor.account_state("acme.com", now=later)
        assert state["units_used"] == 0

    async def test_confirmed_contact_uses_the_budget_for_a_week(self, tenant_db, account):
        governor, caller = Governor(tenant_db), await _sender(tenant_db)
        answer = await governor.reserve(caller, EMAIL, "k", now=NOW)
        # Late, because the contact is a fact
        await governor.confirm(caller, answer["id"], now=NOW + timedelta(hours=1))
        with pytest.raises(GovernorError, match="already confirmed"):
            await governor.release(caller, answer["id"])
        for days, used in ((6, 1), (8, 0)):
            state = await governor.account_state("acme.com", now=NOW + timedelta(days=days))
            assert state["units_used"] == used

    async def test_key_cannot_be_reused_for_another_contact(self, tenant_db, account):
        governor, caller = Governor(tenant_db), await _sender(tenant_db)
        await governor.reserve(caller, EMAIL, "k")
        with pytest.raises(GovernorError, match="different contact"):
            await governor.reserve(
                caller, ContactRequest("other.com", Channel.EMAIL, Purpose.DEAL), "k"
            )

    async def test_reservation_of_another_sender_is_unknown(self, tenant_db, account):
        governor = Governor(tenant_db)
        answer = await governor.reserve(await _sender(tenant_db, "one"), EMAIL, "k")
        with pytest.raises(NotFoundError):
            await governor.release(await _sender(tenant_db, "two"), answer["id"])


class TestAccountState:
    async def test_opt_out_is_never_allowed(self, tenant_db, account):
        account_id, people = account
        await add_touch(tenant_db, account_id, people[0], "UNSUBSCRIBED", NOW - timedelta(days=90))
        async with tenant_db.transaction() as conn:
            email = await conn.fetchval(
                "SELECT email FROM committee_members WHERE id = $1", people[0]
            )
            await set_mode(conn, Mode.OBSERVE, "test")
        governor = Governor(tenant_db)
        request = ContactRequest("acme.com", Channel.EMAIL, Purpose.DEAL, recipient=email.upper())
        answer = await governor.reserve(await _sender(tenant_db), request, "k")
        assert (answer["decision"], answer["recipient_known"]) == (Decision.DENY, True)
        with pytest.raises(GovernorError, match="cannot be overridden"):
            await governor.override(ANA, request, "DEAL_DEADLINE")

    async def test_pause(self, tenant_db, account):
        await _pause(tenant_db, account[0])
        governor, caller = Governor(tenant_db), await _sender(tenant_db)
        answer = await governor.reserve(caller, EMAIL, "k")
        assert (answer["decision"], answer["rule_id"]) == (Decision.DELAY, "account_paused")
        state = await governor.account_state("acme.com")
        assert not state["available"]
        assert state["next_available_at"] == answer["retry_at"]
        essential = ContactRequest("acme.com", Channel.EMAIL, Purpose.SECURITY)
        assert (await governor.reserve(caller, essential, "e"))["decision"] == Decision.ALLOW

    async def test_observe_allows_and_records_the_result(self, tenant_db, account):
        await _pause(tenant_db, account[0])
        async with tenant_db.transaction() as conn:
            await set_mode(conn, Mode.OBSERVE, "test")
        answer = await Governor(tenant_db).reserve(await _sender(tenant_db), EMAIL, "k")
        assert (answer["decision"], answer["evaluated"]) == (Decision.ALLOW, Decision.DELAY)
        assert answer["expires_at"] is not None

    async def test_unknown_person_is_not_stored_as_an_email(self, tenant_db, account):
        request = ContactRequest(
            "acme.com", Channel.EMAIL, Purpose.DEAL, recipient="new.person@acme.com"
        )
        answer = await Governor(tenant_db).reserve(await _sender(tenant_db), request, "k")
        assert not answer["recipient_known"]
        async with tenant_db.acquire() as conn:
            stored = await conn.fetchval("SELECT row_to_json(d)::text FROM governor_decisions d")
        assert "new.person" not in stored


class TestOverride:
    async def test_person_can_continue_with_a_reason(self, tenant_db, account):
        await _pause(tenant_db, account[0])
        governor = Governor(tenant_db)
        answer = await governor.override(ANA, EMAIL, "CUSTOMER_ASKED")
        assert (answer["decision"], answer["evaluated"]) == (Decision.ALLOW, Decision.DELAY)
        with pytest.raises(GovernorError, match="Only a person"):
            await governor.override(await _sender(tenant_db), EMAIL, "CUSTOMER_ASKED")

    async def test_contact_during_an_outage_is_recorded_once(self, tenant_db, account):
        governor, when = Governor(tenant_db), datetime.now(UTC) - timedelta(hours=2)
        for _ in range(2):
            await governor.override(ANA, EMAIL, "SERVICE_UNAVAILABLE", when, "offline-1")
        assert (await governor.account_state("acme.com"))["units_used"] == 1
        with pytest.raises(GovernorError, match="last 7 days"):
            await governor.override(ANA, EMAIL, "WRONG_DATA", when - timedelta(days=9))


class TestSenders:
    async def test_revoked_or_replaced_credential_stops_at_once(self, tenant_db, account):
        governor, caller = Governor(tenant_db), await _sender(tenant_db)
        async with tenant_db.transaction() as conn:
            renewed = await renew_credential(conn, caller.sender_id)
        assert renewed is not None
        with pytest.raises(UnknownSenderError):
            await governor.check(caller, EMAIL)
        new = Caller("agent", caller.sender_id, renewed["credential_version"])
        assert (await governor.check(new, EMAIL))["decision"] == Decision.ALLOW
        async with tenant_db.transaction() as conn:
            await set_active(conn, caller.sender_id, False)
        with pytest.raises(UnknownSenderError):
            await governor.check(new, EMAIL)

    async def test_register_shows_activity(self, tenant_db, account):
        caller = await _sender(tenant_db)
        await Governor(tenant_db).reserve(caller, EMAIL, "k")
        async with tenant_db.acquire() as conn:
            [row] = await list_senders(conn, datetime.now(UTC))
        assert (row["requests_7d"], row["within_limits_7d"]) == (1, 1)


class TestReconciliation:
    async def test_contact_is_counted_once_and_the_rest_are_bypasses(self, tenant_db, account):
        account_id, people = account
        governor, caller = Governor(tenant_db), await _sender(tenant_db)
        answer = await governor.reserve(caller, EMAIL, "k")
        sent = datetime.now(UTC)
        await add_touch(tenant_db, account_id, people[0], "EMAIL_SENT", sent)
        await add_touch(tenant_db, account_id, people[1], "EMAIL_SENT", sent + timedelta(hours=1))
        later = sent + timedelta(hours=3)
        assert (await governor.account_state("acme.com", now=sent))["units_used"] == 2
        async with tenant_db.transaction() as conn:
            assert await match_contacts(conn, later) == 1
            assert await match_contacts(conn, later) == 0
            found = await bypasses(conn, later)
            page = await overview(conn, later)
            state = await conn.fetchval(
                "SELECT state FROM governor_reservations WHERE id = $1::uuid", answer["id"]
            )
        # The sender never confirmed, but the CRM shows the contact
        assert state == "CONFIRMED"
        assert (found["total"], found["contacts"]) == (1, 2)
        assert (await governor.account_state("acme.com", now=later))["units_used"] == 2
        assert page["budgets"][0]["units_used"] == 2
        assert (page["requests"], page["within_limits"], page["mode"]) == (1, 1, Mode.ENFORCE)

    async def test_every_reservation_finds_its_own_contact(self, tenant_db, account):
        account_id, people = account
        governor, caller = Governor(tenant_db), await _sender(tenant_db)
        for i in range(3):
            await governor.reserve(caller, EMAIL, f"k{i}")
        sent = datetime.now(UTC)
        for i in range(3):
            await add_touch(tenant_db, account_id, people[i], "EMAIL_SENT", sent)
        async with tenant_db.transaction() as conn:
            assert await match_contacts(conn, sent + timedelta(hours=1)) == 3


async def test_ledger_cannot_be_changed(tenant_db, account):
    await Governor(tenant_db).check(ANA, EMAIL)
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        async with tenant_db.acquire() as conn:
            await conn.execute("DELETE FROM governor_decisions")
