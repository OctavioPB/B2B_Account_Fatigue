"""Health check endpoints — no auth, no versioning prefix."""

from __future__ import annotations

import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from api.config import Settings, get_settings
from orchestrator.actions.circuit_breakers import circuit_breaker_status

router = APIRouter(tags=["health"])


@router.get("/health", include_in_schema=True)
async def health() -> dict[str, Any]:
    """Liveness probe with circuit breaker status for all external integrations."""
    breakers = circuit_breaker_status()
    any_open = any(b["state"] == "OPEN" for b in breakers.values())
    return {
        "status": "ok",
        "service": "harmoni-api",
        "integrations": breakers,
        "degraded": any_open,
    }


@router.get("/metrics", include_in_schema=False)
async def metrics(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> Response:
    """Metrics for Prometheus, without tenant or account names."""
    if not settings.metrics_token:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    given = request.headers.get("Authorization", "").encode()
    if not secrets.compare_digest(given, f"Bearer {settings.metrics_token}".encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
