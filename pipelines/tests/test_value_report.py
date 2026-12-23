"""The Value Ledger: every figure can be opened, and evidence is not mixed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from governor import experiment
from governor.rules import Mode
from governor.service import set_mode
from pipelines.reports.summary import as_text, send_email, weekly_summary
from pipelines.reports.value import (
    FIGURES,
    difference_interval,
    month_period,
    records,
    value_report,
)
from pipelines.tests.test_transforms import add_account, add_touch
from storage.config import StorageSettings

NOW = datetime.now(UTC)
START, END = NOW - timedelta(days=20), NOW + timedelta(days=10)


async def _decide(conn, account, action, response, replied):
    action_id = await conn.fetchval(
        """
        INSERT INTO next_best_actions (account_id, account_domain, action_type, priority,
            rationale, expires_at, created_at)
        VALUES ($1, 'acme.com', $2::text::nba_action_type, 2, 'Because', $3, $4) RETURNING id
        """,
        account,
        action,
        NOW + timedelta(days=1),
        NOW - timedelta(days=1),
    )
    await conn.execute(
        """
        INSERT INTO nba_decisions (action_id, account_id, account_domain, decided_at, rule_id,
            playbook_version, inputs, eligible_actions, chosen_action, selection_probability)
        VALUES ($1, $2, 'acme.com', $3, 'x', 0, '{}', ARRAY[$4::text], $4::text, 1)
        """,
        action_id,
        account,
        NOW - timedelta(days=1),
        action,
    )
    if response:
        await conn.execute(
            "INSERT INTO nba_events (action_id, event_type, reason, actor) "
            "VALUES ($1, $2, $3, 'A')",
            action_id,
            response,
            "DISAGREE" if response == "REJECTED" else None,
        )
    await conn.execute(
        "INSERT INTO account_outcomes "
        "VALUES ($1, $2, 30, $3, FALSE, FALSE, FALSE, FALSE, FALSE, $4)",
        action_id,
        account,
        replied,
        NOW - timedelta(hours=1),
    )


@pytest.fixture
async def month(tenant_db):
    account, people = await add_account(tenant_db)
    await add_touch(tenant_db, account, people[0], "EMAIL_SENT", NOW - timedelta(days=2))
    await add_touch(tenant_db, account, people[0], "EMAIL_SENT", NOW - timedelta(days=40))
    await add_touch(tenant_db, account, people[1], "UNSUBSCRIBED", NOW - timedelta(days=2))
    async with tenant_db.transaction() as conn:
        await _decide(conn, account, "NURTURE", "ACCEPTED", True)
        await _decide(conn, account, "RE_ENGAGE", "REJECTED", False)
        await _decide(conn, account, "DEAL_REVIEW", None, False)
    return tenant_db


async def test_every_figure_has_its_records(month):
    report = await value_report(month, START, END)
    assert report["activity"]["contacts"] == 1
    assert report["activity"]["opt_outs"] == 1
    assert (report["activity"]["accepted"], report["activity"]["rejected"]) == (1, 1)
    association = report["association"]
    assert association["followed"] == {"recommendations": 1, "replied": 1, "share": 1.0}
    assert association["not_followed"] == {"recommendations": 2, "replied": 0, "share": 0.0}
    shown = {
        **report["activity"],
        **{g: association[g]["recommendations"] for g in ("followed", "not_followed")},
        **{f"{g}_replied": association[g]["replied"] for g in ("followed", "not_followed")},
    }
    assert set(shown) == set(FIGURES)
    for figure, value in shown.items():
        rows = await records(month, figure, START, END)
        assert len(rows) == value, figure
        assert all(r["account_domain"] == "acme.com" for r in rows)
        assert not any("@" in str(r) for r in rows)
    assert report["comparison"] is None
    assert await records(month, "control", START, END) == []


async def test_comparison_counts_only_what_followed_enforcement(tenant_db):
    accounts = [await add_account(tenant_db, f"c{i}.com", members=1) for i in range(60)]
    async with tenant_db.transaction() as conn:
        await experiment.start(conn, "Pilot", 0.5, "Ana")
        before = await value_report(tenant_db, START, END)
        assert before["comparison"]["metrics"] == []  # nothing is enforced yet
        await set_mode(conn, Mode.ENFORCE, "Ana")
        arms = {
            r["account_id"]: r["arm"]
            for r in await conn.fetch("SELECT * FROM experiment_assignments")
        }
    for account, people in accounts:
        # An old reply of everybody, and new replies of the treated accounts only
        await add_touch(tenant_db, account, people[0], "EMAIL_REPLIED", NOW - timedelta(days=5))
        if arms[account] == "TREATMENT":
            when = datetime.now(UTC) + timedelta(minutes=1)
            await add_touch(tenant_db, account, people[0], "EMAIL_REPLIED", when)
    later = NOW + timedelta(days=5)
    comparison = (await value_report(tenant_db, START, END, later))["comparison"]
    assert (comparison["treatment"], comparison["control"]) == (30, 30)
    replied = comparison["metrics"][0]
    assert replied["is_primary"]
    assert (replied["treatment"], replied["control"]) == (1.0, 0.0)
    assert replied["is_conclusive"]
    assert not any(m["is_conclusive"] for m in comparison["metrics"][1:])
    assert len(await records(tenant_db, "treatment", START, END)) == 30


async def test_few_accounts_give_no_result(tenant_db):
    for i in range(10):
        await add_account(tenant_db, f"c{i}.com", members=0)
    async with tenant_db.transaction() as conn:
        await experiment.start(conn, "Pilot", 0.5, "Ana")
        await set_mode(conn, Mode.ENFORCE, "Ana")
    comparison = (await value_report(tenant_db, START, END, NOW + timedelta(days=5)))["comparison"]
    assert comparison["treatment"] == 5
    assert comparison["metrics"] == []


def test_interval_matches_the_published_example():
    """Newcombe (1998), method 10: 56/70 against 48/80."""
    low, high = difference_interval(56, 70, 48, 80)
    assert (round(low, 4), round(high, 4)) == (0.0524, 0.3339)


def test_months():
    assert month_period("2026-12") == (
        datetime(2026, 12, 1, tzinfo=UTC),
        datetime(2027, 1, 1, tzinfo=UTC),
    )
    with pytest.raises(ValueError, match="does not match"):
        month_period("december")


async def test_weekly_summary(month):
    summary = await weekly_summary(month, NOW - timedelta(days=6))
    text = as_text(summary, "https://app.test")
    assert "Contacts recorded: 1 (week before: 0)" in text
    assert "acme.com: Review the deal" in text
    assert "not effects" in text
    assert "@" not in text


async def test_email_is_encrypted_before_the_password(monkeypatch):
    server = MagicMock()
    connect = MagicMock()
    connect.return_value.__enter__.return_value = server
    monkeypatch.setattr("pipelines.reports.summary.smtplib.SMTP", connect)
    settings = StorageSettings.model_construct(
        smtp_host="mail", smtp_port=587, smtp_username="u", smtp_password="p", smtp_from="a@x.com"
    )
    await send_email(settings, "ana@x.com", "Week", "Text")
    assert [c[0] for c in server.method_calls] == ["starttls", "login", "send_message"]
    assert server.send_message.call_args.args[0]["To"] == "ana@x.com"
