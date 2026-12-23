"""Reports on the customer's own data.

Endpoints:
  GET /v1/reports/coordination-gap         — last 90 days
  GET /v1/reports/value/{month}            — Value Ledger of a month, such as 2026-11
  GET /v1/reports/value/{month}/{figure}   — the records behind one figure
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from api.middleware.auth import get_tenant_db
from api.models.schemas import GapReportResponse, RecordResponse, ValueReportResponse
from pipelines.reports.gap import gap_report
from pipelines.reports.value import FIGURES, month_period, records, value_report
from storage.tenancy import TenantDatabase

router = APIRouter(prefix="/v1/reports", tags=["reports"])


@router.get("/coordination-gap", response_model=GapReportResponse)
async def get_gap_report(db: Annotated[TenantDatabase, Depends(get_tenant_db)]) -> dict[str, Any]:
    """Return patterns in the contact history. They are associations, not proof of cause."""
    return await gap_report(db)


def _period(month: str) -> tuple[datetime, datetime]:
    try:
        return month_period(month)
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Write the month as 2026-11"
        ) from exc


_Period = Annotated[tuple[datetime, datetime], Depends(_period)]


@router.get("/value/{month}", response_model=ValueReportResponse)
async def get_value_report(
    period: _Period, db: Annotated[TenantDatabase, Depends(get_tenant_db)]
) -> dict[str, Any]:
    """Return what was recorded, what is associated, and what the comparison shows."""
    return await value_report(db, *period)


@router.get("/value/{month}/{figure}", response_model=list[RecordResponse])
async def get_value_records(
    figure: str,
    period: _Period,
    db: Annotated[TenantDatabase, Depends(get_tenant_db)],
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[dict[str, Any]]:
    """Return the newest records behind a figure."""
    if figure not in FIGURES and figure not in ("treatment", "control"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown figure")
    return await records(db, figure, *period, limit)
