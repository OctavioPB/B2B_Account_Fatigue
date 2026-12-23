"""JWT authentication middleware and FastAPI dependencies.

The token's ``sub`` claim identifies the tenant. Everything else, including the
database schema and the rate limit, comes from the tenant record (ADR 0008).
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from api.config import Settings, get_settings
from api.db.tenants import TenantCache
from storage.tenancy import Tenant, TenantDatabase

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=True)


@dataclass(frozen=True, slots=True)
class TenantContext:
    """Immutable identity attached to every authenticated request."""

    tenant_id: str
    tenant_slug: str
    schema_name: str
    plan: str
    rate_limit_rpm: int


def _decode_token(token: str, settings: Settings) -> dict[str, Any]:
    """Decode and validate a JWT; raises HTTPException on any failure."""
    try:
        payload = jwt.decode(
            token,
            settings.api_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
        return payload
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


async def resolve_token(token: str, settings: Settings, tenants: TenantCache) -> TenantContext:
    """Return the tenant that a token belongs to; raises HTTPException if there is none."""
    payload = _decode_token(token, settings)
    subject = payload.get("sub")
    if not subject:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing required claims: ['sub']",
            headers={"WWW-Authenticate": "Bearer"},
        )
    tenant = await tenants.get(str(subject))
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unknown or inactive tenant",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return TenantContext(
        tenant_id=tenant.id,
        tenant_slug=tenant.slug,
        schema_name=tenant.schema_name,
        plan=tenant.plan,
        rate_limit_rpm=tenant.rate_limit_rpm,
    )


async def get_current_tenant(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials, Security(_bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TenantContext:
    """FastAPI dependency: authenticates the bearer token and returns the tenant."""
    tenant = await resolve_token(credentials.credentials, settings, request.app.state.tenants)
    request.state.tenant_id = tenant.tenant_id
    return tenant


def get_tenant_db(
    request: Request, tenant: Annotated[TenantContext, Depends(get_current_tenant)]
) -> TenantDatabase:
    """FastAPI dependency: the database of the authenticated tenant only."""
    tenants: TenantCache = request.app.state.tenants
    return tenants.database(
        Tenant(
            tenant.tenant_id,
            tenant.tenant_slug,
            tenant.schema_name,
            tenant.plan,
            tenant.rate_limit_rpm,
        )
    )


async def require_admin(
    credentials: Annotated[HTTPAuthorizationCredentials, Security(_bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """FastAPI dependency — validates the static HARMONI_ADMIN_TOKEN.

    Used exclusively on tenant provisioning endpoints.
    """
    if not secrets.compare_digest(
        credentials.credentials.encode(), settings.harmoni_admin_token.encode()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin token",
            headers={"WWW-Authenticate": "Bearer"},
        )
