"""Airflow DAG: dag_intent_score_refresh

Every 4 hours: computes the intent score and churn probability of every active
account. A missing model file fails the task.

Each tenant is a separate mapped task, so one tenant's failure does not stop the
others (ADR 0008). The code with the tests is in
``pipelines/transforms/intent.py``.

Environment variables: DATABASE_URL, REDIS_URL, INTENT_MODEL_PATH, CHURN_MODEL_PATH.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.decorators import dag, task


@dag(
    dag_id="dag_intent_score_refresh",
    description="Intent and churn score refresh per tenant",
    schedule="0 */4 * * *",
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "harmoni-ml",
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(minutes=30),
    },
    tags=["scoring", "intent", "churn"],
)
def intent_score_refresh() -> None:
    """One mapped task per active tenant."""

    @task
    def active_tenants() -> list[str]:
        """Return the tenant slugs."""
        from pipelines.jobs import list_tenants

        return list_tenants()

    @task(map_index_template="{{ tenant_slug }}")
    def refresh_scores(tenant_slug: str, **context: Any) -> dict[str, int]:
        """Run the job for one tenant."""
        from airflow.operators.python import get_current_context

        from pipelines.jobs import run_job

        get_current_context()["tenant_slug"] = tenant_slug
        # The end of the interval is the same on a retry, so no row is added twice
        return run_job("intent", tenant_slug, context.get("data_interval_end"))

    refresh_scores.expand(tenant_slug=active_tenants())


intent_score_refresh()
