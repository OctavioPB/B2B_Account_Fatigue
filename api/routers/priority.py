"""Where the team's time changes the most, and tests that show what helps.

Endpoints:
  GET /v1/priority                    — accounts by net value, with every part of the formula
  GET, POST, DELETE /v1/experiments   — controlled test of one action (ADR 0012)
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status

from api.config import Settings, get_settings
from api.exceptions import FeatureDisabledError
from api.middleware.auth import TenantContext, get_tenant_db, require_role
from api.models.schemas import ActionTestRequest, ActionTestResponse, PriorityResponse
from orchestrator.experiments import trial
from pipelines.reports.priority import priority_list
from storage.tenancy import TenantDatabase

router = APIRouter(prefix="/v1", tags=["priority"])


def _enabled(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not settings.feature_exploration:
        raise FeatureDisabledError("Controlled tests are not enabled")


_Db = Annotated[TenantDatabase, Depends(get_tenant_db)]
_Admin = Annotated[TenantContext, Depends(require_role("admin"))]
_tests = APIRouter(prefix="/experiments", dependencies=[Depends(_enabled)])


@router.get("/priority", response_model=PriorityResponse)
async def get_priority(db: _Db) -> dict[str, Any]:
    """Return the plan of the week. It changes nothing."""
    return await priority_list(db, datetime.now(UTC))


@_tests.get("", response_model=ActionTestResponse | None)
async def get_test(db: _Db) -> dict[str, Any] | None:
    """Return the running test, or the last one with its stored result."""
    async with db.acquire() as conn:
        test = await trial.latest(conn)
        if test is None:
            return None
        return {**test, "result": test["result"] or await trial.results(conn, test)}


@_tests.post("", status_code=status.HTTP_204_NO_CONTENT)
async def start_test(body: ActionTestRequest, db: _Db, tenant: _Admin) -> None:
    """Start a test. The measure and the size cannot change afterwards."""
    try:
        async with db.transaction() as conn:
            await trial.start(
                conn,
                body.name,
                body.rule_action,
                body.alternative,
                body.measure,
                body.effect,
                tenant.actor,
                body.horizon,
            )
    except trial.TrialError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@_tests.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def end_test(db: _Db, _: _Admin) -> None:
    """End the test and keep its result. New decisions follow the rules again."""
    async with db.transaction() as conn:
        if not await trial.end(conn, "STOPPED_BY_PERSON"):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No test is running")


router.include_router(_tests)
