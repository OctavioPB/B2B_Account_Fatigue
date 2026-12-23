"""Guided setup.

Endpoints:
  GET /v1/setup  — steps until the scores and reports are useful
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from api.middleware.auth import TenantContext, get_current_tenant, get_tenant_db
from api.models.schemas import SetupResponse
from pipelines.reports.setup import setup_state
from storage.tenancy import TenantDatabase

router = APIRouter(prefix="/v1/setup", tags=["setup"])


@router.get("", response_model=SetupResponse)
async def get_setup(
    request: Request,
    tenant: Annotated[TenantContext, Depends(get_current_tenant)],
    db: Annotated[TenantDatabase, Depends(get_tenant_db)],
) -> dict[str, Any]:
    """Return each step with its state. Computed from the data, so nobody ticks a box."""
    row = await request.app.state.pool.fetchrow(
        """
        SELECT (SELECT status FROM public.crm_connections
                WHERE tenant_id = $1::uuid AND provider = 'HUBSPOT') AS connection,
               (SELECT COUNT(*) FROM public.users
                WHERE tenant_id = $1::uuid AND is_active) AS people,
               (SELECT COUNT(*) FROM public.users WHERE tenant_id = $1::uuid AND is_active
                  AND password_hash IS NOT NULL) AS people_ready
        """,
        tenant.tenant_id,
    )
    people = {"people": row["people"], "people_ready": row["people_ready"]}
    return await setup_state(db, row["connection"], people, datetime.now(UTC))
