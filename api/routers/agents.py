"""Agent workflows (ADR 0010).

Endpoints:
  GET  /v1/agents/settings               — switch, budget and cost of this month
  PUT  /v1/agents/settings
  GET  /v1/accounts/{domain}/brief       — latest brief with its evidence
  POST /v1/accounts/{domain}/brief       — request a new one
  POST /v1/agents/runs/{id}/feedback     — was the result useful
"""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from agents import brief, runs
from api.config import Settings, get_settings
from api.db.accounts import AccountReader
from api.exceptions import AccountNotFoundError, FeatureDisabledError
from api.middleware.auth import TenantContext, get_current_tenant, get_tenant_db, require_role
from api.models.schemas import (
    AgentFeedbackRequest,
    AgentSettingsRequest,
    AgentSettingsResponse,
    BriefResponse,
)
from storage.tenancy import TenantDatabase


def _enabled(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not settings.feature_agent_workflows:
        raise FeatureDisabledError("Agent workflows are not enabled")


router = APIRouter(prefix="/v1", tags=["agents"], dependencies=[Depends(_enabled)])

_Db = Annotated[TenantDatabase, Depends(get_tenant_db)]
_Tenant = Annotated[TenantContext, Depends(get_current_tenant)]
_Admin = Annotated[TenantContext, Depends(require_role("admin"))]
_Seller = Annotated[TenantContext, Depends(require_role("seller"))]


async def _account_id(domain: str, db: _Db) -> str:
    profile = await AccountReader(db).profile(domain)
    if profile is None:
        raise AccountNotFoundError(domain)
    return str(profile["id"])


_AccountId = Annotated[str, Depends(_account_id)]


@router.get("/agents/settings", response_model=AgentSettingsResponse)
async def get_agent_settings(db: _Db, _: _Tenant) -> dict[str, Any]:
    """Return the switch, the budget and what was spent this month."""
    async with db.acquire() as conn:
        return await runs.load_settings(conn)


@router.put("/agents/settings", status_code=status.HTTP_204_NO_CONTENT)
async def put_agent_settings(body: AgentSettingsRequest, db: _Db, tenant: _Admin) -> None:
    """Turn agents on or off, and set the monthly budget. Off also stops waiting runs."""
    async with db.transaction() as conn:
        await runs.save_settings(conn, body.is_enabled, body.monthly_budget_usd, tenant.actor)


@router.post("/accounts/{domain}/brief", status_code=status.HTTP_202_ACCEPTED)
async def request_brief(account_id: _AccountId, db: _Db, tenant: _Seller) -> dict[str, str]:
    """Request a brief. A request that is already waiting is returned again."""
    try:
        async with db.transaction() as conn:
            run_id = await runs.request_run(
                conn, brief.WORKFLOW, account_id, brief.VERSION, tenant.actor
            )
    except runs.RunError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return {"run_id": run_id}


@router.get("/accounts/{domain}/brief", response_model=BriefResponse)
async def get_brief(account_id: _AccountId, db: _Db, tenant: _Tenant) -> dict[str, Any]:
    """Return the latest finished brief. ``state`` belongs to the latest request."""
    async with db.acquire() as conn:
        settings = await runs.load_settings(conn)
        latest = await conn.fetchrow(
            "SELECT state, error_code FROM agent_runs WHERE account_id = $1::uuid "
            "AND workflow = $2 ORDER BY created_at DESC LIMIT 1",
            account_id,
            brief.WORKFLOW,
        )
        done = await conn.fetchrow(
            """
            SELECT r.id AS run_id, r.created_at, r.output::text AS output,
                   (SELECT output::text FROM agent_steps
                    WHERE run_id = r.id AND name = 'collect' AND state = 'done') AS evidence,
                   (SELECT SUM(cost_usd) FROM agent_steps WHERE run_id = r.id) AS cost_usd,
                   (SELECT model FROM agent_steps WHERE run_id = r.id AND model IS NOT NULL
                    ORDER BY id DESC LIMIT 1) AS model,
                   (SELECT is_useful FROM agent_feedback
                    WHERE run_id = r.id AND user_id = $3::uuid) AS my_feedback,
                   EXISTS (SELECT 1 FROM fct_outreach_touch t WHERE t.account_id = r.account_id
                           AND t.ingested_at > r.finished_at) AS has_newer_activity
            FROM agent_runs r
            WHERE r.account_id = $1::uuid AND r.workflow = $2 AND r.state = 'completed'
            ORDER BY r.created_at DESC LIMIT 1
            """,
            account_id,
            brief.WORKFLOW,
            tenant.user_id,
        )
    result: dict[str, Any] = {
        "is_enabled": settings["is_enabled"],
        "state": latest and latest["state"],
        "error_code": latest and latest["error_code"],
        "run_id": None,
        "created_at": None,
        "cost_usd": None,
        "model": None,
        "brief": None,
        "evidence": [],
        "has_newer_activity": False,
        "my_feedback": None,
    }
    if done and done["output"]:
        result |= dict(done)
        result["brief"] = json.loads(result.pop("output")) or None
        result["evidence"] = json.loads(done["evidence"])["items"] if done["evidence"] else []
    return result


@router.post("/agents/runs/{run_id}/feedback", status_code=status.HTTP_204_NO_CONTENT)
async def add_feedback(run_id: UUID, body: AgentFeedbackRequest, db: _Db, tenant: _Tenant) -> None:
    """Record whether a result was useful. A person's last answer counts."""
    if tenant.user_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a person can give feedback")
    async with db.transaction() as conn:
        stored = await conn.fetchval(
            """
            INSERT INTO agent_feedback (run_id, user_id, actor, is_useful, reason)
            SELECT id, $2::uuid, $3, $4, $5 FROM agent_runs
            WHERE id = $1 AND state NOT IN ('queued', 'running')
            ON CONFLICT (run_id, user_id) DO UPDATE SET is_useful = $4, reason = $5,
                created_at = NOW()
            RETURNING TRUE
            """,
            run_id,
            tenant.user_id,
            tenant.actor,
            body.is_useful,
            None if body.is_useful else body.reason,
        )
    if not stored:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")
