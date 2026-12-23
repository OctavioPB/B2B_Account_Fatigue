"""JWT authentication middleware and FastAPI dependencies.

The token's ``sub`` claim identifies the tenant. Everything else, including the
database schema and the rate limit, comes from the tenant record (ADR 0008).

A person's token also has ``uid``, and the role comes from the user record. A
system's token has no ``uid`` and carries its own ``role``. Without one, it can
only read.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from api.config import Settings, get_settings
from api.db.tenants import TenantCache, UserCache
from storage.tenancy import Tenant, TenantDatabase
from storage.users import role_allows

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
    role: str = "viewer"
    user_id: str | None = None
    # Name of the person, or "system" for a token without a person
    actor: str = "system"
    # Set for a credential that works only for the Governor (ADR 0009)
    sender_id: str | None = None
    sender_version: int | None = None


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


# Systems cannot manage people
_SYSTEM_ROLES = ("viewer", "seller", "revops")


async def resolve_token(
    token: str, settings: Settings, tenants: TenantCache, users: UserCache | None = None
) -> TenantContext:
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
    if payload.get("sender"):
        return TenantContext(
            tenant_id=tenant.id,
            tenant_slug=tenant.slug,
            schema_name=tenant.schema_name,
            plan=tenant.plan,
            rate_limit_rpm=int(payload["rpm"]),
            role="none",
            actor=str(payload["name"]),
            sender_id=str(payload["sender"]),
            sender_version=int(payload["ver"]),
        )
    role, user_id, actor = str(payload.get("role", "viewer")), None, "system"
    if payload.get("uid"):
        user = await users.get(str(payload["uid"])) if users else None
        if (
            user is None
            or not user.is_active
            or user.tenant_id != tenant.id
            or user.session_version != payload.get("ver")
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Your session ended. Sign in again",
                headers={"WWW-Authenticate": "Bearer"},
            )
        role, user_id, actor = user.role, user.id, user.name
    elif role not in _SYSTEM_ROLES:
        role = "viewer"
    return TenantContext(
        tenant_id=tenant.id,
        tenant_slug=tenant.slug,
        schema_name=tenant.schema_name,
        plan=tenant.plan,
        rate_limit_rpm=tenant.rate_limit_rpm,
        role=role,
        user_id=user_id,
        actor=actor,
    )


async def get_governor_caller(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials, Security(_bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TenantContext:
    """FastAPI dependency: like get_current_tenant, but registered senders are allowed too."""
    state = request.app.state
    tenant = await resolve_token(credentials.credentials, settings, state.tenants, state.users)
    request.state.tenant_id = tenant.tenant_id
    request.state.user_id = tenant.user_id
    return tenant


async def get_current_tenant(
    tenant: Annotated[TenantContext, Depends(get_governor_caller)],
) -> TenantContext:
    """FastAPI dependency: authenticates the bearer token and returns the tenant."""
    if tenant.sender_id is not None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "This credential works only for the Governor"
        )
    return tenant


def require_role(needed: str) -> Callable[..., Awaitable[TenantContext]]:
    """Return a dependency that allows ``needed`` and the roles above it."""

    async def _check(
        tenant: Annotated[TenantContext, Depends(get_current_tenant)],
    ) -> TenantContext:
        if not role_allows(tenant.role, needed):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"This needs the {needed} role")
        return tenant

    return _check


def database_of(request: Request, tenant: TenantContext) -> TenantDatabase:
    """Return the database of an authenticated tenant."""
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


def get_tenant_db(
    request: Request, tenant: Annotated[TenantContext, Depends(get_current_tenant)]
) -> TenantDatabase:
    """FastAPI dependency: the database of the authenticated tenant only."""
    return database_of(request, tenant)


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
