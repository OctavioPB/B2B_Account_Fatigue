"""Airflow DAG: dag_hourly_account_metrics

Every hour, at minute 15: runs dbt build, which refreshes the staging views, the
SCD Type 2 snapshots, the dimensions and the fact tables, and tests each of them.

Each tenant is a separate mapped task, so one tenant's failure does not stop the
others (ADR 0008). The code with the tests is in
``pipelines/dbt``.

Environment variables: DATABASE_URL, REDIS_URL, DBT_PROFILES_DIR, DBT_EXECUTABLE.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.decorators import dag, task


@dag(
    dag_id="dag_hourly_account_metrics",
    description="dbt snapshots, dimensions and facts per tenant",
    schedule="15 * * * *",
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "data-engineering",
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(minutes=45),
    },
    tags=["dbt", "data-warehouse"],
)
def hourly_account_metrics() -> None:
    """One mapped task per active tenant."""

    @task
    def active_tenants() -> list[str]:
        """Return the tenant slugs."""
        from pipelines.jobs import list_tenants

        return list_tenants()

    @task(map_index_template="{{ tenant_slug }}")
    def build_models(tenant_slug: str, **context: Any) -> dict[str, int]:
        """Run the job for one tenant."""
        from airflow.operators.python import get_current_context

        from pipelines.jobs import run_job

        get_current_context()["tenant_slug"] = tenant_slug
        # The end of the interval is the same on a retry, so no row is added twice
        return run_job("dbt", tenant_slug, context.get("data_interval_end"))

    build_models.expand(tenant_slug=active_tenants())


hourly_account_metrics()
