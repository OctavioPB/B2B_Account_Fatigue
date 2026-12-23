"""Responses to recommendations, and the record behind each one.

Endpoints:
  POST /v1/actions/{id}/events  — shown, accepted, changed, rejected or executed
  GET  /v1/actions/{id}         — inputs, responses and outcomes of an action
"""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from api.middleware.auth import TenantContext, get_current_tenant, get_tenant_db
from api.models.schemas import ActionEventRequest, ActionTraceResponse
from orchestrator.decision_log import ResponseError, UnknownActionError, respond
from storage.tenancy import TenantDatabase
from storage.users import role_allows

router = APIRouter(prefix="/v1/actions", tags=["actions"])

_Db = Annotated[TenantDatabase, Depends(get_tenant_db)]


@router.post("/{action_id}/events", status_code=status.HTTP_204_NO_CONTENT)
async def add_event(
    action_id: UUID,
    body: ActionEventRequest,
    db: _Db,
    tenant: Annotated[TenantContext, Depends(get_current_tenant)],
) -> None:
    """Record what happened with an action. Responses must come from a person."""
    if body.event_type != "SHOWN":
        if not role_allows(tenant.role, "seller"):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This needs the seller role")
        if tenant.user_id is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a person can respond to an action")
    try:
        async with db.transaction() as conn:
            await respond(
                conn,
                str(action_id),
                body.event_type,
                tenant.actor,
                tenant.user_id,
                body.reason,
                body.changed_to,
            )
    except UnknownActionError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ResponseError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.get("/{action_id}", response_model=ActionTraceResponse)
async def get_trace(action_id: UUID, db: _Db) -> dict[str, Any]:
    """Return the full record of an action, from its inputs to its outcomes."""
    async with db.acquire() as conn:
        action = await conn.fetchrow(
            """
            SELECT n.id, n.account_domain, n.action_type::text AS action_type, n.rationale,
                   n.created_at, n.expires_at, n.superseded_by, n.playbook_version, d.policy,
                   d.rule_id, d.inputs::text AS inputs, d.eligible_actions,
                   d.selection_probability
            FROM next_best_actions n LEFT JOIN nba_decisions d ON d.action_id = n.id
            WHERE n.id = $1
            """,
            action_id,
        )
        if action is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Action not found")
        events = await conn.fetch(
            "SELECT event_type, reason, changed_to, actor, created_at FROM nba_events "
            "WHERE action_id = $1 ORDER BY created_at",
            action_id,
        )
        outcomes = await conn.fetch(
            "SELECT * FROM account_outcomes WHERE action_id = $1 ORDER BY horizon_days", action_id
        )
        decisions = await conn.fetch(
            """
            SELECT p.kind, a.version, a.decision, a.reason, a.actor, a.created_at
            FROM agent_runs r JOIN agent_proposals p ON p.run_id = r.id
            JOIN agent_approvals a ON a.proposal_id = p.id
            WHERE r.action_id = $1 ORDER BY a.created_at
            """,
            action_id,
        )
    return {
        **dict(action),
        "agent_decisions": [dict(d) for d in decisions],
        "inputs": json.loads(action["inputs"]) if action["inputs"] else None,
        "events": [dict(e) for e in events],
        "outcomes": [dict(o) for o in outcomes],
    }
