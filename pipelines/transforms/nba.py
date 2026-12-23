"""Decision job: latest scores to one Next Best Action per account."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from orchestrator.decision_log import (
    decision_inputs,
    record_decisions,
    record_expirations,
    rule_id,
)
from orchestrator.experiments import trial
from orchestrator.experiments.selection import ActionTest, select, to_log
from orchestrator.models import NextBestAction
from orchestrator.repository import persist_actions, select_actions_to_insert
from orchestrator.rules.engine import NBAOrchestrator
from pipelines.transforms.accounts import AccountRow, CoverageError, fetch_active_accounts
from pipelines.transforms.pauses import restore_pauses
from scoring.fatigue.cooldown import ActionCooldownEngine
from scoring.models import (
    AccountFatigueScore,
    ChurnPrediction,
    ChurnRiskLevel,
    FatigueComponent,
    FatigueSeverity,
    IntentScore,
)
from scoring.playbook import load_playbook
from storage.tenancy import TenantDatabase

logger = logging.getLogger(__name__)

# An older score no longer describes the account, so it is treated as unknown.
MAX_SCORE_AGE = timedelta(hours=24)


async def run_nba(
    db: TenantDatabase,
    redis_client: Any,
    as_of: datetime | None = None,
    with_variation: bool = False,
) -> list[NextBestAction]:
    """Decide and store the action of every active account.

    Args:
        db: The tenant's database.
        redis_client: Synchronous Redis client for the pause locks. A failed read
            stops the job, because "unknown" must not become "no pause".
        as_of: Time of the run.
        with_variation: Allow the tenant's controlled variation and tests.

    Returns:
        The new actions. Accounts that keep their current action are not included.
    """
    as_of = as_of or datetime.now(UTC)
    async with db.transaction() as conn:
        current = await load_playbook(conn)
        rules = NBAOrchestrator(current)
        cooldowns = ActionCooldownEngine(
            redis_client, db.tenant.schema_name, current.playbook.pause_seconds
        )
        accounts = await fetch_active_accounts(conn)
        await restore_pauses(conn, cooldowns, as_of)
        fatigue, intent, churn = await latest_scores(conn, accounts, as_of)
        pauses = {a.account_id: cooldowns.read_account_cooldown(a.account_id) for a in accounts}
        decisions = [
            rules.decide(
                a.account_id,
                a.domain,
                fatigue.get(a.account_id),
                intent.get(a.account_id),
                churn.get(a.account_id),
                as_of=as_of,
                cooldown=pauses[a.account_id],
            )
            for a in accounts
        ]
        existing = {
            r["account_id"]: dict(r)
            for r in await conn.fetch(
                """
                SELECT DISTINCT ON (n.account_id) n.account_id::text AS account_id,
                       n.action_type::text AS action_type, n.is_active, n.expires_at,
                       d.eligible_actions[1] AS rule_choice
                FROM next_best_actions n LEFT JOIN nba_decisions d ON d.action_id = n.id
                WHERE n.is_active AND n.expires_at > $1
                ORDER BY n.account_id, n.created_at DESC
                """,
                as_of,
            )
        }
        test = await trial.current_test(conn) if with_variation else None
        share = current.playbook.variation_share if with_variation else 0.0
        proposed = [_with_variation(d, fatigue.get(d.account_id), share, test) for d in decisions]
        selected = select_actions_to_insert(proposed, existing)
        await persist_actions(conn, selected)
        inputs = {
            key: decision_inputs(fatigue.get(key), intent.get(key), churn.get(key), pause)
            for key, pause in pauses.items()
        }
        await record_decisions(conn, selected, inputs)
        if test:
            tested = [
                s["account_id"]
                for s in selected
                if s.get("selection", {}).get("policy") == test.policy
            ]
            await trial.record_groups(conn, test, tested)
        await record_expirations(conn, as_of)
        covered = await conn.fetchval(
            """
            SELECT COUNT(DISTINCT n.account_id)
            FROM next_best_actions n JOIN accounts a ON a.id = n.account_id AND a.is_active
            WHERE n.is_active AND n.expires_at > $1
            """,
            as_of,
        )
        if covered < len(accounts):
            raise CoverageError(f"{len(accounts) - covered} active accounts have no action")
    logger.info(
        "tenant=%s decisions: %d accounts, %d new actions",
        db.tenant.slug,
        len(accounts),
        len(selected),
    )
    return [NextBestAction.from_dict(s) for s in selected]


def _with_variation(
    decision: NextBestAction,
    fatigue: AccountFatigueScore | None,
    share: float,
    test: ActionTest | None,
) -> dict[str, Any]:
    """Return a decision in stored form, after the controlled choice between actions."""
    selection = select(decision.action_type, decision.account_id, fatigue, share, test)
    if selection is None:
        return decision.to_dict()
    rule, reason = decision.action_type, rule_id(decision)
    if selection.action != rule:
        decision = replace(
            decision,
            action_type=selection.action,
            rationale=f"{decision.rationale} The rules suggest {rule.value}. "
            f"A controlled comparison chose {selection.action.value}, which is acceptable too.",
        )
    return {
        **decision.to_dict(),
        "rule_choice": rule.value,
        "selection": to_log(selection, reason),
    }


async def latest_scores(
    conn: Any, accounts: list[AccountRow], as_of: datetime
) -> tuple[dict[str, AccountFatigueScore], dict[str, IntentScore], dict[str, ChurnPrediction]]:
    """Return the scores of each account that are recent enough to decide on."""
    ids = [a.account_id for a in accounts]
    oldest = as_of - MAX_SCORE_AGE
    fatigue = {
        r["account_id"]: AccountFatigueScore(
            r["account_id"],
            r["account_domain"],
            float(r["score"]),
            FatigueSeverity(r["severity"]),
            components=[
                FatigueComponent(c["name"], c["score"], c["weight"])
                for c in json.loads(r["components"])
            ],
            computed_at=r["computed_at"],
            account_segment=r["account_segment"] or "DEFAULT",
        )
        for r in await conn.fetch(
            """
            SELECT DISTINCT ON (account_id) account_id::text AS account_id, account_domain,
                   score, severity::text AS severity, components::text AS components,
                   account_segment, computed_at
            FROM account_fatigue_scores
            WHERE account_id = ANY($1::uuid[]) AND computed_at BETWEEN $2 AND $3
            ORDER BY account_id, computed_at DESC
            """,
            ids,
            oldest,
            as_of,
        )
    }
    intent: dict[str, IntentScore] = {}
    churn: dict[str, ChurnPrediction] = {}
    for r in await conn.fetch(
        """
        SELECT DISTINCT ON (account_id, score_type) account_id::text AS account_id,
               account_domain, score_type::text AS score_type, score, confidence,
               risk_level::text AS risk_level, model_version,
               computed_at
        FROM account_scores
        WHERE account_id = ANY($1::uuid[]) AND computed_at BETWEEN $2 AND $3
        ORDER BY account_id, score_type, computed_at DESC
        """,
        ids,
        oldest,
        as_of,
    ):
        key, score = r["account_id"], float(r["score"])
        if r["score_type"] == "INTENT":
            confidence = float(r["confidence"] or 0)
            intent[key] = IntentScore(
                key,
                r["account_domain"],
                score,
                confidence,
                model_version=r["model_version"],
                computed_at=r["computed_at"],
            )
        else:
            churn[key] = ChurnPrediction(
                key,
                r["account_domain"],
                score,
                ChurnRiskLevel(r["risk_level"]),
                model_version=r["model_version"],
                computed_at=r["computed_at"],
            )
    return fatigue, intent, churn
