"""Airflow DAG: dag_fatigue_score_refresh

Every 30 minutes: computes the Account Fatigue Score of every active account and
starts a pause when an account reaches HIGH or CRITICAL.

Each tenant is a separate mapped task, so one tenant's failure does not stop the
others (ADR 0008). The code with the tests is in
``pipelines/transforms/fatigue.py``.

Environment variables: DATABASE_URL, REDIS_URL.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.decorators import dag, task


@dag(
    dag_id="dag_fatigue_score_refresh",
    description="Account Fatigue Score refresh per tenant",
    schedule="*/30 * * * *",
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "harmoni-scoring",
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(minutes=20),
    },
    tags=["scoring", "fatigue"],
)
def fatigue_score_refresh() -> None:
    """One mapped task per active tenant."""

    @task
    def active_tenants() -> list[str]:
        """Return the tenant slugs."""
        from pipelines.jobs import list_tenants

        return list_tenants()

    @task(map_index_template="{{ tenant_slug }}")
    def refresh_fatigue(tenant_slug: str, **context: Any) -> dict[str, int]:
        """Run the job for one tenant."""
        from airflow.operators.python import get_current_context

        from pipelines.jobs import run_job

        get_current_context()["tenant_slug"] = tenant_slug
        # The end of the interval is the same on a retry, so no row is added twice
        return run_job("fatigue", tenant_slug, context.get("data_interval_end"))

    refresh_fatigue.expand(tenant_slug=active_tenants())


fatigue_score_refresh()
