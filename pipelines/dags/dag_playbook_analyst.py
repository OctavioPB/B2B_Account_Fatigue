"""Airflow DAG: dag_playbook_analyst

First day of each month: studies which recommendations people rejected, replays past
decisions with other settings and proposes at most one change for approval.

Each tenant is a separate mapped task, so one tenant's failure does not stop the
others (ADR 0008). The code with the tests is in
``pipelines/transforms/analyst.py``.

Environment variables: DATABASE_URL, REDIS_URL.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.decorators import dag, task


@dag(
    dag_id="dag_playbook_analyst",
    description="Propose playbook changes per tenant",
    schedule="0 5 1 * *",
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "harmoni-platform",
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(hours=2),
    },
    tags=["agents", "playbook"],
)
def playbook_analyst() -> None:
    """One mapped task per active tenant."""

    @task
    def active_tenants() -> list[str]:
        """Return the tenant slugs."""
        from pipelines.jobs import list_tenants

        return list_tenants()

    @task(map_index_template="{{ tenant_slug }}")
    def analyze(tenant_slug: str, **context: Any) -> dict[str, int]:
        """Run the job for one tenant."""
        from airflow.operators.python import get_current_context

        from pipelines.jobs import run_job

        get_current_context()["tenant_slug"] = tenant_slug
        # The end of the interval is the same on a retry, so no row is added twice
        return run_job("analyze", tenant_slug, context.get("data_interval_end"))

    analyze.expand(tenant_slug=active_tenants())


playbook_analyst()
