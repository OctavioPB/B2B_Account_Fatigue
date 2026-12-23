"""Airflow DAG: dag_model_learning

Every Sunday: trains the models of each tenant on its own history and tests them on
later data. A new version is not used until a person activates it (ADR 0011).

Each tenant is a separate mapped task, so one tenant's failure does not stop the
others (ADR 0008). The code with the tests is in
``pipelines/transforms/learning.py``.

Environment variables: DATABASE_URL, REDIS_URL, INTENT_MODEL_PATH, CHURN_MODEL_PATH.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.decorators import dag, task


@dag(
    dag_id="dag_model_learning",
    description="Train and test models per tenant",
    schedule="0 3 * * 0",
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "harmoni-ml",
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(hours=2),
    },
    tags=["scoring", "learning"],
)
def model_learning() -> None:
    """One mapped task per active tenant."""

    @task
    def active_tenants() -> list[str]:
        """Return the tenant slugs."""
        from pipelines.jobs import list_tenants

        return list_tenants()

    @task(map_index_template="{{ tenant_slug }}")
    def learn(tenant_slug: str, **context: Any) -> dict[str, int]:
        """Run the job for one tenant."""
        from airflow.operators.python import get_current_context

        from pipelines.jobs import run_job

        get_current_context()["tenant_slug"] = tenant_slug
        # The end of the interval is the same on a retry, so no row is added twice
        return run_job("learn", tenant_slug, context.get("data_interval_end"))

    learn.expand(tenant_slug=active_tenants())


model_learning()
