"""CRM connection endpoints.

Endpoints:
  GET    /v1/connections/hubspot            — state and import progress
  GET    /v1/connections/hubspot/authorize  — address of HubSpot's approval page
  POST   /v1/connections/hubspot            — finish the connection
  DELETE /v1/connections/hubspot            — disconnect and delete the tokens
  POST   /v1/integrations/hubspot/webhooks  — change notifications from HubSpot
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response

from api.config import Settings, get_settings
from api.middleware.auth import TenantContext, get_current_tenant, get_tenant_db, require_role
from api.models.schemas import ConnectionResponse, ConnectRequest
from ingestion.hubspot.client import (
    HubSpotError,
    HubSpotOAuth,
    authorize_url,
    is_valid_signature,
)
from ingestion.hubspot.connections import ConnectionInUseError, ConnectionStore
from storage.crypto import SecretBox
from storage.tenancy import TenantDatabase

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["connections"])

_STATE_AUDIENCE = "hubspot-connection"
_STATE_LIFETIME = timedelta(minutes=10)
_MAX_WEBHOOK_BYTES = 1_000_000

_Tenant = Annotated[TenantContext, Depends(get_current_tenant)]
_Admin = Annotated[TenantContext, Depends(require_role("admin"))]
_Settings = Annotated[Settings, Depends(get_settings)]


def sign_state(settings: Settings, tenant_id: str, audience: str) -> str:
    """Return a value that ties an approval page to the tenant that opened it."""
    claims = {"sub": tenant_id, "aud": audience, "exp": datetime.now(UTC) + _STATE_LIFETIME}
    return jwt.encode(claims, settings.api_secret_key, algorithm=settings.jwt_algorithm)


def check_state(settings: Settings, state: str, tenant_id: str, audience: str) -> None:
    """Refuse a state from another tenant. Someone else's link must not connect their account."""
    try:
        claims = jwt.decode(
            state, settings.api_secret_key, algorithms=[settings.jwt_algorithm], audience=audience
        )
    except jwt.PyJWTError:
        claims = {}
    if claims.get("sub") != tenant_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The request expired. Connect again")


def _require_app(settings: _Settings) -> Settings:
    if not settings.hubspot_client_id or not settings.hubspot_client_secret:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The HubSpot app is not configured"
        )
    return settings


def _get_store(request: Request, settings: _Settings) -> ConnectionStore:
    return ConnectionStore(request.app.state.pool, SecretBox(settings.encryption_key))


_Store = Annotated[ConnectionStore, Depends(_get_store)]
_App = Annotated[Settings, Depends(_require_app)]


@router.get("/connections/hubspot", response_model=ConnectionResponse)
async def get_connection(
    tenant: _Tenant, store: _Store, db: Annotated[TenantDatabase, Depends(get_tenant_db)]
) -> dict[str, Any]:
    """Return the state of the HubSpot connection and the progress of the import."""
    connection = await store.status(tenant.tenant_id)
    async with db.acquire() as conn:
        progress = await conn.fetch(
            """
            SELECT object_type, status, records, error, updated_at FROM import_progress
            WHERE source = 'HUBSPOT' ORDER BY started_at, object_type
            """
        )
    return {
        **(connection or {"provider": "HUBSPOT", "status": "NOT_CONNECTED"}),
        "progress": [dict(p) for p in progress],
    }


@router.get("/connections/hubspot/authorize")
async def get_authorize_url(tenant: _Admin, settings: _App) -> dict[str, str]:
    """Return the address where a HubSpot administrator approves the connection."""
    state = sign_state(settings, tenant.tenant_id, _STATE_AUDIENCE)
    return {
        "authorize_url": authorize_url(
            settings.hubspot_client_id, settings.hubspot_redirect_uri, state
        )
    }


@router.post("/connections/hubspot", status_code=status.HTTP_204_NO_CONTENT)
async def connect(body: ConnectRequest, tenant: _Admin, settings: _App, store: _Store) -> Response:
    """Finish the connection with the code that HubSpot returned to the dashboard."""
    check_state(settings, body.state, tenant.tenant_id, _STATE_AUDIENCE)
    async with httpx.AsyncClient(timeout=15.0) as http:
        oauth = HubSpotOAuth(
            http,
            settings.hubspot_client_id,
            settings.hubspot_client_secret,
            settings.hubspot_redirect_uri,
        )
        try:
            tokens = await oauth.exchange(body.code)
        except HubSpotError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    try:
        await store.save(tenant.tenant_id, tokens)
    except ConnectionInUseError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    logger.info("HubSpot connected: tenant=%s", tenant.tenant_slug)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/connections/hubspot", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect(tenant: _Admin, store: _Store) -> Response:
    """Stop the sync and delete the stored tokens. Imported data is kept."""
    if not await store.disconnect(tenant.tenant_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "HubSpot is not connected")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/integrations/hubspot/webhooks", status_code=status.HTTP_204_NO_CONTENT)
async def receive_webhook(request: Request, settings: _App, store: _Store) -> Response:
    """Bring forward the next sync of the accounts that changed.

    The payload is not stored. The sync reads the changes from HubSpot itself, so
    a missed, repeated or reordered notification has no effect on the data.
    """
    if int(request.headers.get("content-length") or 0) > _MAX_WEBHOOK_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Too large")
    body = await request.body()
    if not is_valid_signature(
        settings.hubspot_client_secret,
        settings.hubspot_webhook_url or str(request.url),
        body,
        request.headers.get("X-HubSpot-Request-Timestamp"),
        request.headers.get("X-HubSpot-Signature-v3"),
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")
    try:
        portals = {str(event["portalId"]) for event in json.loads(body)}
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid payload") from exc
    await store.request_sync(sorted(portals))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
