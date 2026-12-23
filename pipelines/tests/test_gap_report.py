"""The Coordination Gap Report on known contact histories."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from pipelines.reports.gap import benchmark, gap_report, overlap_sample

# A Wednesday, so nearby days are in the same week
NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)


class Data:
    """Builds accounts and their history."""

    def __init__(self, conn):
        self.conn = conn

    async def account(self, domain, people=3, band=None):
        account = await self.conn.fetchval(
            "INSERT INTO accounts (domain, arr_band) VALUES ($1, $2) RETURNING id", domain, band
        )
        members = [
            await self.conn.fetchval(
                "INSERT INTO committee_members (account_id, email, title) "
                "VALUES ($1, $2, 'CFO') RETURNING id",
                account,
                f"p{i}@{domain}",
            )
            for i in range(people)
        ]
        return account, domain, members

    async def touch(self, account, days_ago, kind="EMAIL_SENT", ref="1", person=0, **columns):
        inbound = kind in ("EMAIL_REPLIED", "MEETING_BOOKED")
        values = {
            "event_id": str(uuid.uuid4()),
            "account_id": account[0],
            "account_domain": account[1],
            "member_id": account[2][person],
            "channel": "EMAIL",
            "direction": "INBOUND" if inbound else "OUTBOUND",
            "touch_type": kind,
            "sender_type": "HUMAN",
            "sender_system": "HUBSPOT",
            "sender_ref": ref,
            "occurred_at": NOW - timedelta(days=days_ago),
            **columns,
        }
        marks = ", ".join(f"${i}" for i in range(1, len(values) + 1))
        await self.conn.execute(
            f"INSERT INTO fct_outreach_touch ({', '.join(values)}) VALUES ({marks})",  # noqa: S608
            *values.values(),
        )

    async def deal(self, account, days_ago, stage, result="OPEN", deal="d"):
        await self.conn.execute(
            """
            INSERT INTO deals (event_id, crm_source, external_id, account_id, account_domain,
                               stage, result, occurred_at)
            VALUES ($1, 'HUBSPOT', $2, $3, $4, $5, $6, $7)
            """,
            str(uuid.uuid4()),
            f"{account[1]}-{deal}",
            account[0],
            account[1],
            stage,
            result,
            NOW - timedelta(days=days_ago),
        )


@pytest.fixture
async def data(tenant_db):
    async with tenant_db.acquire() as conn:
        yield Data(conn)


async def test_empty_history(tenant_db):
    report = await gap_report(tenant_db, NOW)
    assert report["coverage"]["sender_known"] is None
    assert report["overlaps"]["accounts"] == 0


class TestOverlaps:
    async def test_two_people_in_one_week(self, tenant_db, data):
        account = await data.account("acme.com")
        await data.touch(account, 0, ref="1")
        await data.touch(account, 1, ref="2", person=1)
        overlaps = (await gap_report(tenant_db, NOW))["overlaps"]
        assert (overlaps["accounts"], overlaps["share_of_contacted"]) == (1, 1.0)
        [example] = overlaps["examples"]
        assert (example["senders"], example["people"], example["recipients"]) == (2, 2, 2)

    @pytest.mark.parametrize(
        "second",
        [
            {"ref": "1"},  # the same person again
            {"ref": "1", "sender_type": "AUTOMATION"},  # that person's own sequence
            {"ref": None, "sender_type": "UNKNOWN"},  # could be the same person
            {"ref": "2", "days_ago": 9},  # another week
            {"ref": "2", "kind": "MEETING_HELD"},  # two hosts in one meeting
        ],
    )
    async def test_not_an_overlap(self, tenant_db, data, second):
        account = await data.account("acme.com")
        await data.touch(account, 0, ref="1")
        await data.touch(account, second.pop("days_ago", 1), **second)
        assert (await gap_report(tenant_db, NOW))["overlaps"]["accounts"] == 0

    async def test_person_and_marketing_tool(self, tenant_db, data):
        account = await data.account("acme.com")
        await data.touch(account, 0, ref="1")
        tool = {"sender_type": "AUTOMATION", "sender_system": "HUBSPOT_MARKETING"}
        await data.touch(account, 1, ref=None, **tool)
        assert (await gap_report(tenant_db, NOW))["overlaps"]["accounts"] == 1

    async def test_sample_shows_the_contacts(self, tenant_db, data):
        account = await data.account("acme.com")
        await data.touch(account, 0, ref="1")
        await data.touch(account, 1, ref="2")
        [overlap] = await overlap_sample(tenant_db, 20, NOW)
        assert {c["sender"] for c in overlap["contacts_made"]} == {"HUBSPOT:1", "HUBSPOT:2"}


async def test_single_contact_committees(tenant_db, data):
    one, two = await data.account("one.com", people=4), await data.account("two.com", people=4)
    for i in range(3):
        await data.touch(one, i)
        await data.touch(two, i, person=i)
    section = (await gap_report(tenant_db, NOW))["single_contact"]
    [example] = section["examples"]
    assert example == {"domain": "one.com", "known": 4, "contacts": 3, "contacted_role": "CFO"}


async def test_interest_without_follow_up(tenant_db, data):
    ignored, answered, recent = [await data.account(f"{n}.com") for n in ("a", "b", "c")]
    for account, days in ((ignored, 20), (answered, 20), (recent, 2)):
        await data.conn.execute(
            """
            INSERT INTO raw_web_pageviews (event_id, account_domain, contact_email, event_type,
                                           occurred_at, signal_strength, page_category)
            VALUES ($1, $1, $2, 'PRICING', $3, 'STRONG', 'PRICING')
            """,
            account[1],
            f"p0@{account[1]}",
            NOW - timedelta(days=days),
        )
    await data.touch(answered, 18)
    section = (await gap_report(tenant_db, NOW))["no_follow_up"]
    # The third account can still be followed up in time
    assert [(e["domain"], e["role"]) for e in section["examples"]] == [("a.com", "CFO")]


async def test_contact_volume_by_deal_result(tenant_db, data):
    for i in range(5):
        lost, moved = await data.account(f"lost{i}.com"), await data.account(f"moved{i}.com")
        await data.deal(lost, 60, "demo")
        await data.deal(lost, 10, "demo", "LOST")
        await data.deal(moved, 60, "demo")
        await data.deal(moved, 5, "contract")
        for day in range(8):
            await data.touch(lost, 11 + day)
        for day in range(4):
            await data.touch(moved, 6 + day)
    quiet = await data.account("quiet.com")
    await data.deal(quiet, 80, "demo")
    await data.touch(quiet, 60, kind="EMAIL_REPLIED")
    for day in range(8):
        await data.touch(quiet, 58 - day)
    volume = (await gap_report(tenant_db, NOW))["contact_volume"]
    assert volume["progressed"] == {"deals": 5, "median_contacts_per_week": 1.0}
    assert volume["lost_or_quiet"] == {"deals": 6, "median_contacts_per_week": 2.0}


async def test_small_groups_show_no_value(tenant_db, data):
    account = await data.account("acme.com")
    await data.deal(account, 60, "demo")
    await data.deal(account, 5, "demo", "LOST")
    volume = (await gap_report(tenant_db, NOW))["contact_volume"]["lost_or_quiet"]
    assert volume == {"deals": 1, "median_contacts_per_week": None}


async def test_benchmark_uses_similar_accounts(tenant_db, data):
    own = await data.account("own.com", band="SMB")
    for _ in range(9):
        await data.touch(own, 1)
    for i in range(5):
        peer = await data.account(f"peer{i}.com", band="SMB")
        for _ in range(i + 1):
            await data.touch(peer, 1)
    await data.touch(await data.account("large.com", band="ENTERPRISE"), 1)
    result = await benchmark(tenant_db, "own.com", NOW)
    assert (result["similar_accounts"], result["median_contacts_30d"]) == (5, 3)
    assert result["busier_than"] == 1.0
    assert await benchmark(tenant_db, "large.com", NOW) is None
