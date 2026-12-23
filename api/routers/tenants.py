"""Tenant provisioning endpoints — protected by HARMONI_ADMIN_TOKEN.

These endpoints are for internal ops use only. They must never be exposed
to end-user tenants or referenced in public API documentation.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from api.config import Settings, get_settings
from api.middleware.auth import require_admin
from api.models.schemas import TenantCreateRequest, TenantResponse
from storage.migrate import create_tenant as provision

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/v1/tenants",
    tags=["tenants (admin)"],
    dependencies=[Depends(require_admin)],
)


@router.post("", response_model=TenantResponse, status_code=status.HTTP_201_CREATED)
async def create_tenant(
    request: Request,
    body: TenantCreateRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Create a tenant with its own schema, tables and database role."""
    exists = await request.app.state.pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM public.tenants WHERE slug = $1)", body.slug
    )
    if exists:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f"Tenant {body.slug!r} already exists"
        )
    tenant = await asyncio.to_thread(
        provision,
        settings.database_url,
        body.slug,
        body.display_name,
        body.plan,
        body.rate_limit_rpm,
    )
    logger.info("Tenant provisioned: id=%s schema=%s", tenant["id"], tenant["schema_name"])
    return tenant
