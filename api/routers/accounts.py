"""Account endpoints. Everything rolls up to the account (domain key).

Endpoints:
  GET  /v1/accounts                       — paginated list, most fatigued first
  GET  /v1/accounts/{domain}              — full account summary
  GET  /v1/accounts/{domain}/fatigue      — latest fatigue score
  GET  /v1/accounts/{domain}/intent       — latest intent score
  GET  /v1/accounts/{domain}/nba          — current next best action
  GET  /v1/accounts/{domain}/timeline     — recent contacts and responses, by role
  GET  /v1/accounts/{domain}/committee    — engagement per committee role
  GET  /v1/accounts/{domain}/committee-map — departments, and how the contact stands
  GET  /v1/accounts/{domain}/benchmark    — contact volume of similar accounts
  POST /v1/accounts/{domain}/signals      — send a new intent signal
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status

from api.db.accounts import AccountReader
from api.exceptions import AccountNotFoundError, InvalidDomainError, ScoreNotFoundError
from api.middleware.auth import TenantContext, get_tenant_db, require_role
from api.models.schemas import (
    AccountListItem,
    AccountListResponse,
    AccountSummaryResponse,
    BenchmarkResponse,
    CommitteeMapResponse,
    CommitteeRoleResponse,
    FatigueScoreResponse,
    IntentScoreResponse,
    NBAResponse,
    SignalIngestRequest,
    SignalIngestResponse,
    TimelineEventResponse,
)
from api.signals import SignalPublisher
from identity.resolver import is_valid_domain
from pipelines.reports.committee import committee_map
from pipelines.reports.gap import benchmark
from storage.tenancy import TenantDatabase

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/accounts", tags=["accounts"])

_Seller = Annotated[TenantContext, Depends(require_role("seller"))]


def _normalize_domain(raw: str) -> str:
    """Lowercase and strip the domain; raises InvalidDomainError if it is not a domain."""
    domain = raw.strip().lower()
    if not is_valid_domain(domain):
        raise InvalidDomainError(f"Invalid domain: {raw!r}")
    return domain


def _get_reader(db: Annotated[TenantDatabase, Depends(get_tenant_db)]) -> AccountReader:
    return AccountReader(db)


_Reader = Annotated[AccountReader, Depends(_get_reader)]


async def _find_account(domain: str, reader: _Reader) -> dict[str, Any]:
    normalized = _normalize_domain(domain)
    account = await reader.profile(normalized)
    if account is None:
        raise AccountNotFoundError(f"No account for {normalized}")
    return account


_Account = Annotated[dict[str, Any], Depends(_find_account)]


@router.get("", response_model=AccountListResponse)
async def list_accounts(
    reader: _Reader,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> AccountListResponse:
    """Return a page of accounts with their latest scores, most fatigued first."""
    rows, total = await reader.list_accounts(page_size, (page - 1) * page_size)
    return AccountListResponse(
        items=[AccountListItem(**r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
        has_next=page * page_size < total,
    )


@router.get("/{domain}", response_model=AccountSummaryResponse)
async def get_account(account: _Account, reader: _Reader) -> dict[str, Any]:
    """Return the full health summary. A score that was never computed is null."""
    account_id, domain = account["id"], account["domain"]
    return {
        "account": account,
        "fatigue": await reader.fatigue(account_id),
        "intent": await reader.intent(account_id),
        "churn": await reader.churn(account_id),
        "current_nba": await reader.current_action(account_id),
        **await reader.evidence(account_id, domain),
    }


@router.get("/{domain}/fatigue", response_model=FatigueScoreResponse)
async def get_fatigue(account: _Account, reader: _Reader) -> dict[str, Any]:
    """Return the latest Account Fatigue Score."""
    score = await reader.fatigue(account["id"])
    if score is None:
        raise ScoreNotFoundError(f"No fatigue score yet for {account['domain']}")
    return {**score, **await reader.evidence(account["id"], account["domain"])}


@router.get("/{domain}/intent", response_model=IntentScoreResponse)
async def get_intent(account: _Account, reader: _Reader) -> dict[str, Any]:
    """Return the latest Intent Score for the account."""
    score = await reader.intent(account["id"])
    if score is None:
        raise ScoreNotFoundError(f"No intent score yet for {account['domain']}")
    return {**score, **await reader.evidence(account["id"], account["domain"])}


@router.get("/{domain}/nba", response_model=NBAResponse)
async def get_nba(account: _Account, reader: _Reader) -> dict[str, Any]:
    """Return the active Next Best Action for the account."""
    action = await reader.current_action(account["id"])
    if action is None:
        raise ScoreNotFoundError(f"No active recommendation for {account['domain']}")
    return action


@router.get("/{domain}/timeline", response_model=list[TimelineEventResponse])
async def get_timeline(
    account: _Account, reader: _Reader, limit: int = Query(default=50, ge=1, le=200)
) -> list[dict[str, Any]]:
    """Return recent contacts and responses, newest first."""
    return await reader.timeline(account["id"], account["domain"], limit)


@router.get("/{domain}/benchmark", response_model=BenchmarkResponse | None)
async def get_benchmark(
    account: _Account, db: Annotated[TenantDatabase, Depends(get_tenant_db)]
) -> dict[str, Any] | None:
    """Compare contact volume with similar accounts of this customer. Null if there are few."""
    return await benchmark(db, account["domain"])


@router.get("/{domain}/committee", response_model=list[CommitteeRoleResponse])
async def get_committee(account: _Account, reader: _Reader) -> list[dict[str, Any]]:
    """Return the engagement of each known committee role in the last 30 days."""
    return await reader.committee(account["id"], account["domain"])


@router.get("/{domain}/committee-map", response_model=CommitteeMapResponse)
async def get_committee_map(
    account: _Account, db: Annotated[TenantDatabase, Depends(get_tenant_db)]
) -> dict[str, Any]:
    """Return the known people by department and role, without names."""
    return await committee_map(db, str(account["id"]), datetime.now(UTC))


def _get_publisher(request: Request) -> SignalPublisher:
    publisher: SignalPublisher = request.app.state.publisher
    return publisher


@router.post(
    "/{domain}/signals",
    response_model=SignalIngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def ingest_signal(
    domain: str,
    body: SignalIngestRequest,
    tenant: _Seller,
    publisher: Annotated[SignalPublisher, Depends(_get_publisher)],
) -> SignalIngestResponse:
    """Queue an intent signal. The response is sent after Kafka confirms it."""
    norm = _normalize_domain(domain)
    signal_id = await publisher.publish(
        tenant.tenant_id,
        norm,
        body.member_email,
        body.signal_type,
        body.occurred_at,
        body.metadata,
    )
    logger.info(
        "Signal queued: tenant=%s domain=%s signal_id=%s type=%s",
        tenant.tenant_slug,
        norm,
        signal_id,
        body.signal_type,
    )
    return SignalIngestResponse(
        accepted=True,
        signal_id=uuid.UUID(signal_id),
        account_domain=norm,
        message="Signal accepted for processing",
    )
