"""Airflow DAG: dag_nba_orchestration

Runs every hour to compute and dispatch the Next Best Action for every active
account using the deterministic NBAOrchestrator rules engine.

Pipeline steps (TaskFlow API):
  1. fetch_active_accounts       — query dim_account for all active accounts
  2. fetch_latest_scores         — load latest intent, churn, and fatigue scores
                                   for each account from their respective tables
  3. compute_nba                 — NBAOrchestrator.decide() for every account
  4. resolve_conflicts           — apply conflict resolution against existing active NBAs
  5. persist_actions             — INSERT new NBAs; deactivate replaced rows and set superseded_by
  6. dispatch_actions            — CompositeDispatcher.dispatch_all() for new/changed actions
  7. validate_coverage           — assert 100% of active accounts have an active NBA;
                                   raise AirflowFailException (Sev-1) on any gap

Feature flag: FEATURE_RL_ORCHESTRATOR must be absent or "false".
The NBAOrchestrator constructor enforces this at instantiation time.

Environment variables:
    DATABASE_URL            — asyncpg-compatible PostgreSQL DSN
    REDIS_URL               — Redis DSN, for reading active cooldown locks
    FEATURE_RL_ORCHESTRATOR — must be unset or "false" in prod/CI
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.decorators import dag, task
from airflow.exceptions import AirflowFailException
from airflow.utils.dates import days_ago

logger = logging.getLogger(__name__)

_DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://harmoni:harmoni@localhost:5432/harmoni")
_REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

_DEFAULT_ARGS: dict[str, Any] = {
    "owner": "harmoni-orchestrator",
    "retries": 1,
    "retry_delay": timedelta(minutes=5),
    "email_on_failure": False,
}


# ---------------------------------------------------------------------------
# DAG definition
# ---------------------------------------------------------------------------


@dag(
    dag_id="dag_nba_orchestration",
    description="Hourly Next Best Action computation and dispatch for all active accounts",
    schedule_interval="@hourly",
    start_date=days_ago(1),
    catchup=False,
    max_active_runs=1,
    default_args=_DEFAULT_ARGS,
    tags=["orchestrator", "nba", "rules-engine"],
)
def nba_orchestration_dag() -> None:

    # ------------------------------------------------------------------
    # Task 1: Fetch active accounts
    # ------------------------------------------------------------------

    @task()
    def fetch_active_accounts() -> list[dict[str, Any]]:
        """Query dim_account for all active (current SCD row) accounts."""
        import asyncio

        import asyncpg

        query = """
            SELECT
                id      AS account_id,
                domain  AS account_domain
            FROM dim_account
            WHERE dbt_valid_to IS NULL
              AND is_active     = TRUE
            ORDER BY domain
        """

        async def _fetch() -> list[dict]:
            conn = await asyncpg.connect(_DATABASE_URL)
            try:
                return [dict(r) for r in await conn.fetch(query)]
            finally:
                await conn.close()

        accounts = asyncio.get_event_loop().run_until_complete(_fetch())
        logger.info("Fetched %d active accounts for NBA orchestration", len(accounts))
        return accounts

    # ------------------------------------------------------------------
    # Task 2: Fetch latest scores for all active accounts
    # ------------------------------------------------------------------

    @task()
    def fetch_latest_scores(accounts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Load the most recent intent, churn, and fatigue scores per account.

        Returns dict keyed by account_id:
            {
              "intent":  {score, confidence, ...},
              "churn":   {churn_probability, risk_level, ...},
              "fatigue": {score, severity, ...},
            }
        """
        import asyncio

        import asyncpg

        if not accounts:
            return {}

        account_ids = [a["account_id"] for a in accounts]

        intent_query = """
            SELECT DISTINCT ON (account_id)
                account_id,
                score           AS intent_score,
                confidence,
                signal_breakdown,
                model_version
            FROM account_scores
            WHERE account_id = ANY($1)
              AND score_type  = 'INTENT'
            ORDER BY account_id, computed_at DESC
        """

        churn_query = """
            SELECT DISTINCT ON (account_id)
                account_id,
                score           AS churn_probability,
                risk_level,
                model_version
            FROM account_scores
            WHERE account_id = ANY($1)
              AND score_type  = 'CHURN'
            ORDER BY account_id, computed_at DESC
        """

        fatigue_query = """
            SELECT DISTINCT ON (account_id)
                account_id,
                score           AS fatigue_score,
                severity,
                account_segment,
                components
            FROM account_fatigue_scores
            WHERE account_id = ANY($1)
            ORDER BY account_id, computed_at DESC
        """

        existing_nba_query = """
            SELECT DISTINCT ON (account_id)
                id              AS nba_id,
                account_id,
                action_type,
                priority,
                is_active,
                expires_at
            FROM next_best_actions
            WHERE account_id  = ANY($1)
              AND is_active    = TRUE
              AND expires_at   > NOW()
            ORDER BY account_id, created_at DESC
        """

        async def _fetch() -> tuple[list, list, list, list]:
            conn = await asyncpg.connect(_DATABASE_URL)
            try:
                intent = [dict(r) for r in await conn.fetch(intent_query, account_ids)]
                churn = [dict(r) for r in await conn.fetch(churn_query, account_ids)]
                fatigue = [dict(r) for r in await conn.fetch(fatigue_query, account_ids)]
                existing = [dict(r) for r in await conn.fetch(existing_nba_query, account_ids)]
                return intent, churn, fatigue, existing
            finally:
                await conn.close()

        intent_rows, churn_rows, fatigue_rows, existing_nba_rows = (
            asyncio.get_event_loop().run_until_complete(_fetch())
        )

        # Index by account_id
        by_account: dict[str, dict] = {a["account_id"]: {} for a in accounts}
        for r in intent_rows:
            by_account.setdefault(r["account_id"], {})["intent"] = dict(r)
        for r in churn_rows:
            by_account.setdefault(r["account_id"], {})["churn"] = dict(r)
        for r in fatigue_rows:
            by_account.setdefault(r["account_id"], {})["fatigue"] = dict(r)
        for r in existing_nba_rows:
            by_account.setdefault(r["account_id"], {})["existing_nba"] = dict(r)

        logger.info(
            "Score coverage: %d/%d intent, %d/%d churn, %d/%d fatigue",
            len(intent_rows),
            len(accounts),
            len(churn_rows),
            len(accounts),
            len(fatigue_rows),
            len(accounts),
        )
        return by_account

    # ------------------------------------------------------------------
    # Task 3: Compute NBA for every account
    # ------------------------------------------------------------------

    @task()
    def compute_nba(
        accounts: list[dict[str, Any]],
        scores_by_account: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Run NBAOrchestrator.decide() for every active account.

        A missing score is passed as None (unknown), never as a safe value.
        A failed Redis read fails the task: "unknown" must not become "no cooldown".
        Returns list of serialised NextBestAction dicts.
        """
        import redis as redis_lib

        from orchestrator.rules.engine import NBAOrchestrator
        from scoring.fatigue.cooldown import ActionCooldownEngine
        from scoring.models import (
            AccountFatigueScore,
            ChurnPrediction,
            ChurnRiskLevel,
            FatigueSeverity,
            IntentScore,
        )

        orchestrator = NBAOrchestrator()
        cooldowns = ActionCooldownEngine(redis_lib.from_url(_REDIS_URL, decode_responses=True))
        results = []

        for acct in accounts:
            acct_id = acct["account_id"]
            domain = acct["account_domain"]
            scores = scores_by_account.get(acct_id, {})

            intent_data = scores.get("intent")
            churn_data = scores.get("churn")
            fatigue_data = scores.get("fatigue")

            intent = (
                IntentScore(
                    account_id=acct_id,
                    account_domain=domain,
                    score=float(intent_data["intent_score"]),
                    confidence=float(intent_data.get("confidence", 0.5)),
                )
                if intent_data
                else None
            )
            churn = (
                ChurnPrediction(
                    account_id=acct_id,
                    account_domain=domain,
                    churn_probability=float(churn_data["churn_probability"]),
                    risk_level=ChurnRiskLevel(churn_data["risk_level"]),
                )
                if churn_data
                else None
            )
            fatigue = (
                AccountFatigueScore(
                    account_id=acct_id,
                    account_domain=domain,
                    score=float(fatigue_data["fatigue_score"]),
                    severity=FatigueSeverity(fatigue_data["severity"]),
                )
                if fatigue_data
                else None
            )

            action = orchestrator.decide(
                acct_id,
                domain,
                fatigue,
                intent,
                churn,
                as_of=datetime.now(UTC),
                cooldown=cooldowns.read_account_cooldown(acct_id),
            )
            results.append(action.to_dict())

        _log_action_summary(results)
        return results

    # ------------------------------------------------------------------
    # Task 4: Resolve conflicts
    # ------------------------------------------------------------------

    @task()
    def resolve_conflicts(
        nba_decisions: list[dict[str, Any]],
        scores_by_account: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Return the new decisions that should replace the existing active NBAs."""
        from orchestrator.repository import select_actions_to_insert

        existing = {
            account_id: scores["existing_nba"]
            for account_id, scores in scores_by_account.items()
            if "existing_nba" in scores
        }
        to_insert = select_actions_to_insert(nba_decisions, existing)
        logger.info(
            "Conflict resolution: %d to insert, %d kept",
            len(to_insert),
            len(nba_decisions) - len(to_insert),
        )
        return to_insert

    # ------------------------------------------------------------------
    # Task 5: Persist actions
    # ------------------------------------------------------------------

    @task()
    def persist_actions(to_insert: list[dict[str, Any]]) -> int:
        """Insert new NBAs and link the ones they replace through superseded_by.

        Returns count of new NBAs inserted.
        """
        import asyncio

        import asyncpg

        from orchestrator.repository import persist_actions as persist

        async def _persist() -> int:
            conn = await asyncpg.connect(_DATABASE_URL)
            try:
                return await persist(conn, to_insert)
            finally:
                await conn.close()

        n = asyncio.get_event_loop().run_until_complete(_persist())
        logger.info("Persisted %d new NBA rows", n)
        return n

    # ------------------------------------------------------------------
    # Task 6: Dispatch actions
    # ------------------------------------------------------------------

    @task()
    def dispatch_actions(to_insert: list[dict[str, Any]]) -> dict[str, int]:
        """Dispatch new NBAs to all registered platforms via CompositeDispatcher.

        Returns summary: {"dispatched": N, "failed": M}
        """
        from orchestrator.actions.dispatcher import (
            CompositeDispatcher,
            HubSpotDispatcher,
            SalesloftDispatcher,
            SlackDispatcher,
        )
        from orchestrator.models import NextBestAction

        dispatcher = CompositeDispatcher(
            [
                HubSpotDispatcher(),
                SalesloftDispatcher(),
                SlackDispatcher(),
            ]
        )

        n_dispatched = 0
        n_failed = 0

        for nba_dict in to_insert:
            action = NextBestAction.from_dict(nba_dict)
            results = dispatcher.dispatch_all(action)
            if all(r.success for r in results):
                n_dispatched += 1
            else:
                n_failed += 1
                logger.warning(
                    "Partial dispatch failure for account=%s action=%s",
                    action.account_domain,
                    action.action_type.value,
                )

        logger.info("Dispatch complete: %d succeeded, %d failed", n_dispatched, n_failed)
        return {"dispatched": n_dispatched, "failed": n_failed}

    # ------------------------------------------------------------------
    # Task 7: Validate coverage
    # ------------------------------------------------------------------

    @task()
    def validate_coverage(
        accounts: list[dict[str, Any]],
        n_inserted: int,
    ) -> None:
        """Assert 100% of active accounts have an active NBA after this run.

        An account that was NOT inserted (conflict resolution kept existing) is
        still covered — we only fail if an account has no active NBA at all.
        """
        import asyncio

        import asyncpg

        account_ids = [a["account_id"] for a in accounts]
        n_active = len(account_ids)

        check_sql = """
            SELECT COUNT(DISTINCT account_id) AS covered
            FROM next_best_actions
            WHERE account_id = ANY($1)
              AND is_active   = TRUE
              AND expires_at  > NOW()
        """

        async def _check() -> int:
            conn = await asyncpg.connect(_DATABASE_URL)
            try:
                row = await conn.fetchrow(check_sql, account_ids)
                return int(row["covered"])
            finally:
                await conn.close()

        n_covered = asyncio.get_event_loop().run_until_complete(_check())

        if n_covered < n_active:
            raise AirflowFailException(
                f"[SEV-1] NBA coverage gap: {n_active - n_covered} active accounts "
                f"have no active NBA (expected {n_active}, covered {n_covered})"
            )
        logger.info(
            "Coverage validation PASSED — %d/%d accounts have active NBAs",
            n_covered,
            n_active,
        )

    # ------------------------------------------------------------------
    # Wire up task dependencies
    # ------------------------------------------------------------------

    active_accounts = fetch_active_accounts()
    scores = fetch_latest_scores(active_accounts)
    nba_decisions = compute_nba(active_accounts, scores)
    to_insert = resolve_conflicts(nba_decisions, scores)
    n_inserted = persist_actions(to_insert)

    dispatch_actions(to_insert)
    validate_coverage(active_accounts, n_inserted)


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _log_action_summary(nba_dicts: list[dict[str, Any]]) -> None:
    counts: dict[str, int] = {}
    for n in nba_dicts:
        counts[n["action_type"]] = counts.get(n["action_type"], 0) + 1
    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    logger.info("NBA action distribution: %s", summary)


# Register with Airflow
dag_instance = nba_orchestration_dag()
