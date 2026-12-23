"""Scoring and decision jobs against a real PostgreSQL."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import fakeredis
import pytest

from pipelines.transforms.fatigue import run_fatigue
from pipelines.transforms.intent import run_intent
from pipelines.transforms.nba import run_nba

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


@pytest.fixture
def redis():
    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture(scope="session")
def models(tmp_path_factory):
    from scoring.churn.train import train as train_churn
    from scoring.intent.train import train as train_intent

    directory = tmp_path_factory.mktemp("models")
    options = {"n_samples": 500, "random_state": 0}
    intent, _ = train_intent(**options, model_path=str(directory / "intent.joblib"))
    churn, _ = train_churn(**options, model_path=str(directory / "churn.joblib"))
    return {"intent_model": intent, "churn_model": churn}


async def add_account(db, domain="acme.com", members=5, arr_band=None):
    async with db.acquire() as conn:
        account = await conn.fetchval(
            "INSERT INTO accounts (domain, arr_band) VALUES ($1, $2) RETURNING id",
            domain,
            arr_band,
        )
        people = [
            await conn.fetchval(
                "INSERT INTO committee_members (account_id, email) VALUES ($1, $2) RETURNING id",
                account,
                f"p{i}@{domain}",
            )
            for i in range(members)
        ]
    return account, people


async def add_touch(db, account, member, kind, when, channel="EMAIL", machine=False):
    outbound = kind in ("EMAIL_SENT", "CALL", "MEETING_HELD", "SOCIAL_SENT", "WEBINAR_INVITED")
    async with db.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO fct_outreach_touch (event_id, account_id, account_domain, member_id,
                channel, direction, touch_type, is_probable_machine, occurred_at)
            VALUES ($1, $2, 'acme.com', $3, $4, $5, $6, $7, $8)
            """,
            str(uuid.uuid4()),
            account,
            member,
            channel,
            "OUTBOUND" if outbound else "INBOUND",
            kind,
            machine,
            when,
        )


async def fetchrow(db, query, *args):
    async with db.acquire() as conn:
        return dict(await conn.fetchrow(query, *args))


async def ignored_account(db):
    """Four emails a day for 35 days. One person unsubscribed and nobody replied."""
    account, people = await add_account(db)
    for day in range(35):
        for person in people[:4]:
            await add_touch(db, account, person, "EMAIL_SENT", NOW - timedelta(days=day, hours=1))
    await add_touch(db, account, people[0], "UNSUBSCRIBED", NOW - timedelta(days=3))
    return account, people


class TestFatigue:
    async def test_ignored_account_is_paused_once(self, tenant_db, redis):
        await ignored_account(tenant_db)
        assert await run_fatigue(tenant_db, redis, NOW) == {"scored": 1, "pauses_started": 1}
        row = await fetchrow(tenant_db, "SELECT * FROM account_fatigue_scores")
        assert row["severity"] in ("HIGH", "CRITICAL")
        assert (row["outreach_7d"], row["outreach_30d"]) == (28, 120)

        # The same run again, and then a later one
        await run_fatigue(tenant_db, redis, NOW)
        assert (await run_fatigue(tenant_db, redis, NOW + timedelta(minutes=30)))[
            "pauses_started"
        ] == 0
        async with tenant_db.acquire() as conn:
            assert await conn.fetchval("SELECT COUNT(*) FROM account_fatigue_scores") == 2
            assert await conn.fetchval("SELECT COUNT(*) FROM account_cooldowns") == 1

    async def test_every_channel_counts_and_responses_are_not_sends(self, tenant_db, redis):
        account, people = await add_account(tenant_db)
        when = NOW - timedelta(days=1)
        for kind, channel in (
            ("EMAIL_SENT", "EMAIL"),
            ("CALL", "PHONE"),
            ("SOCIAL_SENT", "LINKEDIN"),
            ("WEBINAR_INVITED", "WEBINAR"),
            ("EMAIL_OPENED", "EMAIL"),
            ("EMAIL_CLICKED", "EMAIL"),
        ):
            await add_touch(tenant_db, account, people[0], kind, when, channel)
        await run_fatigue(tenant_db, redis, NOW)
        row = await fetchrow(tenant_db, "SELECT * FROM account_fatigue_scores")
        assert row["outreach_7d"] == 4

    async def test_scanner_clicks_do_not_hide_silence(self, tenant_db, redis):
        account, people = await ignored_account(tenant_db)
        for day in range(35):
            await add_touch(
                tenant_db,
                account,
                people[0],
                "EMAIL_CLICKED",
                NOW - timedelta(days=day),
                machine=True,
            )
        await run_fatigue(tenant_db, redis, NOW)
        row = await fetchrow(tenant_db, "SELECT severity::text FROM account_fatigue_scores")
        assert row["severity"] in ("HIGH", "CRITICAL")

    async def test_stored_arr_band_selects_the_segment(self, tenant_db, redis):
        await add_account(tenant_db, arr_band="LARGE_ENTERPRISE")
        await run_fatigue(tenant_db, redis, NOW)
        row = await fetchrow(tenant_db, "SELECT account_segment FROM account_fatigue_scores")
        assert row["account_segment"] == "ENTERPRISE"

    async def test_pause_of_one_tenant_is_not_visible_to_another(
        self, pg_pool, make_tenant, tenant_db, redis
    ):
        await ignored_account(tenant_db)
        await run_fatigue(tenant_db, redis, NOW)
        [key] = redis.keys()
        assert key.startswith(tenant_db.tenant.schema_name)

    async def test_lost_redis_data_does_not_end_a_pause(self, tenant_db, redis):
        account, _ = await ignored_account(tenant_db)
        await run_fatigue(tenant_db, redis, NOW)
        redis.flushall()
        later = NOW + timedelta(days=1)
        assert (await run_fatigue(tenant_db, redis, later))["pauses_started"] == 0
        [key] = redis.keys()
        assert redis.ttl(key) <= 29 * 86_400


class TestIntent:
    async def test_scores_every_account_once_per_run(self, tenant_db, models):
        account, people = await add_account(tenant_db)
        await add_account(tenant_db, "quiet.com")
        async with tenant_db.acquire() as conn:
            for i in range(6):
                await conn.execute(
                    """
                    INSERT INTO raw_web_pageviews (event_id, account_domain, contact_email,
                        event_type, occurred_at, signal_strength, page_category)
                    VALUES ($1, 'acme.com', $2, 'PRICING', $3, 'STRONG', 'PRICING')
                    """,
                    str(i),
                    f"p{i % 3}@acme.com",
                    NOW - timedelta(days=i),
                )
        for _ in range(2):
            assert await run_intent(tenant_db, NOW, **models) == {"scored": 2}
        async with tenant_db.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM account_scores WHERE score_type = 'INTENT' ORDER BY account_domain"
            )
            assert await conn.fetchval("SELECT COUNT(*) FROM account_scores") == 4
        import json

        features = json.loads(rows[0]["feature_vector"])
        assert features["high_intent_signals_7d"] == 6
        assert features["unique_members_30d"] == 3
        assert features["committee_coverage_pct_30d"] > 0
        assert rows[0]["score"] > rows[1]["score"]


class TestDecisions:
    async def test_paused_account_gets_a_cooldown(self, tenant_db, redis):
        await ignored_account(tenant_db)
        await run_fatigue(tenant_db, redis, NOW)
        [action] = await run_nba(tenant_db, redis, NOW)
        assert action.action_type.value == "COOLDOWN"
        assert await run_nba(tenant_db, redis, NOW + timedelta(minutes=1)) == []

    async def test_old_scores_are_unknown(self, tenant_db, redis):
        account, _ = await add_account(tenant_db)
        async with tenant_db.acquire() as conn:
            for kind, score, risk in (("INTENT", 95, None), ("CHURN", 0.05, "LOW")):
                await conn.execute(
                    """
                    INSERT INTO account_scores (account_id, account_domain, score_type, score,
                        confidence, risk_level, model_version, computed_at)
                    VALUES ($1, 'acme.com', $2::score_type, $3, 0.9, $4::churn_risk_level, 'v', $5)
                    """,
                    account,
                    kind,
                    score,
                    risk,
                    NOW - timedelta(days=3),
                )
        await run_fatigue(tenant_db, redis, NOW)
        [action] = await run_nba(tenant_db, redis, NOW)
        assert action.intent_score is None
        assert action.action_type.value not in ("ACCELERATE", "PRICING_TRIGGER")

    async def test_redis_failure_stops_the_job(self, tenant_db):
        class Down:
            def get(self, key):
                raise ConnectionError

        await add_account(tenant_db)
        with pytest.raises(ConnectionError):
            await run_nba(tenant_db, Down(), NOW)
