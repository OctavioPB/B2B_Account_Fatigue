"""Guided setup and the committee map."""

from __future__ import annotations

from datetime import timedelta

import pytest

from pipelines.reports.committee import committee_map
from pipelines.reports.setup import setup_state, steps
from pipelines.tests.test_transforms import NOW, add_account, add_touch

NOTHING = {
    "imports": [],
    "accounts": 0,
    "matched": 0,
    "contacts": 0,
    "unmatched": 0,
    "deals": 0,
    "deals_with_amount": 0,
    "scored_at": None,
    "scored": 0,
    "people": 1,
    "people_ready": 1,
}
READY = {
    "imports": ["DONE", "DONE"],
    "accounts": 20,
    "matched": 900,
    "contacts": 600,
    "unmatched": 30,
    "deals": 10,
    "deals_with_amount": 9,
    "scored_at": NOW - timedelta(minutes=30),
    "scored": 20,
    "people": 3,
    "people_ready": 2,
}


def states(facts, connection="ACTIVE"):
    return {s["key"]: s["state"] for s in steps(facts, connection, NOW)}


def test_first_day_and_ready():
    assert set(states(NOTHING, None).values()) == {"OPEN"}
    assert set(states(READY).values()) == {"DONE"}


@pytest.mark.parametrize(
    ("changes", "connection", "step", "state"),
    [
        ({}, "NEEDS_RECONNECT", "CRM", "PROBLEM"),
        ({}, "DISCONNECTED", "CRM", "OPEN"),
        ({"imports": []}, "ACTIVE", "IMPORT", "RUNNING"),
        ({"imports": ["DONE", "RUNNING"]}, "ACTIVE", "IMPORT", "RUNNING"),
        ({"imports": ["RUNNING", "FAILED"]}, "ACTIVE", "IMPORT", "PROBLEM"),
        ({"unmatched": 400}, "ACTIVE", "ACCOUNTS", "PROBLEM"),
        ({"deals_with_amount": 2}, "ACTIVE", "AMOUNTS", "PROBLEM"),
        ({"scored_at": None}, "ACTIVE", "SCORES", "RUNNING"),
        ({"scored_at": NOW - timedelta(days=2)}, "ACTIVE", "SCORES", "PROBLEM"),
        ({"contacts": 10}, "ACTIVE", "REPORT", "OPEN"),
        ({"people_ready": 1}, "ACTIVE", "PEOPLE", "RUNNING"),
    ],
)
def test_each_state(changes, connection, step, state):
    assert states({**READY, **changes}, connection)[step] == state


async def test_setup_reads_the_tenant(tenant_db):
    account, people = await add_account(tenant_db)
    await add_touch(tenant_db, account, people[0], "EMAIL_SENT", NOW - timedelta(days=1))
    found = await setup_state(tenant_db, "ACTIVE", {"people": 1, "people_ready": 1}, NOW)
    by_key = {s["key"]: s for s in found["steps"]}
    assert by_key["ACCOUNTS"]["state"] == "DONE"
    assert by_key["REPORT"]["count"] == 1
    assert not found["is_complete"]


async def test_map(tenant_db):
    account, people = await add_account(tenant_db)
    titles = [("CFO", "C_SUITE"), ("IT Manager", "MANAGER"), ("Head of Legal", "VP"), (None, None)]
    async with tenant_db.transaction() as conn:
        for person, (title, level) in zip(people, titles, strict=False):
            await conn.execute(
                "UPDATE committee_members SET title = $2, "
                "seniority_level = COALESCE($3::seniority_level, seniority_level) WHERE id = $1",
                person,
                title,
                level,
            )
        await conn.execute(
            "UPDATE committee_members SET is_active = FALSE WHERE id = $1", people[4]
        )
    for person, kind, days in (
        (0, "EMAIL_SENT", 5),
        (0, "EMAIL_REPLIED", 4),
        (1, "EMAIL_SENT", 5),
        (1, "EMAIL_REPLIED", 90),
        (2, "EMAIL_SENT", 9),
        (2, "BOUNCED", 9),
    ):
        await add_touch(tenant_db, account, people[person], kind, NOW - timedelta(days=days))
    found = await committee_map(tenant_db, str(account), NOW)
    by_name = {d["department"]: d for d in found["departments"]}
    assert by_name["procurement"] == {
        "department": "procurement",
        "is_expected": True,
        "people": [],
    }
    state = {name: [p["state"] for p in d["people"]] for name, d in by_name.items()}
    assert (state["finance"], state["technology"], state["legal"]) == (
        ["REACHED"],
        ["SILENT"],
        ["UNREACHABLE"],
    )
    assert state[None] == ["NOT_CONTACTED"]
    assert found["departments"][-1]["department"] is None
    assert "@" not in str(found)
