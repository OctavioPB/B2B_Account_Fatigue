"""Outreach Governor: may this account be contacted now? (ADR 0009)

For senders with their own credential, and for people:
  POST /v1/governor/check                        — answer without holding budget
  POST /v1/governor/reservations                 — answer and hold budget
  POST /v1/governor/reservations/{id}/confirm    — the contact happened
  POST /v1/governor/reservations/{id}/release    — the contact will not happen
  GET  /v1/governor/accounts/{domain}            — budget and next available date

For people only:
  POST /v1/governor/overrides                    — contact against a limit, with a reason
  GET  /v1/governor/overview                     — budgets, conflicts, overrides, bypasses
  PUT  /v1/governor/mode                         — observe, warn or enforce
  GET, POST, DELETE /v1/governor/comparison      — controlled comparison of a pilot
  GET, POST /v1/governor/senders                 — register of agents and tools
  PATCH /v1/governor/senders/{id}                — revoke or restore
  POST /v1/governor/senders/{id}/credential      — replace the credential
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status

from api.config import Settings, get_settings
from api.exceptions import FeatureDisabledError, InvalidDomainError
from api.metrics import GOVERNOR_DECISIONS
from api.middleware.auth import (
    TenantContext,
    database_of,
    get_current_tenant,
    get_governor_caller,
    get_tenant_db,
    require_role,
)
from api.models.schemas import (
    ExperimentRequest,
    ExperimentResponse,
    GovernorAccountResponse,
    GovernorAnswer,
    GovernorCheckRequest,
    GovernorModeRequest,
    GovernorOverrideRequest,
    GovernorOverviewResponse,
    GovernorReserveRequest,
    SenderCreate,
    SenderCredentialResponse,
    SenderResponse,
    SenderUpdate,
)
from governor import experiment, senders
from governor.overview import overview
from governor.service import (
    Caller,
    ContactRequest,
    Governor,
    GovernorError,
    NotFoundError,
    UnknownSenderError,
    set_mode,
)
from identity.resolver import extract_domain_from_email, is_valid_domain
from storage.tenancy import TenantDatabase
from storage.users import role_allows

logger = logging.getLogger(__name__)


def _enabled(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not settings.feature_governor:
        raise FeatureDisabledError("The Outreach Governor is not enabled")


router = APIRouter(prefix="/v1/governor", tags=["governor"], dependencies=[Depends(_enabled)])

_Db = Annotated[TenantDatabase, Depends(get_tenant_db)]
_Asker = Annotated[TenantContext, Depends(get_governor_caller)]
_Admin = Annotated[TenantContext, Depends(require_role("admin"))]


def _caller(tenant: TenantContext) -> Caller:
    return Caller(tenant.actor, tenant.sender_id, tenant.sender_version, tenant.user_id)


def _governor(request: Request, tenant: _Asker) -> Governor:
    return Governor(database_of(request, tenant))


_Governor = Annotated[Governor, Depends(_governor)]


def _can_contact(tenant: _Asker) -> TenantContext:
    """Allow registered senders, and people who may contact accounts."""
    if tenant.sender_id is None:
        if tenant.user_id is None:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "Register this system as a sender to use the Governor"
            )
        if not role_allows(tenant.role, "seller"):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This needs the seller role")
    return tenant


_Contacter = Annotated[TenantContext, Depends(_can_contact)]


def _contact(body: GovernorCheckRequest) -> ContactRequest:
    if not is_valid_domain(body.account) or extract_domain_from_email(body.account) is None:
        raise InvalidDomainError(f"Not a company domain: {body.account!r}")
    return ContactRequest(body.account, body.channel, body.purpose, body.recipient, body.role)


def _http_error(exc: GovernorError) -> HTTPException:
    if isinstance(exc, UnknownSenderError):
        return HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc))
    if isinstance(exc, NotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


def _count(operation: str, answer: dict[str, Any]) -> dict[str, Any]:
    GOVERNOR_DECISIONS.labels(
        operation, str(answer["mode"]), str(answer["decision"].value), answer["rule_id"]
    ).inc()
    return answer


@router.post("/check", response_model=GovernorAnswer)
async def check(
    body: GovernorCheckRequest, governor: _Governor, tenant: _Contacter
) -> dict[str, Any]:
    """Say whether a contact would be allowed now. Only a reservation is a guarantee."""
    try:
        return _count("CHECK", await governor.check(_caller(tenant), _contact(body)))
    except GovernorError as exc:
        raise _http_error(exc) from exc


@router.post("/reservations", response_model=GovernorAnswer)
async def reserve(
    body: GovernorReserveRequest, governor: _Governor, tenant: _Contacter
) -> dict[str, Any]:
    """Hold part of the budget. Contact the account only if the decision is ALLOW."""
    try:
        answer = await governor.reserve(
            _caller(tenant),
            _contact(body),
            body.idempotency_key,
            timedelta(minutes=body.hold_minutes),
        )
    except GovernorError as exc:
        raise _http_error(exc) from exc
    return _count("RESERVE", answer)


@router.post("/reservations/{reservation_id}/confirm", status_code=status.HTTP_204_NO_CONTENT)
async def confirm(reservation_id: UUID, governor: _Governor, tenant: _Contacter) -> None:
    """Record that the contact happened."""
    try:
        await governor.confirm(_caller(tenant), str(reservation_id))
    except GovernorError as exc:
        raise _http_error(exc) from exc


@router.post("/reservations/{reservation_id}/release", status_code=status.HTTP_204_NO_CONTENT)
async def release(reservation_id: UUID, governor: _Governor, tenant: _Contacter) -> None:
    """Return the budget of a contact that will not happen."""
    try:
        await governor.release(_caller(tenant), str(reservation_id))
    except GovernorError as exc:
        raise _http_error(exc) from exc


@router.get("/accounts/{domain}", response_model=GovernorAccountResponse)
async def get_account_state(domain: str, governor: _Governor) -> dict[str, Any]:
    """Return an account's budget, its next available date and the current action."""
    if not is_valid_domain(domain):
        raise InvalidDomainError(f"Invalid domain: {domain!r}")
    try:
        return await governor.account_state(domain)
    except GovernorError as exc:
        raise _http_error(exc) from exc


@router.post("/overrides", response_model=GovernorAnswer)
async def override(
    body: GovernorOverrideRequest, governor: _Governor, tenant: _Contacter
) -> dict[str, Any]:
    """Contact an account against a limit. An opt-out can never be overridden."""
    try:
        answer = await governor.override(
            _caller(tenant), _contact(body), body.reason, body.contacted_at, body.idempotency_key
        )
    except GovernorError as exc:
        raise _http_error(exc) from exc
    logger.info("Governor override: rule=%s reason=%s", answer["rule_id"], body.reason)
    return _count("OVERRIDE", answer)


@router.get("/overview", response_model=GovernorOverviewResponse)
async def get_overview(db: _Db) -> dict[str, Any]:
    """Return the last 7 days."""
    async with db.acquire() as conn:
        return await overview(conn, datetime.now(UTC))


@router.put("/mode", status_code=status.HTTP_204_NO_CONTENT)
async def put_mode(body: GovernorModeRequest, db: _Db, tenant: _Admin) -> None:
    """Change how much the Governor decides. Every change is recorded."""
    async with db.transaction() as conn:
        await set_mode(conn, body.mode, tenant.actor)
    logger.info("Governor mode: tenant=%s mode=%s", tenant.tenant_slug, body.mode.value)


@router.get("/comparison", response_model=ExperimentResponse | None)
async def get_comparison(db: _Db) -> dict[str, Any] | None:
    """Return the running comparison and the size of its groups."""
    async with db.acquire() as conn:
        return await experiment.running(conn)


@router.post("/comparison", status_code=status.HTTP_204_NO_CONTENT)
async def start_comparison(body: ExperimentRequest, db: _Db, tenant: _Admin) -> None:
    """Divide the accounts at random. Must happen before limits are enforced."""
    try:
        async with db.transaction() as conn:
            await experiment.start(conn, body.name, body.control_share, tenant.actor)
    except GovernorError as exc:
        raise _http_error(exc) from exc


@router.delete("/comparison", status_code=status.HTTP_204_NO_CONTENT)
async def end_comparison(db: _Db, _: _Admin) -> None:
    """End the comparison. The limits then apply to every account."""
    async with db.transaction() as conn:
        if not await experiment.end(conn):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No comparison is running")


@router.get("/senders", response_model=list[SenderResponse])
async def get_senders(
    db: _Db, _: Annotated[TenantContext, Depends(get_current_tenant)]
) -> list[dict[str, Any]]:
    """Return the agents and tools that may contact accounts, with their activity."""
    async with db.acquire() as conn:
        return await senders.list_senders(conn, datetime.now(UTC))


def _with_credential(
    sender: dict[str, Any], tenant: TenantContext, settings: Settings
) -> dict[str, Any]:
    credential = senders.issue_credential(
        tenant.tenant_id, sender, settings.api_secret_key, settings.jwt_algorithm
    )
    return {**sender, "credential": credential}


@router.post("/senders", response_model=SenderCredentialResponse, status_code=201)
async def create_sender(
    body: SenderCreate,
    db: _Db,
    tenant: _Admin,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Register an agent or tool. The credential is returned only here."""
    async with db.transaction() as conn:
        sender = await senders.register_sender(
            conn,
            body.name,
            body.kind,
            body.channels,
            body.purposes,
            body.daily_limit,
            body.rate_limit_rpm,
            tenant.actor,
        )
    if sender is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "A sender with this name exists")
    return _with_credential(sender, tenant, settings)


@router.patch("/senders/{sender_id}", response_model=SenderResponse)
async def update_sender(
    sender_id: UUID, body: SenderUpdate, db: _Db, tenant: _Admin
) -> dict[str, Any]:
    """Revoke or restore a sender."""
    async with db.transaction() as conn:
        sender = await senders.set_active(conn, str(sender_id), body.is_active)
    if sender is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown sender")
    logger.info("Governor sender: active=%s by=%s", body.is_active, tenant.user_id)
    return sender


@router.post("/senders/{sender_id}/credential", response_model=SenderCredentialResponse)
async def replace_credential(
    sender_id: UUID,
    db: _Db,
    tenant: _Admin,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Issue a new credential. The old one stops working at once."""
    async with db.transaction() as conn:
        sender = await senders.renew_credential(conn, str(sender_id))
    if sender is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown or revoked sender")
    return _with_credential(sender, tenant, settings)
