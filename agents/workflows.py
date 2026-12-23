"""The workflows, and when they start without a person."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agents import brief, consensus, coverage, data_quality, deal_review, draft
from agents.proposals import Kind
from agents.records import load_settings
from agents.runs import Run, RunError, request_run
from storage.tenancy import TenantDatabase


@dataclass(frozen=True, slots=True)
class Workflow:
    """How to run a workflow and what it needs."""

    version: str
    execute: Callable[[Run, TenantDatabase], Awaitable[dict[str, Any]]]
    #: The whole result is a proposal of this kind, so level 0 has nothing to show
    needs: Kind | None = None
    #: The recommendation that it belongs to
    action: str | None = None


WORKFLOWS = {
    brief.WORKFLOW: Workflow(brief.VERSION, brief.execute),
    deal_review.WORKFLOW: Workflow(deal_review.VERSION, deal_review.execute, action="DEAL_REVIEW"),
    coverage.WORKFLOW: Workflow(coverage.VERSION, coverage.execute),
    draft.WORKFLOW: Workflow(
        draft.VERSION, draft.execute, needs=Kind.MESSAGE_DRAFT, action="RE_ENGAGE"
    ),
    consensus.WORKFLOW: Workflow(consensus.VERSION, consensus.execute, needs=Kind.CONTENT_KIT),
    data_quality.WORKFLOW: Workflow(data_quality.VERSION, data_quality.execute),
}
_AUTOMATIC = "harmoni"
_CHECK_DATA_EVERY = timedelta(days=1)


async def start(
    conn: Any,
    name: str,
    account_id: str | None,
    actor: str,
    values: dict[str, Any] | None = None,
) -> str:
    """Queue a workflow and connect it to the account's current recommendation.

    Raises:
        RunError: If agents are off, the budget is used, or the level is too low.
    """
    workflow = WORKFLOWS[name]
    if workflow.needs and (await load_settings(conn))["levels"][workflow.needs.value] == 0:
        raise RunError("LEVEL", "An administrator has not allowed this in Settings")
    action_id = None
    if workflow.action:
        action_id = await conn.fetchval(
            "SELECT id::text FROM next_best_actions WHERE account_id = $1::uuid "
            "AND action_type::text = $2 AND is_active AND expires_at > NOW()",
            account_id,
            workflow.action,
        )
    return await request_run(conn, name, account_id, workflow.version, actor, values, action_id)


async def start_automatic(conn: Any, now: datetime) -> None:
    """Queue deal reviews for new recommendations, and the daily data check."""
    settings = await load_settings(conn)
    if not settings["is_enabled"] or settings["spent_usd"] >= settings["monthly_budget_usd"]:
        return
    if settings["auto_deal_review"]:
        # An action gets one automatic review, even if that one failed
        accounts = await conn.fetch(
            """
            SELECT n.account_id::text FROM next_best_actions n
            WHERE n.action_type = 'DEAL_REVIEW' AND n.is_active AND n.expires_at > $1
              AND NOT EXISTS (SELECT 1 FROM agent_runs r
                              WHERE r.action_id = n.id AND r.workflow = $2)
            ORDER BY n.created_at LIMIT 20
            """,
            now,
            deal_review.WORKFLOW,
        )
        for row in accounts:
            await start(conn, deal_review.WORKFLOW, row["account_id"], _AUTOMATIC)
    is_checked = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM agent_runs WHERE workflow = $1 "
        "AND created_at > $2::timestamptz - $3::interval)",
        data_quality.WORKFLOW,
        now,
        _CHECK_DATA_EVERY,
    )
    if not is_checked:
        await start(conn, data_quality.WORKFLOW, None, _AUTOMATIC)
