"""When an account can take contact again (ADR 0011).

Endpoints:
  GET  /v1/accounts/{domain}/recovery          — load now, expected date and curve
  POST /v1/accounts/{domain}/recovery/what-if  — the same with planned contacts. Stores nothing
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status

from api.config import Settings, get_settings
from api.exceptions import FeatureDisabledError
from api.middleware.auth import get_tenant_db
from api.models.schemas import RecoveryResponse, WhatIfRequest
from api.routers.accounts import _Account
from pipelines.transforms.recovery import CURVE_DAYS, account_recovery
from storage.tenancy import TenantDatabase


def _enabled(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not settings.feature_recovery_model:
        raise FeatureDisabledError("Recovery forecasts are not enabled")


router = APIRouter(
    prefix="/v1/accounts/{domain}/recovery", tags=["recovery"], dependencies=[Depends(_enabled)]
)

_Db = Annotated[TenantDatabase, Depends(get_tenant_db)]


async def _forecast(
    account: dict[str, Any], db: TenantDatabase, now: datetime, plan: Sequence[tuple[datetime, str]]
) -> dict[str, Any]:
    async with db.acquire() as conn:
        found = await account_recovery(conn, str(account["id"]), account["arr_band"], now, plan)
    return {"account_domain": account["domain"], **dataclasses.asdict(found)}


@router.get("", response_model=RecoveryResponse)
async def get_recovery(account: _Account, db: _Db) -> dict[str, Any]:
    """Return the contact load now and when the account is expected to be ready."""
    return await _forecast(account, db, datetime.now(UTC), [])


@router.post("/what-if", response_model=RecoveryResponse)
async def what_if(account: _Account, body: WhatIfRequest, db: _Db) -> dict[str, Any]:
    """Return how planned contacts would change the load and the date."""
    now = datetime.now(UTC)
    plan = []
    for contact in body.contacts:
        # A time without a zone is UTC, as in the rest of the API
        at = contact.at if contact.at.tzinfo else contact.at.replace(tzinfo=UTC)
        if not now - timedelta(days=1) <= at <= now + timedelta(days=CURVE_DAYS[1]):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"A planned contact must be within the next {CURVE_DAYS[1]} days",
            )
        # Today, chosen as a date, is a few hours ago
        plan.append((max(at, now), contact.channel))
    return await _forecast(account, db, now, plan)
