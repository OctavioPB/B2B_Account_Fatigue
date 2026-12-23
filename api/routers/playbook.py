"""Playbook endpoints: thresholds, weights and pause lengths of a tenant.

Endpoints:
  GET  /v1/playbook           — current settings, defaults and limits
  GET  /v1/playbook/versions  — every version, newest first
  POST /v1/playbook/preview   — accounts that a change would affect
  PUT  /v1/playbook           — save a new version
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status

from api.middleware.auth import TenantContext, get_tenant_db, require_role
from api.models.schemas import (
    PlaybookPreviewResponse,
    PlaybookResponse,
    PlaybookSaveRequest,
    PlaybookVersionResponse,
)
from pipelines.transforms.preview import preview_playbook
from scoring.playbook import (
    DEFAULT_PLAYBOOK,
    LIMITS,
    Playbook,
    PlaybookConflictError,
    PlaybookVersion,
    load_playbook,
    playbook_history,
    save_playbook,
)
from storage.tenancy import TenantDatabase

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/playbook", tags=["playbook"])

_Db = Annotated[TenantDatabase, Depends(get_tenant_db)]


def _to_dict(version: PlaybookVersion) -> dict[str, Any]:
    fields = {k: getattr(version, k) for k in ("version", "note", "created_by", "created_at")}
    return {**fields, "settings": version.playbook}


@router.get("", response_model=PlaybookResponse)
async def get_playbook(db: _Db) -> dict[str, Any]:
    """Return the current settings, the built-in defaults and the allowed limits."""
    async with db.acquire() as conn:
        current = await load_playbook(conn)
    return {**_to_dict(current), "defaults": DEFAULT_PLAYBOOK, "limits": LIMITS}


@router.get("/versions", response_model=list[PlaybookVersionResponse])
async def list_versions(db: _Db) -> list[dict[str, Any]]:
    """Return every version. Save an old one again to go back to it."""
    async with db.acquire() as conn:
        return [_to_dict(v) for v in await playbook_history(conn)]


@router.post(
    "/preview",
    response_model=PlaybookPreviewResponse,
    dependencies=[Depends(require_role("revops"))],
)
async def preview(settings: Playbook, db: _Db) -> dict[str, Any]:
    """Compare the current and the proposed settings on today's data. Stores nothing."""
    async with db.acquire() as conn:
        current = await load_playbook(conn)
    return await preview_playbook(db, current, settings)


@router.put("", response_model=PlaybookVersionResponse)
async def save(
    body: PlaybookSaveRequest,
    db: _Db,
    tenant: Annotated[TenantContext, Depends(require_role("revops"))],
) -> dict[str, Any]:
    """Save a new version. It applies from the next run of the jobs."""
    try:
        async with db.transaction() as conn:
            saved = await save_playbook(
                conn, body.settings, body.base_version, tenant.actor, body.note
            )
    except PlaybookConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    logger.info("Playbook saved: tenant=%s version=%d", tenant.tenant_slug, saved.version)
    return _to_dict(saved)
