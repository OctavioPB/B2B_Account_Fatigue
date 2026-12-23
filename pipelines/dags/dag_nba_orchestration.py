"""Airflow DAG: dag_nba_orchestration

Every hour, at minute 5: selects the Next Best Action of every active account with
the deterministic rules engine. FEATURE_RL_ORCHESTRATOR must be false.

Each tenant is a separate mapped task, so one tenant's failure does not stop the
others (ADR 0008). The code with the tests is in
``pipelines/transforms/nba.py``.

Environment variables: DATABASE_URL, REDIS_URL.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.decorators import dag, task


@dag(
    dag_id="dag_nba_orchestration",
    description="Next Best Action selection per tenant",
    schedule="5 * * * *",
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "harmoni-orchestrator",
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(minutes=20),
    },
    tags=["orchestration", "nba"],
)
def nba_orchestration() -> None:
    """One mapped task per active tenant."""

    @task
    def active_tenants() -> list[str]:
        """Return the tenant slugs."""
        from pipelines.jobs import list_tenants

        return list_tenants()

    @task(map_index_template="{{ tenant_slug }}")
    def select_actions(tenant_slug: str, **context: Any) -> dict[str, int]:
        """Run the job for one tenant."""
        from airflow.operators.python import get_current_context

        from pipelines.jobs import run_job

        get_current_context()["tenant_slug"] = tenant_slug
        # The end of the interval is the same on a retry, so no row is added twice
        return run_job("nba", tenant_slug, context.get("data_interval_end"))

    select_actions.expand(tenant_slug=active_tenants())


nba_orchestration()
