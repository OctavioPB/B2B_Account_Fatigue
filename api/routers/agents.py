"""Agent workflows (ADR 0010) and approvals (ADR 0014).

Endpoints:
  GET  /v1/agents/settings               — switch, budget and cost of this month
  PUT  /v1/agents/settings
  GET  /v1/accounts/{domain}/brief       — latest brief with its evidence
  POST /v1/accounts/{domain}/brief       — request a new one
  GET, POST /v1/accounts/{domain}/agents/{workflow} — the other workflows of an account
  GET, POST /v1/agents/data-quality      — check of the data sources
  POST /v1/agents/runs/{id}/feedback     — was the result useful
  POST /v1/agents/runs/{id}/conclusion   — what a deal review meeting decided
  GET  /v1/agents/proposals              — approval inbox, or its history
  PUT  /v1/agents/proposals/{id}         — edit before the approval
  POST /v1/agents/proposals/{id}/approve, /reject, /sent, /withdraw
  GET, POST /v1/agents/content           — text that the company approved for customers
  DELETE /v1/agents/content/{id}
"""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status

from agents import brief, data_quality, records, runs
from agents.proposals import MAX_LEVEL, Kind
from agents.workflows import WORKFLOWS, start
from api.config import Settings, get_settings
from api.db.accounts import AccountReader
from api.exceptions import AccountNotFoundError, FeatureDisabledError
from api.middleware.auth import TenantContext, get_current_tenant, get_tenant_db, require_role
from api.models.schemas import (
    AccountWorkflow,
    AgentFeedbackRequest,
    AgentSettingsRequest,
    AgentSettingsResponse,
    ApprovalResponse,
    BriefResponse,
    ConclusionRequest,
    ContentRequest,
    ContentResponse,
    ProposalEdit,
    ProposalHash,
    ProposalRejection,
    ProposalResponse,
    WorkflowRequest,
    WorkflowResponse,
)
from governor.service import GovernorError
from ingestion.hubspot.connections import ConnectionStore
from orchestrator import approvals
from storage.crypto import SecretBox
from storage.tenancy import TenantDatabase
from storage.users import role_allows


def _enabled(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not settings.feature_agent_workflows:
        raise FeatureDisabledError("Agent workflows are not enabled")


router = APIRouter(prefix="/v1", tags=["agents"], dependencies=[Depends(_enabled)])

_Db = Annotated[TenantDatabase, Depends(get_tenant_db)]
_Tenant = Annotated[TenantContext, Depends(get_current_tenant)]
_Admin = Annotated[TenantContext, Depends(require_role("admin"))]
_Seller = Annotated[TenantContext, Depends(require_role("seller"))]
_RevOps = Annotated[TenantContext, Depends(require_role("revops"))]


async def _account_id(domain: str, db: _Db) -> str:
    profile = await AccountReader(db).profile(domain)
    if profile is None:
        raise AccountNotFoundError(domain)
    return str(profile["id"])


_AccountId = Annotated[str, Depends(_account_id)]


@router.get("/agents/settings", response_model=AgentSettingsResponse)
async def get_agent_settings(db: _Db, _: _Tenant) -> dict[str, Any]:
    """Return the switch, the levels, the budget and what was spent this month."""
    async with db.acquire() as conn:
        return {
            **await records.load_settings(conn),
            "feedback": await runs.feedback_summary(conn),
            "max_levels": {k.value: v for k, v in MAX_LEVEL.items()},
        }


@router.put("/agents/settings", status_code=status.HTTP_204_NO_CONTENT)
async def put_agent_settings(body: AgentSettingsRequest, db: _Db, tenant: _Admin) -> None:
    """Turn agents on or off, and set the budget and the levels. Off stops waiting runs."""
    try:
        async with db.transaction() as conn:
            await runs.save_settings(
                conn,
                body.is_enabled,
                body.monthly_budget_usd,
                tenant.actor,
                {k.value: v for k, v in body.levels.items()},
                body.auto_deal_review,
            )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc


async def _start(
    db: TenantDatabase,
    workflow: str,
    account_id: str | None,
    actor: str,
    values: dict[str, Any] | None = None,
) -> dict[str, str]:
    try:
        async with db.transaction() as conn:
            return {"run_id": await start(conn, workflow, account_id, actor, values)}
    except runs.RunError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


async def _latest(
    db: TenantDatabase, workflow: str, account_id: str | None, user_id: str | None
) -> dict[str, Any]:
    """Return the latest finished run, and the state of the latest request."""
    async with db.acquire() as conn:
        settings = await records.load_settings(conn)
        latest = await conn.fetchrow(
            "SELECT state, error_code FROM agent_runs WHERE workflow = $2 "
            "AND account_id IS NOT DISTINCT FROM $1::uuid ORDER BY created_at DESC LIMIT 1",
            account_id,
            workflow,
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
                           AND t.ingested_at > r.finished_at) AS has_newer_activity,
                   (SELECT jsonb_build_object('decision', decision, 'cause', cause,
                           'loss_reason', loss_reason, 'actor', actor, 'created_at', created_at)
                    FROM deal_review_conclusions WHERE run_id = r.id
                    ORDER BY created_at DESC LIMIT 1)::text AS conclusion
            FROM agent_runs r
            WHERE r.account_id IS NOT DISTINCT FROM $1::uuid AND r.workflow = $2
              AND r.state = 'completed'
            ORDER BY r.created_at DESC LIMIT 1
            """,
            account_id,
            workflow,
            user_id,
        )
    needs = WORKFLOWS[workflow].needs
    result: dict[str, Any] = {
        "is_enabled": settings["is_enabled"] and (not needs or settings["levels"][needs.value] > 0),
        "state": latest and latest["state"],
        "error_code": latest and latest["error_code"],
        "run_id": None,
        "created_at": None,
        "cost_usd": None,
        "model": None,
        "output": None,
        "evidence": [],
        "has_newer_activity": False,
        "my_feedback": None,
        "conclusion": None,
    }
    if done:
        result |= dict(done)
        result["output"] = json.loads(done["output"] or "{}") or None
        result["evidence"] = json.loads(done["evidence"])["items"] if done["evidence"] else []
        result["conclusion"] = json.loads(done["conclusion"]) if done["conclusion"] else None
    return result


@router.post("/accounts/{domain}/brief", status_code=status.HTTP_202_ACCEPTED)
async def request_brief(account_id: _AccountId, db: _Db, tenant: _Seller) -> dict[str, str]:
    """Request a brief. A request that is already waiting is returned again."""
    return await _start(db, brief.WORKFLOW, account_id, tenant.actor)


@router.get("/accounts/{domain}/brief", response_model=BriefResponse)
async def get_brief(account_id: _AccountId, db: _Db, tenant: _Tenant) -> dict[str, Any]:
    """Return the latest finished brief. ``state`` belongs to the latest request."""
    result = await _latest(db, brief.WORKFLOW, account_id, tenant.user_id)
    return {**result, "brief": result["output"]}


@router.post("/accounts/{domain}/agents/{workflow}", status_code=status.HTTP_202_ACCEPTED)
async def request_workflow(
    workflow: AccountWorkflow,
    account_id: _AccountId,
    db: _Db,
    tenant: _Seller,
    body: WorkflowRequest | None = None,
) -> dict[str, str]:
    """Request a workflow for an account."""
    values = body.model_dump(mode="json", exclude_none=True) if body else None
    return await _start(db, workflow.workflow, account_id, tenant.actor, values)


@router.get("/accounts/{domain}/agents/{workflow}", response_model=WorkflowResponse)
async def get_workflow(
    workflow: AccountWorkflow, account_id: _AccountId, db: _Db, tenant: _Tenant
) -> dict[str, Any]:
    """Return the latest finished result of a workflow, and the state of a newer request."""
    return await _latest(db, workflow.workflow, account_id, tenant.user_id)


@router.post("/agents/data-quality", status_code=status.HTTP_202_ACCEPTED)
async def request_data_check(db: _Db, tenant: _Admin) -> dict[str, str]:
    """Check the data sources now. It also runs once a day."""
    return await _start(db, data_quality.WORKFLOW, None, tenant.actor)


@router.get("/agents/data-quality", response_model=WorkflowResponse)
async def get_data_check(db: _Db, tenant: _Tenant) -> dict[str, Any]:
    """Return the latest check of the data sources."""
    return await _latest(db, data_quality.WORKFLOW, None, tenant.user_id)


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


# ----------------------------------------------------------------------
# Approvals
# ----------------------------------------------------------------------


def _person(tenant: _Seller) -> approvals.Person:
    if tenant.user_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a person can decide")
    return approvals.Person(tenant.user_id, tenant.actor)


_Person = Annotated[approvals.Person, Depends(_person)]


def _refused(exc: approvals.ApprovalError) -> HTTPException:
    if isinstance(exc, approvals.UnknownProposalError):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    text = str(exc)
    if isinstance(exc, approvals.BlockedByGovernorError) and exc.retry_at:
        text += f". Possible again from {exc.retry_at:%Y-%m-%d %H:%M} UTC"
    return HTTPException(status.HTTP_409_CONFLICT, text)


@router.get("/agents/proposals", response_model=list[ProposalResponse])
async def get_proposals(db: _Db, tenant: _Tenant, history: bool = False) -> list[dict[str, Any]]:
    """Return what waits for a decision, or the latest 200 proposals."""
    async with db.acquire() as conn:
        proposals = await approvals.inbox(conn, only_waiting=not history)
    for proposal in proposals:
        approved_by = proposal["result"].pop("user_id", None)
        proposal["is_mine"] = approved_by is not None and approved_by == tenant.user_id
    return proposals


@router.put("/agents/proposals/{proposal_id}", response_model=ProposalHash)
async def edit_proposal(
    proposal_id: UUID, body: ProposalEdit, db: _Db, person: _Person
) -> dict[str, str]:
    """Change the text. Returns the fingerprint that an approval needs."""
    try:
        async with db.transaction() as conn:
            digest = await approvals.edit(
                conn, str(proposal_id), body.content_hash, body.changes, person
            )
    except approvals.ApprovalError as exc:
        raise _refused(exc) from exc
    return {"content_hash": digest}


@router.post("/agents/proposals/{proposal_id}/approve", response_model=ApprovalResponse)
async def approve_proposal(
    proposal_id: UUID,
    body: ProposalHash,
    db: _Db,
    person: _Person,
    tenant: _Seller,
    settings: Annotated[Settings, Depends(get_settings)],
    request: Request,
) -> dict[str, Any]:
    """Approve exactly the content with this fingerprint, and carry it out."""
    async with db.acquire() as conn:
        kind = await conn.fetchval("SELECT kind FROM agent_proposals WHERE id = $1", proposal_id)
    if kind == Kind.DATA_FIX.value and not role_allows(tenant.role, "admin"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This needs the admin role")
    if kind == Kind.PLAYBOOK_CHANGE.value and not role_allows(tenant.role, "revops"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This needs the RevOps role")
    if kind == Kind.MESSAGE_DRAFT.value and not settings.feature_governor:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Emails need the Outreach Governor, which is not enabled"
        )
    try:
        result = await approvals.approve(db, str(proposal_id), body.content_hash, person)
    except approvals.ApprovalError as exc:
        raise _refused(exc) from exc
    if kind == Kind.DATA_FIX.value:
        store = ConnectionStore(request.app.state.pool, SecretBox(settings.encryption_key))
        if connection := await store.status(tenant.tenant_id):
            await store.request_sync([connection["external_id"]])
    return result


@router.post("/agents/proposals/{proposal_id}/reject", status_code=status.HTTP_204_NO_CONTENT)
async def reject_proposal(
    proposal_id: UUID, body: ProposalRejection, db: _Db, person: _Person
) -> None:
    """Refuse a proposal with a reason."""
    try:
        async with db.transaction() as conn:
            await approvals.reject(conn, str(proposal_id), body.content_hash, body.reason, person)
    except approvals.ApprovalError as exc:
        raise _refused(exc) from exc


@router.post("/agents/proposals/{proposal_id}/sent", status_code=status.HTTP_204_NO_CONTENT)
async def message_sent(proposal_id: UUID, db: _Db, person: _Person) -> None:
    """Record that the approved email was sent. harmoni does not send it."""
    await _close(db, proposal_id, True, person)


@router.post("/agents/proposals/{proposal_id}/withdraw", status_code=status.HTTP_204_NO_CONTENT)
async def message_withdrawn(proposal_id: UUID, db: _Db, person: _Person) -> None:
    """Record that the approved email was not sent. It then needs a new approval."""
    await _close(db, proposal_id, False, person)


async def _close(
    db: TenantDatabase, proposal_id: UUID, was_sent: bool, person: approvals.Person
) -> None:
    try:
        await approvals.close_message(db, str(proposal_id), was_sent, person)
    except approvals.ApprovalError as exc:
        raise _refused(exc) from exc
    except GovernorError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post("/agents/runs/{run_id}/conclusion", status_code=status.HTTP_204_NO_CONTENT)
async def add_conclusion(run_id: UUID, body: ConclusionRequest, db: _Db, person: _Person) -> None:
    """Record what the meeting decided. The last conclusion counts."""
    try:
        async with db.transaction() as conn:
            await approvals.conclude(
                conn, str(run_id), body.decision, body.cause.value, body.loss_reason, person
            )
    except approvals.ApprovalError as exc:
        raise _refused(exc) from exc


# ----------------------------------------------------------------------
# Approved content
# ----------------------------------------------------------------------


@router.get("/agents/content", response_model=list[ContentResponse])
async def get_content(db: _Db, _: _Tenant) -> list[dict[str, Any]]:
    """Return the text that a Consensus Kit can use."""
    async with db.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, title, body, departments, created_by, created_at FROM approved_content "
            "WHERE is_active ORDER BY created_at DESC"
        )
    return [dict(r) for r in rows]


@router.post("/agents/content", status_code=status.HTTP_201_CREATED)
async def add_content(body: ContentRequest, db: _Db, tenant: _RevOps) -> dict[str, str]:
    """Add text that the company approved for customers."""
    async with db.transaction() as conn:
        content_id = await conn.fetchval(
            "INSERT INTO approved_content (title, body, departments, created_by) "
            "VALUES ($1, $2, $3, $4) RETURNING id::text",
            body.title,
            body.body,
            body.departments,
            tenant.actor,
        )
    return {"id": content_id}


@router.delete("/agents/content/{content_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_content(content_id: UUID, db: _Db, tenant: _RevOps) -> None:
    """Stop using a text. Kits that were already approved do not change."""
    async with db.transaction() as conn:
        found = await conn.fetchval(
            "UPDATE approved_content SET is_active = FALSE WHERE id = $1 AND is_active "
            "RETURNING TRUE",
            content_id,
        )
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Content not found")
