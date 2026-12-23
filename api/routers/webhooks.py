"""Webhook registration endpoints.

Tenants register target URLs to receive decision and scoring events. Payloads are
signed with HMAC-SHA256 using the secret of each registration.

Endpoints:
  POST   /v1/webhooks              — register a new webhook
  GET    /v1/webhooks              — list the tenant's webhooks
  GET    /v1/webhooks/deliveries   — recent deliveries and their result
  DELETE /v1/webhooks/{webhook_id} — deactivate a webhook
"""

from __future__ import annotations

import logging
import secrets
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response

from api.config import Settings, get_settings
from api.db.webhooks import WebhookRepository
from api.middleware.auth import TenantContext, get_current_tenant, require_role
from api.models.schemas import (
    WebhookCreatedResponse,
    WebhookDeliveryResponse,
    WebhookRegisterRequest,
    WebhookResponse,
)
from storage.crypto import SecretBox

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/webhooks", tags=["webhooks"])

_Tenant = Annotated[TenantContext, Depends(get_current_tenant)]
_RevOps = Annotated[TenantContext, Depends(require_role("revops"))]


def _get_repository(request: Request, tenant: _Tenant) -> WebhookRepository:
    return WebhookRepository(request.app.state.pool, tenant.tenant_id)


_Webhooks = Annotated[WebhookRepository, Depends(_get_repository)]


@router.post("", response_model=WebhookCreatedResponse, status_code=status.HTTP_201_CREATED)
async def register_webhook(
    body: WebhookRegisterRequest,
    tenant: _RevOps,
    webhooks: _Webhooks,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Register a webhook. The response is the only one that includes the signing secret."""
    signing_secret = secrets.token_hex(32)
    # Encrypted and not hashed: signing a delivery needs the original value
    webhook = await webhooks.create(
        body.target_url,
        body.description,
        body.event_types,
        SecretBox(settings.encryption_key).encrypt(signing_secret),
    )
    logger.info("Webhook registered: tenant=%s id=%s", tenant.tenant_slug, webhook["id"])
    return {**webhook, "signing_secret": signing_secret}


@router.get("", response_model=list[WebhookResponse])
async def list_webhooks(webhooks: _Webhooks) -> list[dict[str, Any]]:
    """List all active webhooks for the authenticated tenant."""
    return await webhooks.list_active()


@router.get("/deliveries", response_model=list[WebhookDeliveryResponse])
async def list_deliveries(
    webhooks: _Webhooks, limit: int = Query(default=50, ge=1, le=200)
) -> list[dict[str, Any]]:
    """List recent deliveries, newest first."""
    return await webhooks.deliveries(limit)


@router.delete("/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def delete_webhook(webhook_id: uuid.UUID, tenant: _RevOps, webhooks: _Webhooks) -> Response:
    """Deactivate a webhook registration. Its delivery history is kept."""
    if not await webhooks.deactivate(webhook_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Webhook {str(webhook_id)!r} not found"
        )
    logger.info("Webhook deactivated: tenant=%s id=%s", tenant.tenant_slug, webhook_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
