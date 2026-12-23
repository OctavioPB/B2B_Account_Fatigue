"""The analytics layer that Lightdash reads: access, personal data and definitions."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import uuid
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import psycopg2
import pytest
import yaml

from pipelines import jobs
from pipelines.reports.value import count_figures
from scripts.seed_demo import _PEOPLE, seed_demo
from storage.analytics import (
    AnalyticsError,
    create_access,
    layer_name,
    remove_access,
    role_name,
    rotate_password,
)
from storage.config import get_storage_settings
from storage.migrate import create_tenant
from storage.tenancy import Tenant, TenantDatabase, create_pool

_PROJECT = Path(jobs.__file__).parent / "dbt"
_LIGHTDASH = Path(jobs.__file__).parents[1] / "infra" / "lightdash"
_DBT = shutil.which("dbt", path=str(Path(sys.executable).parent)) or shutil.which("dbt")

# Every column that Lightdash can read. Before adding one, check that it holds no name,
# email, person, sender name or employee, and no JSON (ADR 0017)
APPROVED = {
    "rpt_account": "account_id domain company_name industry arr_band employee_count added_at",
    "rpt_fatigue_daily": "fatigue_day_id account_id score_date score severity is_high "
    "outreach_7d outreach_30d",
    "rpt_recommendation": "recommendation_id account_id decided_at action_type rule_id policy "
    "playbook_version response responded_at rejection_reason changed_to has_result_30d "
    "replied_30d met_30d opted_out_30d",
    "rpt_governor_request": "request_id account_id requested_at operation sender_type channel "
    "purpose rule_id evaluated decision mode override_reason is_held_back is_over_limit_allowed",
    "rpt_contact_daily": "contact_day_id account_id contact_date channel direction sender_type "
    "contacts replies opt_outs",
    "rpt_pause": "pause_id account_id started_at severity trigger_score ended_at length_days",
}


def models() -> dict[str, dict]:
    text = (_PROJECT / "models" / "analytics" / "analytics.yml").read_text(encoding="utf-8")
    return {m["name"]: m for m in yaml.safe_load(text)["models"]}


def metrics() -> dict[str, dict]:
    """Every metric, by the name that Lightdash gives it."""
    found = {}
    for name, model in models().items():
        groups = [model["config"]["meta"].get("metrics", {})]
        groups += [c.get("config", {}).get("meta", {}).get("metrics", {}) for c in model["columns"]]
        for group in groups:
            for metric, definition in group.items():
                assert f"{name}_{metric}" not in found
                found[f"{name}_{metric}"] = definition
    return found


def dimensions() -> set[str]:
    names = set()
    for name, model in models().items():
        for column in model["columns"]:
            dimension = column.get("config", {}).get("meta", {}).get("dimension", {})
            names.add(f"{name}_{column['name']}")
            for interval in dimension.get("time_intervals", []):
                names.add(f"{name}_{column['name']}_{interval.lower()}")
    return names


class TestDefinitions:
    def test_every_metric_says_what_kind_of_evidence_it_is(self):
        assert len(metrics()) > 15
        for name, metric in metrics().items():
            assert metric["description"].startswith(("Activity. ", "Association. ")), name

    def test_documented_columns_are_the_approved_ones(self):
        documented = {n: [c["name"] for c in m["columns"]] for n, m in models().items()}
        assert documented == {name: columns.split() for name, columns in APPROVED.items()}

    def test_charts_use_fields_that_exist(self):
        known = set(metrics()) | dimensions()
        charts = {
            c["slug"]: c
            for c in map(_load, sorted((_LIGHTDASH / "content" / "charts").glob("*.yml")))
        }
        assert charts
        for slug, chart in charts.items():
            query = chart["metricQuery"]
            for field in query["dimensions"] + query["metrics"]:
                assert field in known, f"{slug}: {field}"
        used = set()
        for path in (_LIGHTDASH / "content" / "dashboards").glob("*.yml"):
            dashboard = _load(path)
            assert "synthetic data" in dashboard["name"], path.name
            used |= {
                t["properties"]["chartSlug"]
                for t in dashboard["tiles"]
                if t["type"] == "saved_chart"
            }
        assert used == set(charts)


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def query(url: str, sql: str, **login: str) -> list[tuple]:
    connection = psycopg2.connect(url, **login)
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchall() if cursor.description else []
    finally:
        connection.close()


class Built:
    """Two tenants with history. Analytics is on for the first one."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.tenants = []
        for name in ("one", "two"):
            row = create_tenant(url, f"an-{name}-{uuid.uuid4().hex[:6]}", name)
            self.tenants.append(Tenant(str(row["id"]), row["slug"], row["schema_name"]))
        self.tenant, self.other = self.tenants
        self.layer = layer_name(self.tenant.schema_name)
        self.role = role_name(self.tenant.schema_name)

    def build(self, tenant: Tenant) -> None:
        jobs.run_dbt(tenant, "build", "--select", "+tag:lightdash")

    def as_lightdash(self, sql: str) -> list[tuple]:
        return query(self.url, sql, user=self.role, password=self.password)


@pytest.fixture(scope="module")
def built(postgres_url, tmp_path_factory):
    if _DBT is None or not (_PROJECT / "dbt_packages").exists():
        pytest.skip("needs dbt and 'dbt deps'")
    folder = tmp_path_factory.mktemp("dbt")
    shutil.copy(_PROJECT / "profiles.yml.example", folder / "profiles.yml")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATABASE_URL", postgres_url)
        patch.setenv("DBT_PROFILES_DIR", str(folder))
        patch.setenv("DBT_EXECUTABLE", str(_DBT))
        patch.setitem(os.environ, "PYTHONUTF8", "1")
        patch.setattr(jobs.tempfile, "gettempdir", lambda: str(folder))
        for name in ("intent", "churn"):
            train_small_model(name, folder, patch)
        get_storage_settings.cache_clear()
        result = Built(postgres_url)
        # Midday, so the last day has scores and contacts at any hour of the real day
        end = datetime.combine(datetime.now(UTC).date() - timedelta(days=1), time(12), UTC)
        # The first tenant has access before its first run, and the second has none
        result.password = create_access(postgres_url, result.tenant.schema_name)
        asyncio.run(seed_demo(postgres_url, result.tenant.slug, 8, 45, 7, end))
        asyncio.run(seed_demo(postgres_url, result.other.slug, 2, 3, 8, end))
        for tenant in result.tenants:
            result.build(tenant)
        yield result
    get_storage_settings.cache_clear()


def train_small_model(name: str, folder: Path, patch: pytest.MonkeyPatch) -> None:
    from scoring.churn.train import train as churn
    from scoring.intent.train import train as intent

    path = str(folder / f"{name}.json")
    {"intent": intent, "churn": churn}[name](500, 0, path)
    patch.setenv(f"{name.upper()}_MODEL_PATH", path)


class TestAccess:
    def test_reads_only_the_analytics_layer_of_its_tenant(self, built):
        # From the catalogue, so a schema that is added later is covered too
        relations = query(
            built.url,
            f"""
            SELECT n.nspname, c.relname,
                   has_schema_privilege('{built.role}', n.oid, 'USAGE')
                       AND has_any_column_privilege('{built.role}', c.oid, 'SELECT')
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'v', 'm', 'p', 'f')
              AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
            """,
        )
        readable = {(schema, name) for schema, name, can_read in relations if can_read}
        assert readable == {(built.layer, name) for name in APPROVED}
        schemas = {schema for schema, _, _ in relations}
        assert {layer_name(built.other.schema_name), built.other.schema_name, "public"} <= schemas

    @pytest.mark.parametrize("schema", ["own", "other", "other_layer"])
    def test_a_query_outside_the_layer_is_refused(self, built, schema):
        table = {
            "own": f"{built.tenant.schema_name}.accounts",
            "other": f"{built.other.schema_name}.accounts",
            "other_layer": f"{layer_name(built.other.schema_name)}.rpt_account",
        }[schema]
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            built.as_lightdash(f"SELECT * FROM {table}")

    def test_is_not_a_member_of_any_role(self, built):
        [(member_of,)] = query(
            built.url,
            f"SELECT COUNT(*) FROM pg_auth_members WHERE member = '{built.role}'::regrole",
        )
        assert member_of == 0

    @pytest.mark.parametrize(
        "statement",
        [
            "INSERT INTO rpt_pause SELECT * FROM rpt_pause",
            "UPDATE rpt_account SET domain = 'x'",
            "DELETE FROM rpt_account",
            "DROP TABLE rpt_account",
            "CREATE TABLE mine (id int)",
            "CREATE TABLE public.mine (id int)",
            "CREATE SCHEMA mine",
        ],
    )
    def test_cannot_write_even_if_it_leaves_the_read_only_mode(self, built, statement):
        with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
            built.as_lightdash(statement)
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            built.as_lightdash(f"SET TRANSACTION READ WRITE; {statement}")

    def test_has_limits(self, built):
        assert built.as_lightdash("SHOW statement_timeout") == [("30s",)]
        [(limit,)] = query(
            built.url, f"SELECT rolconnlimit FROM pg_roles WHERE rolname = '{built.role}'"
        )
        assert limit == 5

    def test_still_reads_after_dbt_replaces_the_tables(self, built):
        before = query(built.url, f"SELECT '{built.layer}.rpt_account'::regclass::oid")
        built.build(built.tenant)
        assert query(built.url, f"SELECT '{built.layer}.rpt_account'::regclass::oid") != before
        assert built.as_lightdash("SELECT COUNT(*) FROM rpt_account") == [(8,)]

    def test_unknown_tenant_gets_no_role(self, built):
        with pytest.raises(AnalyticsError):
            create_access(built.url, "tenant_nobody")
        with pytest.raises(AnalyticsError):
            rotate_password(built.url, built.other.schema_name)

    def test_access_can_be_changed_and_removed(self, built):
        schema, role = built.other.schema_name, role_name(built.other.schema_name)
        first = create_access(built.url, schema)
        hashed = f"SELECT rolpassword FROM pg_authid WHERE rolname = '{role}'"
        before = query(built.url, hashed)
        assert before[0][0].startswith("SCRAM-SHA-256$")
        assert rotate_password(built.url, schema) != first
        assert query(built.url, hashed) != before
        assert remove_access(built.url, schema)
        assert not remove_access(built.url, schema)
        assert query(built.url, hashed) == []
        # The tables stay, and the other tenant is not affected
        layer = layer_name(schema)
        assert query(built.url, f"SELECT COUNT(*) FROM {layer}.rpt_account") == [(2,)]
        assert built.as_lightdash("SELECT COUNT(*) FROM rpt_account") == [(8,)]


class TestContent:
    def test_only_approved_columns_exist(self, built):
        columns: dict[str, list[str]] = {}
        for table, column, kind in query(
            built.url,
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            f"WHERE table_schema = '{built.layer}' ORDER BY table_name, ordinal_position",
        ):
            assert "json" not in kind
            columns.setdefault(table, []).append(column)
        assert columns == {name: text.split() for name, text in APPROVED.items()}

    def test_no_row_names_a_person(self, built):
        people = query(built.url, f"SELECT email FROM {built.tenant.schema_name}.committee_members")
        assert len(people) > 10
        secrets = {email for (email,) in people} | {"demo.person", "demo sequences", "demo agent"}
        secrets |= {name.lower() for first, last, _ in _PEOPLE for name in (first, last)}
        for table in APPROVED:
            rows = query(built.url, f"SELECT lower(t::text) FROM {built.layer}.{table} t")
            assert rows, table
            text = "\n".join(row for (row,) in rows)
            assert not [s for s in secrets if s in text], table

    async def test_counts_equal_the_value_ledger(self, built):
        start = datetime.combine(date.today().replace(day=1), time(0), UTC) - timedelta(days=62)
        start, end = start.replace(day=1), datetime.now(UTC)
        names = (
            "contacts", "recommendations", "accepted", "rejected", "pauses", "held_back",
            "over_limit_allowed", "overrides", "opt_outs",
            "followed", "followed_replied",
        )  # fmt: skip
        pool = await create_pool(built.url, min_size=0, max_size=1)
        try:
            async with TenantDatabase(pool, built.tenant).acquire() as conn:
                ledger = await count_figures(conn, names, start, end)
        finally:
            await pool.close()

        def count(table: str, condition: str = "TRUE", what: str = "COUNT(*)") -> int:
            [(number,)] = built.as_lightdash(f"SELECT {what} FROM {table} WHERE {condition}")
            return int(number)

        followed = "response = 'ACCEPTED'"
        assert ledger == {
            "contacts": count("rpt_contact_daily", "direction = 'OUTBOUND'", "SUM(contacts)"),
            "recommendations": count("rpt_recommendation"),
            "accepted": count("rpt_recommendation", "response IN ('ACCEPTED', 'CHANGED')"),
            "rejected": count("rpt_recommendation", "response = 'REJECTED'"),
            "pauses": count("rpt_pause"),
            "held_back": count("rpt_governor_request", "is_held_back"),
            "over_limit_allowed": count("rpt_governor_request", "is_over_limit_allowed"),
            "overrides": count("rpt_governor_request", "operation = 'OVERRIDE'"),
            "opt_outs": count("rpt_contact_daily", what="SUM(opt_outs)"),
            "followed": count("rpt_recommendation", f"{followed} AND has_result_30d"),
            "followed_replied": count("rpt_recommendation", f"{followed} AND replied_30d"),
        }
        assert all(ledger.values()), ledger

    def test_deleted_account_disappears_on_the_next_run(self, built):
        [(account,)] = query(
            built.url, f"SELECT entity_id FROM {built.tenant.schema_name}.account_cooldowns LIMIT 1"
        )
        query(built.url, f"DELETE FROM {built.tenant.schema_name}.accounts WHERE id = '{account}'")
        built.build(built.tenant)
        for table in APPROVED:
            rows = query(
                built.url, f"SELECT 1 FROM {built.layer}.{table} WHERE account_id = '{account}'"
            )
            assert not rows, table

    def test_a_tenant_with_data_is_never_filled_again(self, built):
        with pytest.raises(SystemExit, match="already has data"):
            asyncio.run(seed_demo(built.url, built.tenant.slug, 2, 3, 1, datetime.now(UTC)))
