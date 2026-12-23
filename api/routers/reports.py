"""Reports on the customer's own data.

Endpoints:
  GET /v1/reports/coordination-gap  — last 90 days
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from api.middleware.auth import get_tenant_db
from api.models.schemas import GapReportResponse
from pipelines.reports.gap import gap_report
from storage.tenancy import TenantDatabase

router = APIRouter(prefix="/v1/reports", tags=["reports"])


@router.get("/coordination-gap", response_model=GapReportResponse)
async def get_gap_report(db: Annotated[TenantDatabase, Depends(get_tenant_db)]) -> dict[str, Any]:
    """Return patterns in the contact history. They are associations, not proof of cause."""
    return await gap_report(db)
