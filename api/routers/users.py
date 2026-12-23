"""Sign-in and user management.

Endpoints:
  POST  /v1/auth/token         — sign in with email and password
  POST  /v1/auth/password      — set a password with a one-time token
  GET   /v1/users/me           — the signed-in person or system
  GET   /v1/users              — people with access (admin)
  POST  /v1/users              — invite a person (admin)
  GET   /v1/users/reviews      — people to check, and earlier reviews (admin)
  POST  /v1/users/reviews      — confirm that the access is right (admin)
  PATCH /v1/users/{id}         — change a role or remove access (admin)
  POST  /v1/users/{id}/invite  — new one-time token (admin)
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status

from api.config import Settings, get_settings
from api.middleware.auth import TenantContext, get_current_tenant, require_role
from api.models.schemas import (
    AccessReviewRequest,
    AccessReviewResponse,
    IdentityResponse,
    InviteResponse,
    LoginRequest,
    LoginResponse,
    PasswordRequest,
    UserCreateRequest,
    UserInvitedResponse,
    UserResponse,
    UserUpdateRequest,
)
from storage.access_review import ReviewOutdatedError, confirm_review, review_state
from storage.tenancy import TenantDirectory
from storage.users import (
    UNKNOWN_USER_HASH,
    LastAdminError,
    UserExistsError,
    UserRepository,
    hash_password,
    verify_password,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["users"])

# Each password check needs 128 MiB, so only a few can run at once
_password_checks = asyncio.Semaphore(4)


def _get_users(request: Request) -> UserRepository:
    return UserRepository(request.app.state.pool)


_Users = Annotated[UserRepository, Depends(_get_users)]
_Admin = Annotated[TenantContext, Depends(require_role("admin"))]


@router.post("/auth/token", response_model=LoginResponse)
async def login(
    request: Request,
    body: LoginRequest,
    users: _Users,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Sign in. The answer to a wrong email, password or locked account is the same."""
    attempt = await users.begin_login(body.email)
    async with _password_checks:
        is_valid = await asyncio.to_thread(
            verify_password,
            body.password,
            attempt["password_hash"] if attempt else UNKNOWN_USER_HASH,
        )
    user = await users.by_id(attempt["id"]) if attempt and is_valid else None
    tenant = await TenantDirectory(request.app.state.pool).by_id(user.tenant_id) if user else None
    if user is None or tenant is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Wrong email or password, or too many attempts. Wait 5 minutes and try again",
        )
    await users.finish_login(user.id)
    request.state.tenant_id, request.state.user_id = tenant.id, user.id
    now = datetime.now(UTC)
    lifetime = timedelta(minutes=settings.jwt_expire_minutes)
    token = jwt.encode(
        {
            "sub": tenant.id,
            "uid": user.id,
            "ver": user.session_version,
            "iat": now,
            "exp": now + lifetime,
        },
        settings.api_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    return {
        "access_token": token,
        "expires_in": int(lifetime.total_seconds()),
        "tenant_slug": tenant.slug,
        "name": user.name,
        "role": user.role,
    }


@router.post("/auth/password", status_code=status.HTTP_204_NO_CONTENT)
async def set_password(body: PasswordRequest, users: _Users) -> None:
    """Set a password with the one-time token of an invitation."""
    async with _password_checks:
        password_hash = await asyncio.to_thread(hash_password, body.password)
    if not await users.set_password(body.token, password_hash):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This link was used or has expired. Ask your administrator for a new one",
        )


@router.get("/users/me", response_model=IdentityResponse)
async def me(tenant: Annotated[TenantContext, Depends(get_current_tenant)]) -> dict[str, Any]:
    """Return who the token belongs to."""
    return {
        "tenant_slug": tenant.tenant_slug,
        "user_id": tenant.user_id,
        "name": tenant.actor,
        "role": tenant.role,
    }


@router.get("/users", response_model=list[UserResponse])
async def list_users(tenant: _Admin, users: _Users) -> list[dict[str, Any]]:
    """Return the people with access to the workspace."""
    return [asdict(user) for user in await users.list(tenant.tenant_id)]


@router.post("/users", response_model=UserInvitedResponse, status_code=status.HTTP_201_CREATED)
async def invite_user(body: UserCreateRequest, tenant: _Admin, users: _Users) -> dict[str, Any]:
    """Add a person. The one-time token is returned only here."""
    try:
        user, token = await users.create(tenant.tenant_id, body.email, body.name, body.role)
    except UserExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return {**asdict(user), "invite_token": token}


@router.get("/users/reviews", response_model=AccessReviewResponse)
async def get_access_review(request: Request, tenant: _Admin) -> dict[str, Any]:
    """Return who has access, what to look at and when it was last checked."""
    return await review_state(request.app.state.pool, tenant.tenant_id, datetime.now(UTC))


@router.post("/users/reviews", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_access(body: AccessReviewRequest, request: Request, tenant: _Admin) -> None:
    """Record that a person checked the access. The record cannot be changed."""
    if tenant.user_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a person can review access")
    seen = {p.id: p.role for p in body.people}
    try:
        await confirm_review(request.app.state.pool, tenant.tenant_id, tenant.user_id, seen)
    except ReviewOutdatedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.patch("/users/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: str, body: UserUpdateRequest, request: Request, tenant: _Admin, users: _Users
) -> dict[str, Any]:
    """Change a role or remove access. Ends the person's sessions."""
    try:
        user = await users.update(tenant.tenant_id, user_id, body.role, body.is_active)
    except LastAdminError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    request.app.state.users.forget(user_id)
    return asdict(user)


@router.post("/users/{user_id}/invite", response_model=InviteResponse)
async def renew_invite(user_id: str, tenant: _Admin, users: _Users) -> dict[str, str]:
    """Create a new one-time token, for a lost invitation or a forgotten password."""
    token = await users.new_invite(tenant.tenant_id, user_id)
    if token is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return {"invite_token": token}
