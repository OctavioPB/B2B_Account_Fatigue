"""Job runner and dbt project against a real PostgreSQL."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path

import psycopg2
import pytest

from pipelines import jobs
from storage.tenancy import TenantError

_DBT = shutil.which("dbt", path=str(Path(sys.executable).parent)) or shutil.which("dbt")
_PROJECT = Path(jobs.__file__).parent / "dbt"


@pytest.fixture
def configured(monkeypatch, postgres_url):
    monkeypatch.setenv("DATABASE_URL", postgres_url)
    from storage.config import get_storage_settings

    get_storage_settings.cache_clear()
    yield postgres_url
    get_storage_settings.cache_clear()


def execute(url: str, sql: str, fetch: bool = True):
    conn = psycopg2.connect(url)
    try:
        with conn, conn.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchall() if fetch else None
    finally:
        conn.close()


def test_one_failing_tenant_does_not_stop_the_others(monkeypatch):
    done = []

    def run_job(name, tenant, as_of):
        if tenant == "bad":
            raise RuntimeError("broken")
        done.append((name, tenant))
        return {}

    monkeypatch.setattr(jobs, "list_tenants", lambda: ["a", "bad", "c"])
    monkeypatch.setattr(jobs, "run_job", run_job)
    monkeypatch.setattr(sys, "argv", ["jobs", "nba"])
    assert jobs.main() == 1
    assert done == [("nba", "a"), ("nba", "c")]


def test_unknown_tenant_is_refused(configured):
    with pytest.raises(TenantError):
        jobs.run_job("fatigue", "nobody")


def test_job_runs_for_a_listed_tenant(configured, make_tenant, monkeypatch):
    import fakeredis

    tenant = make_tenant()
    monkeypatch.setattr(
        jobs.redis.Redis, "from_url", lambda *_, **__: fakeredis.FakeRedis(decode_responses=True)
    )
    execute(
        configured, f"INSERT INTO {tenant.schema_name}.accounts (domain) VALUES ('a.com')", False
    )
    assert tenant.slug in jobs.list_tenants()
    assert jobs.run_job("fatigue", tenant.slug) == {"scored": 1, "pauses_started": 0}


@pytest.mark.skipif(
    _DBT is None or not (_PROJECT / "dbt_packages").exists(), reason="needs dbt and 'dbt deps'"
)
def test_dbt_builds_each_tenant_in_its_own_schemas(configured, make_tenant, monkeypatch, tmp_path):
    shutil.copy(_PROJECT / "profiles.yml.example", tmp_path / "profiles.yml")
    monkeypatch.setenv("DBT_PROFILES_DIR", str(tmp_path))
    monkeypatch.setenv("DBT_EXECUTABLE", str(_DBT))
    monkeypatch.setitem(os.environ, "PYTHONUTF8", "1")
    monkeypatch.setattr(jobs.tempfile, "gettempdir", lambda: str(tmp_path))
    tenant, other = make_tenant(), make_tenant()
    schema = tenant.schema_name
    execute(
        configured,
        f"""
        INSERT INTO {schema}.accounts (domain, name) VALUES ('acme.com', 'Acme');
        INSERT INTO {schema}.committee_members (account_id, email, title)
        SELECT id, 'cfo@acme.com', 'CFO' FROM {schema}.accounts;
        INSERT INTO {schema}.raw_email_engagements (event_id, account_domain, contact_email,
            event_type, engagement_type, signal_strength, occurred_at, ingested_at)
        VALUES ('e1', 'acme.com', 'cfo@acme.com', 'email_engagement', 'CLICKED', 'STRONG',
                NOW(), NOW());
        """,
        False,
    )
    asyncio.run(asyncio.to_thread(jobs.run_dbt, tenant, "build"))

    warehouse = "dbt_" + schema.removeprefix("tenant_")
    count = f"SELECT COUNT(*) FROM {warehouse}_"
    assert execute(configured, count + "marts.fct_account_signal_hourly") == [(1,)]
    assert execute(configured, count + "marts.fct_committee_engagement") == [(1,)]

    # A new event changes last_signal_at, which must not add a version. A new title must.
    members = f"{schema}.committee_members"
    execute(configured, f"UPDATE {members} SET last_signal_at = NOW()", False)
    jobs.run_dbt(tenant, "snapshot")
    assert execute(configured, count + "snapshots.snap_committee_members") == [(1,)]
    execute(configured, f"UPDATE {members} SET title = 'CEO'", False)
    jobs.run_dbt(tenant, "snapshot")
    assert execute(configured, count + "snapshots.snap_committee_members") == [(2,)]

    neighbour = "dbt_" + other.schema_name.removeprefix("tenant_")
    assert not execute(configured, f"SELECT 1 FROM pg_namespace WHERE nspname LIKE '{neighbour}%'")


@pytest.mark.skipif(
    _DBT is None or not (_PROJECT / "dbt_packages").exists(), reason="needs dbt and 'dbt deps'"
)
def test_incremental_facts_match_a_full_rebuild(configured, make_tenant, monkeypatch, tmp_path):
    shutil.copy(_PROJECT / "profiles.yml.example", tmp_path / "profiles.yml")
    monkeypatch.setenv("DBT_PROFILES_DIR", str(tmp_path))
    monkeypatch.setenv("DBT_EXECUTABLE", str(_DBT))
    monkeypatch.setitem(os.environ, "PYTHONUTF8", "1")
    monkeypatch.setattr(jobs.tempfile, "gettempdir", lambda: str(tmp_path))
    tenant = make_tenant()
    schema = tenant.schema_name

    def add_email(name: str, occurred_at: str, ingested_at: str) -> None:
        execute(
            configured,
            f"""
            INSERT INTO {schema}.raw_email_engagements (event_id, account_domain, contact_email,
                event_type, engagement_type, signal_strength, occurred_at, ingested_at)
            VALUES ('{name}', 'acme.com', 'cfo@acme.com', 'email_engagement', 'CLICKED',
                    'STRONG', {occurred_at}, {ingested_at})
            """,
            False,
        )

    def facts() -> dict[str, list[tuple]]:
        marts = "dbt_" + schema.removeprefix("tenant_") + "_marts"
        return {
            table: execute(
                configured,
                f"SELECT {bucket}, signal_count FROM {marts}.{table} ORDER BY 1",
            )
            for table, bucket in (
                ("fct_account_signal_hourly", "signal_hour"),
                ("fct_committee_engagement", "signal_day"),
            )
        }

    execute(
        configured,
        f"""
        INSERT INTO {schema}.accounts (domain, name) VALUES ('acme.com', 'Acme');
        INSERT INTO {schema}.committee_members (account_id, email, title)
        SELECT id, 'cfo@acme.com', 'CFO' FROM {schema}.accounts;
        """,
        False,
    )
    # One hour and one day that the lookback limit, now() - 3 days, cuts in two
    limit = "NOW() - INTERVAL '3 days'"
    for name, start, length in (("hour", "hour", "1 hour"), ("day", "day", "1 day")):
        first = f"DATE_TRUNC('{start}', {limit})"
        add_email(f"{name}-first", first, first)
        last = f"{first} + INTERVAL '{length}' - INTERVAL '1 second'"
        add_email(f"{name}-last", last, last)
    # An old event. Another one from the same hour arrives after the first run
    old = "DATE_TRUNC('hour', NOW() - INTERVAL '10 days')"
    add_email("old", old, old)
    jobs.run_dbt(tenant, "build")
    add_email("late", f"{old} + INTERVAL '1 minute'", "NOW()")
    jobs.run_dbt(tenant, "build")
    incremental = facts()

    jobs.run_dbt(tenant, "build", "--full-refresh")
    assert incremental == facts()
    for rows in incremental.values():
        assert sum(count for _, count in rows) == 6


@pytest.mark.skipif(
    _DBT is None or not (_PROJECT / "dbt_packages").exists(), reason="needs dbt and 'dbt deps'"
)
def test_a_new_title_leaves_one_current_version(configured, make_tenant, monkeypatch, tmp_path):
    shutil.copy(_PROJECT / "profiles.yml.example", tmp_path / "profiles.yml")
    monkeypatch.setenv("DBT_PROFILES_DIR", str(tmp_path))
    monkeypatch.setenv("DBT_EXECUTABLE", str(_DBT))
    monkeypatch.setitem(os.environ, "PYTHONUTF8", "1")
    monkeypatch.setattr(jobs.tempfile, "gettempdir", lambda: str(tmp_path))
    tenant = make_tenant()
    schema = tenant.schema_name
    warehouse = "dbt_" + schema.removeprefix("tenant_")
    execute(
        configured,
        f"""
        INSERT INTO {schema}.accounts (domain, name) VALUES ('acme.com', 'Acme');
        INSERT INTO {schema}.committee_members (account_id, email, title)
        SELECT id, 'cfo@acme.com', 'CFO' FROM {schema}.accounts;
        """,
        False,
    )
    jobs.run_dbt(tenant, "build")

    # The first version is older than the lookback of the incremental models
    execute(
        configured,
        f"""
        UPDATE {warehouse}_snapshots.snap_committee_members
        SET dbt_updated_at = dbt_updated_at - INTERVAL '10 days',
            dbt_valid_from = dbt_valid_from - INTERVAL '10 days';
        UPDATE {schema}.committee_members SET title = 'CEO';
        INSERT INTO {schema}.raw_email_engagements (event_id, account_domain, contact_email,
            event_type, engagement_type, signal_strength, occurred_at, ingested_at)
        VALUES ('e1', 'acme.com', 'cfo@acme.com', 'email_engagement', 'CLICKED', 'STRONG',
                NOW(), NOW());
        """,
        False,
    )
    jobs.run_dbt(tenant, "build")

    assert execute(
        configured,
        f"""
        SELECT title, is_current_version FROM {warehouse}_intermediate.int_committee_composition
        ORDER BY dbt_valid_from
        """,
    ) == [("CFO", False), ("CEO", True)]
    # Two current versions would count the signal twice
    signals = f"SELECT signal_count FROM {warehouse}_marts.fct_committee_engagement"
    assert execute(configured, signals) == [(1,)]
