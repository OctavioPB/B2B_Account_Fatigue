"""Recovery forecasts, learning from a tenant's history, and activation."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import fakeredis
import numpy as np
import pytest

from pipelines import models as command
from pipelines.tests.test_transforms import NOW, add_account, add_touch, ignored_account
from pipelines.transforms.fatigue import run_fatigue
from pipelines.transforms.intent import run_intent
from pipelines.transforms.learning import run_learning, train_and_test
from pipelines.transforms.recovery import fetch_observations, pause_seconds
from pipelines.transforms.training import Table, fetch_tables
from scoring import registry
from scoring.churn.hazard import HAZARD_NAMES, hazard_row
from scoring.churn.train import train as train_churn
from scoring.intent.train import train as train_intent
from scoring.logistic import LogisticModel
from scoring.models import FEATURE_NAMES, FatigueSeverity
from scoring.recovery.model import Forecast, RecoveryModel
from scoring.registry import RegistryError


@pytest.fixture
def redis():
    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture(scope="module")
def model_files(tmp_path_factory):
    folder = tmp_path_factory.mktemp("models")
    for name, train in (("intent", train_intent), ("churn", train_churn)):
        train(500, 0, str(folder / f"{name}.json"))
    return folder


@pytest.fixture
def built_in(model_files, monkeypatch):
    for name in ("intent", "churn"):
        monkeypatch.setenv(f"{name.upper()}_MODEL_PATH", str(model_files / f"{name}.json"))


async def register(db, model, parameters, accepted=True):
    async with db.transaction() as conn:
        return await registry.register(conn, model, "TENANT", parameters, {}, accepted, NOW)


async def activate(db, model, version):
    async with db.transaction() as conn:
        await registry.activate(conn, model, version, "Ana", "test")


async def value(db, query, *args):
    async with db.acquire() as conn:
        return await conn.fetchval(query, *args)


class TestRecoveryRun:
    async def test_shown_beside_the_score_without_changing_the_pause(self, tenant_db, redis):
        await ignored_account(tenant_db)
        await run_fatigue(tenant_db, redis, NOW)
        assert await value(tenant_db, "SELECT COUNT(*) FROM account_load_state") == 0
        fixed = await value(tenant_db, "SELECT expires_at FROM account_cooldowns")
        later = NOW + timedelta(hours=1)
        await run_fatigue(tenant_db, redis, later, with_recovery=True)
        async with tenant_db.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM account_load_state")
        assert row["model_version"] == "built-in"
        assert row["level"] > 80
        assert later < row["ready_low"] < row["ready_at"] < row["ready_high"]
        assert await value(tenant_db, "SELECT expires_at FROM account_cooldowns") == fixed

    async def test_an_active_model_sets_the_length(self, tenant_db, redis):
        await ignored_account(tenant_db)
        built_in = RecoveryModel.built_in()
        await activate(
            tenant_db, "RECOVERY", await register(tenant_db, "RECOVERY", built_in.to_dict())
        )
        await run_fatigue(tenant_db, redis, NOW, with_recovery=True)
        async with tenant_db.acquire() as conn:
            pause = await conn.fetchrow("SELECT severity::text, expires_at FROM account_cooldowns")
            state = await conn.fetchrow("SELECT ready_at, model_version FROM account_load_state")
        assert state["model_version"] == "tenant-1"
        longest = {"HIGH": 30, "CRITICAL": 90}[pause["severity"]]
        expected = min(state["ready_at"], NOW + timedelta(days=longest))
        assert abs(pause["expires_at"] - expected) < timedelta(seconds=5)

    @pytest.mark.parametrize(
        ("days", "severity", "expected"),
        [(1, "HIGH", 3), (12, "HIGH", 12), (80, "HIGH", 30), (1, "CRITICAL", 14)],
    )
    def test_length_stays_in_its_limits(self, days, severity, expected):
        ready = NOW + timedelta(days=days)
        forecast = Forecast(90, 80, 95, 10, ready, ready, ready)
        assert pause_seconds(forecast, FatigueSeverity(severity), NOW) == expected * 86_400


class TestRegistry:
    async def test_only_accepted_versions_and_rollback(self, tenant_db):
        first = await register(tenant_db, "CHURN", {"n": 1})
        refused = await register(tenant_db, "CHURN", {"n": 2}, accepted=False)
        third = await register(tenant_db, "CHURN", {"n": 3})
        assert (first, refused, third) == (1, 2, 3)
        with pytest.raises(RegistryError, match="acceptance"):
            await activate(tenant_db, "CHURN", refused)
        with pytest.raises(RegistryError, match="no version 9"):
            await activate(tenant_db, "CHURN", 9)
        await activate(tenant_db, "CHURN", first)
        await activate(tenant_db, "CHURN", third)
        async with tenant_db.transaction() as conn:
            assert (await registry.active(conn, "CHURN")).parameters == {"n": 3}
            assert await registry.active(conn, "INTENT") is None
            # A second rollback goes further back, not to version 3 again
            assert await registry.rollback(conn, "CHURN", "Ana", "worse") == first
            assert await registry.rollback(conn, "CHURN", "Ana", "worse") == 0
            assert await registry.active(conn, "CHURN") is None
            with pytest.raises(RegistryError, match="already"):
                await registry.rollback(conn, "CHURN", "Ana", "again")
            assert await conn.fetchval("SELECT COUNT(*) FROM model_activations") == 4

    async def test_command(self, tenant_db):
        await register(tenant_db, "INTENT", {})
        options = ["--tenant", "x", "--actor", "Ana", "--note", "better"]
        args = command.parser().parse_args(["activate", "INTENT", "1", *options])
        shown = await command.run(tenant_db, args)
        assert shown["versions"][0]["is_active"] is True
        args = command.parser().parse_args(["rollback", "INTENT", *options])
        assert (await command.run(tenant_db, args))["versions"][0]["is_active"] is False


async def bulk_history(db, accounts=45, weeks=60, seed=0):
    """Contacts and deals of a tenant whose deals are lost after opt-outs."""
    rng = np.random.default_rng(seed)
    touches, deals, emails, views = [], [], [], []
    start = NOW - timedelta(weeks=weeks)
    async with db.transaction() as conn:
        for a in range(accounts):
            domain = f"a{a}.com"
            account = await conn.fetchval(
                "INSERT INTO accounts (domain) VALUES ($1) RETURNING id", domain
            )
            person = await conn.fetchval(
                "INSERT INTO committee_members (account_id, email) VALUES ($1, $2) RETURNING id",
                account,
                f"p@{domain}",
            )

            def _touch(kind, at, account=account, domain=domain, person=person):
                direction = "OUTBOUND" if kind in ("EMAIL_SENT", "MEETING_HELD") else "INBOUND"
                channel = "MEETING" if kind == "MEETING_HELD" else "EMAIL"
                touches.append(
                    (uuid.uuid4().hex, account, domain, person, channel, direction, kind, at)
                )

            def _deal(deal, result, at, account=account, domain=domain):
                deals.append((uuid.uuid4().hex, deal, account, domain, result, at))

            deal, is_open = 0, False
            for w in range(weeks):
                at = start + timedelta(weeks=w, hours=int(rng.integers(1, 40)))
                if not is_open:
                    deal, is_open = deal + 1, True
                    _deal(f"{a}-{deal}", "OPEN", at)
                trouble = rng.random() < 0.12
                for i in range(int(rng.integers(0, 4))):
                    _touch("EMAIL_SENT", at + timedelta(days=i))
                if rng.random() < 0.15:
                    _touch("EMAIL_REPLIED", at + timedelta(days=1))
                if rng.random() < 0.1:
                    _touch("MEETING_HELD", at + timedelta(days=2))
                for i in range(int(rng.poisson(1 if trouble else 5))):
                    views.append((uuid.uuid4().hex, domain, at + timedelta(hours=i)))
                if trouble:
                    for i in range(3):
                        when = at + timedelta(hours=i)
                        emails.append((uuid.uuid4().hex, domain, f"p@{domain}", when))
                    _touch("UNSUBSCRIBED", at + timedelta(hours=3))
                if rng.random() < (0.7 if trouble else 0.01):
                    _deal(f"{a}-{deal}", "LOST", at + timedelta(days=6))
                    is_open = False
        await conn.executemany(
            "INSERT INTO fct_outreach_touch (event_id, account_id, account_domain, member_id, "
            "channel, direction, touch_type, occurred_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
            touches,
        )
        await conn.executemany(
            "INSERT INTO deals (event_id, crm_source, external_id, account_id, account_domain, "
            "result, occurred_at) VALUES ($1, 'HUBSPOT', $2, $3, $4, $5, $6)",
            deals,
        )
        await conn.executemany(
            "INSERT INTO raw_web_pageviews (event_id, account_domain, event_type, page_url, "
            "signal_strength, session_id, occurred_at, ingested_at) "
            "VALUES ($1, $2, 'page_view', 'x', 'WEAK', 's', $3, $3)",
            views,
        )
        await conn.executemany(
            "INSERT INTO raw_email_engagements (event_id, account_domain, event_type, "
            "contact_email, engagement_type, signal_strength, is_negative, occurred_at, "
            "ingested_at) VALUES ($1, $2, 'email', $3, 'UNSUBSCRIBED', 'MEDIUM', TRUE, $4, $4)",
            emails,
        )


class TestLearning:
    async def test_observations_match_the_live_jobs(self, tenant_db, redis):
        account, people = await add_account(tenant_db)
        start = NOW - timedelta(days=100)
        for day in (0, 70, 75, 80, 85, 98):
            when = start + timedelta(days=day, hours=9)
            await add_touch(tenant_db, account, people[0], "EMAIL_SENT", when)
        await add_touch(tenant_db, account, people[0], "EMAIL_REPLIED", start + timedelta(days=77))
        await add_touch(tenant_db, account, people[1], "SPAM_REPORTED", start + timedelta(days=88))
        async with tenant_db.transaction() as conn:
            data = await fetch_observations(conn, NOW)
        # Day 0 has no history before it, and the result of day 98 is not known yet
        assert data.replied.tolist() == [True, True, False, False]
        assert data.opted_out.tolist() == [False, False, False, True]
        assert (np.diff(data.load[:, 0]) > 0).all()
        # The same score as the fatigue job gives at the start of that day
        day = (start + timedelta(days=85)).replace(hour=0)
        await run_fatigue(tenant_db, redis, day - timedelta(microseconds=1))
        score = await value(tenant_db, "SELECT score FROM account_fatigue_scores")
        assert data.score[3] == pytest.approx(float(score), abs=0.5)

    async def test_labels(self, tenant_db):
        account, people = await add_account(tenant_db)
        async with tenant_db.transaction() as conn:
            await conn.executemany(
                "INSERT INTO deals (event_id, crm_source, external_id, account_id, "
                "account_domain, result, occurred_at) "
                "VALUES ($1, 'HUBSPOT', 'd', $2, 'acme.com', $3, $4)",
                [
                    ("1", account, "OPEN", NOW - timedelta(days=100)),
                    ("2", account, "LOST", NOW - timedelta(days=40)),
                ],
            )
            await conn.execute(
                "INSERT INTO raw_web_pageviews (event_id, account_domain, event_type, page_url, "
                "signal_strength, session_id, occurred_at, ingested_at) "
                "VALUES ('v', 'acme.com', 'page_view', 'x', 'WEAK', 's', $1, $1)",
                NOW - timedelta(days=130),
            )
            tables = await fetch_tables(conn, NOW)
        churn, weekly = tables["CHURN"], tables["TIME_TO_LOSS"]
        # Weeks start 100 days ago. The loss is after 60 days, so within 30 from day 35 on
        assert churn.day.tolist() == [0, 7, 14, 21, 28, 35, 42, 49, 56]
        assert churn.y.tolist() == [0, 0, 0, 0, 0, 1, 1, 1, 1]
        assert weekly.y.tolist() == [0] * 8 + [1]
        assert weekly.X.shape[1] == len(HAZARD_NAMES)

    async def test_whole_run(self, tenant_db, built_in):
        await bulk_history(tenant_db)
        result = await run_learning(tenant_db, NOW)
        assert result["stored"] >= 1
        async with tenant_db.transaction() as conn:
            versions = {v["model"]: v for v in await registry.history(conn)}
            assert not any(v["is_active"] for v in versions.values())
            assert await conn.fetchval("SELECT COUNT(*) FROM model_drift") == 2
        assert versions["TIME_TO_LOSS"]["data_source"] == "TENANT"
        metrics = versions["TIME_TO_LOSS"]["metrics"]
        assert metrics["events"]["later"] >= 15
        assert metrics["segments"]["DEFAULT"]["rows"] > 100

    async def test_little_data_stores_nothing(self, tenant_db, built_in):
        await add_account(tenant_db)
        result = await run_learning(tenant_db, NOW)
        assert (result["stored"], result["accepted"]) == (0, 0)


def table(n=3000, signal=1.5, seed=0):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(n, len(FEATURE_NAMES)))
    p = 1 / (1 + np.exp(1.5 - signal * x[:, 7]))
    names = np.array([f"a{i % 60}" for i in range(n)], dtype=object)
    y = (rng.random(n) < p).astype(int)
    return Table(x, y, np.arange(n) / 8, names, np.array(["SMB"] * n, dtype=object))


class TestAcceptance:
    def _built_in(self):
        other = table(seed=9, signal=-0.5)
        return LogisticModel.fit(other.X, other.y)

    def test_better_model_is_accepted(self):
        model, metrics = train_and_test("CHURN", table(), self._built_in())
        assert model is not None
        assert metrics["problems"] == []
        assert metrics["brier"] < metrics["brier_before"]

    def test_noise_is_not(self):
        plain = table(seed=9, signal=0.0)
        rate = LogisticModel.fit(plain.X, plain.y, C=1e-4)
        _, metrics = train_and_test("CHURN", table(signal=0.0), rate)
        assert "not clearly better" in metrics["problems"][0]

    def test_few_events(self):
        model, metrics = train_and_test("CHURN", table(150), self._built_in())
        assert model is None
        assert metrics["problems"]


async def test_scores_use_the_active_models(tenant_db, built_in):
    account, _ = await add_account(tenant_db)
    async with tenant_db.transaction() as conn:
        await conn.execute(
            "INSERT INTO deals (event_id, crm_source, external_id, account_id, account_domain, "
            "result, occurred_at) VALUES ('1', 'HUBSPOT', 'd', $1, 'acme.com', 'OPEN', $2)",
            account,
            NOW - timedelta(days=21),
        )
    await run_intent(tenant_db, NOW)
    data = table()
    churn = LogisticModel.fit(data.X, data.y).to_dict()
    rows = np.array([hazard_row(list(x), 1.0) for x in data.X])
    hazard = LogisticModel.fit(rows, data.y, names=HAZARD_NAMES).to_dict()
    await activate(tenant_db, "CHURN", await register(tenant_db, "CHURN", churn))
    await activate(tenant_db, "TIME_TO_LOSS", await register(tenant_db, "TIME_TO_LOSS", hazard))
    await run_intent(tenant_db, NOW + timedelta(hours=4))
    async with tenant_db.acquire() as conn:
        found = await conn.fetch(
            "SELECT model_version, signal_breakdown::text AS b FROM account_scores "
            "WHERE score_type = 'CHURN' ORDER BY computed_at"
        )
    assert [r["model_version"] for r in found] == ["2.0.0", "tenant-1"]
    before, after = (json.loads(r["b"]) for r in found)
    assert (before["trained_on"], after["trained_on"]) == ("SYNTHETIC", "TENANT")
    assert before["evidence"]["missing"][0] == "NO_RECENT_SIGNALS"
    assert "time_to_loss" not in before
    assert set(after["time_to_loss"]["within_weeks"]) == {"4", "8", "12"}
