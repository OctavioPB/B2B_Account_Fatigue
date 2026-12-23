"""Slack, HubSpot writes and the approval of agents.

Endpoints:
  GET, POST, DELETE /v1/connections/slack     — state, finish, disconnect
  GET  /v1/connections/slack/authorize        — address of Slack's approval page
  GET, PUT /v1/connections/settings           — what is sent, and where
  POST /v1/integrations/slack/interactions    — buttons pressed in Slack
  GET  /v1/integrations/hubspot/card          — data for the card on a HubSpot company
  GET, POST /v1/agents/authorization          — an agent that asks for access by MCP
"""

from __future__ import annotations

import json
import logging
import secrets
from typing import Annotated, Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status

from api.config import Settings, get_settings
from api.exceptions import FeatureDisabledError
from api.middleware.auth import TenantContext, get_current_tenant, get_tenant_db, require_role
from api.models.schemas import (
    AgentApprovalRequest,
    AgentRequestResponse,
    ConnectRequest,
    IntegrationSettingsRequest,
    IntegrationSettingsResponse,
    RedirectResponse,
    SlackStatusResponse,
)
from api.routers.connections import check_state, sign_state
from governor import senders
from governor.rules import ESSENTIAL, Purpose
from governor.service import Governor, NotFoundError
from identity.resolver import is_valid_domain
from ingestion.hubspot.client import WRITE_STATE_SCOPES, WRITE_TASK_SCOPES
from ingestion.hubspot.client import is_valid_signature as is_valid_hubspot_signature
from ingestion.hubspot.connections import ConnectionStore
from mcp_server import grants
from orchestrator.actions import slack
from orchestrator.actions.settings import load_settings, save_settings
from orchestrator.decision_log import (
    REJECTION_REASONS,
    ResponseError,
    UnknownActionError,
    respond,
)
from storage.config import get_storage_settings
from storage.crypto import SecretBox
from storage.tenancy import TenantDatabase, TenantDirectory
from storage.users import UserRepository, role_allows

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["integrations"])

_SLACK_STATE = "slack-connection"
_MAX_BYTES = 200_000

_Tenant = Annotated[TenantContext, Depends(get_current_tenant)]
_Admin = Annotated[TenantContext, Depends(require_role("admin"))]
_Settings = Annotated[Settings, Depends(get_settings)]
_Db = Annotated[TenantDatabase, Depends(get_tenant_db)]


def _slack_app(settings: _Settings) -> Settings:
    if not settings.slack_client_id or not settings.slack_client_secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The Slack app is not configured")
    return settings


_SlackApp = Annotated[Settings, Depends(_slack_app)]


def _slack_store(request: Request, settings: _Settings) -> slack.SlackConnections:
    return slack.SlackConnections(request.app.state.pool, SecretBox(settings.encryption_key))


_Slack = Annotated[slack.SlackConnections, Depends(_slack_store)]


# ----------------------------------------------------------------------
# Slack connection
# ----------------------------------------------------------------------


@router.get("/connections/slack", response_model=SlackStatusResponse)
async def get_slack(tenant: _Tenant, store: _Slack) -> dict[str, Any]:
    """Return the state of the Slack connection."""
    return await store.status(tenant.tenant_id) or {"status": "NOT_CONNECTED"}


@router.get("/connections/slack/authorize")
async def get_slack_url(tenant: _Admin, settings: _SlackApp) -> dict[str, str]:
    """Return the address where a Slack administrator approves the app."""
    state = sign_state(settings, tenant.tenant_id, _SLACK_STATE)
    return {
        "authorize_url": slack.authorize_url(
            settings.slack_client_id, settings.slack_redirect_uri, state
        )
    }


@router.post("/connections/slack", status_code=status.HTTP_204_NO_CONTENT)
async def connect_slack(
    body: ConnectRequest, tenant: _Admin, settings: _SlackApp, store: _Slack
) -> None:
    """Finish the connection with the code that Slack returned to the dashboard."""
    check_state(settings, body.state, tenant.tenant_id, _SLACK_STATE)
    try:
        async with httpx.AsyncClient() as http:
            team = await slack.exchange_code(
                http,
                settings.slack_client_id,
                settings.slack_client_secret,
                settings.slack_redirect_uri,
                body.code,
            )
        await store.save(tenant.tenant_id, **team)
    except slack.SlackError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    except slack.SlackConnectionInUseError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.delete("/connections/slack", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_slack(tenant: _Admin, store: _Slack) -> None:
    """Delete the stored token. Nothing more is sent to Slack."""
    if not await store.set_status(tenant.tenant_id, "DISCONNECTED"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Slack is not connected")


# ----------------------------------------------------------------------
# What is sent
# ----------------------------------------------------------------------


async def _hubspot_scopes(request: Request, settings: Settings, tenant_id: str) -> set[str]:
    store = ConnectionStore(request.app.state.pool, SecretBox(settings.encryption_key))
    connection = await store.active(tenant_id)
    return set(connection["scopes"]) if connection else set()


@router.get("/connections/settings", response_model=IntegrationSettingsResponse)
async def get_integration_settings(
    request: Request, tenant: _Tenant, settings: _Settings, db: _Db
) -> dict[str, Any]:
    """Return what is sent to Slack, HubSpot and email."""
    scopes = await _hubspot_scopes(request, settings, tenant.tenant_id)
    async with db.acquire() as conn:
        current = await load_settings(conn)
        failed = await conn.fetchrow(
            """
            SELECT COUNT(*) AS total, (ARRAY_AGG(error ORDER BY next_attempt_at DESC))[1] AS last
            FROM action_deliveries
            WHERE state = 'FAILED' AND created_at > NOW() - INTERVAL '7 days'
            """
        )
    return {
        "slack_channel": current.slack_channel,
        "slack_alerts": current.slack_alerts_since is not None,
        "slack_summary": current.slack_summary,
        "summary_user_ids": current.summary_user_ids,
        "hubspot_tasks": current.hubspot_tasks_since is not None,
        "hubspot_state": current.hubspot_state_since is not None,
        "hubspot_can_write_tasks": set(WRITE_TASK_SCOPES) <= scopes,
        "hubspot_can_write_state": set(WRITE_STATE_SCOPES) <= scopes,
        "email_configured": bool(get_storage_settings().smtp_host),
        "failed_deliveries": failed["total"],
        "last_error": failed["last"],
    }


@router.put("/connections/settings", status_code=status.HTTP_204_NO_CONTENT)
async def put_integration_settings(
    request: Request,
    body: IntegrationSettingsRequest,
    tenant: _Admin,
    settings: _Settings,
    db: _Db,
    store: _Slack,
) -> None:
    """Change what is sent. A new Slack channel receives a test message first."""
    async with db.acquire() as conn:
        current = await load_settings(conn)
    scopes = await _hubspot_scopes(request, settings, tenant.tenant_id)
    turns_on_tasks = body.hubspot_tasks and current.hubspot_tasks_since is None
    turns_on_state = body.hubspot_state and current.hubspot_state_since is None
    if (turns_on_tasks and not set(WRITE_TASK_SCOPES) <= scopes) or (
        turns_on_state and not set(WRITE_STATE_SCOPES) <= scopes
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Reconnect HubSpot and allow harmoni to make changes"
        )
    users = {u.id for u in await UserRepository(request.app.state.pool).list(tenant.tenant_id)}
    recipients = [str(u) for u in body.summary_user_ids]
    if not set(recipients) <= users:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown person")
    if body.slack_channel and body.slack_channel != current.slack_channel:
        await _test_channel(store, tenant, body.slack_channel)
    async with db.transaction() as conn:
        await save_settings(
            conn,
            slack_channel=body.slack_channel,
            slack_alerts=body.slack_alerts,
            slack_summary=body.slack_summary,
            summary_user_ids=recipients,
            hubspot_tasks=body.hubspot_tasks,
            hubspot_state=body.hubspot_state,
            updated_by=tenant.actor,
        )


async def _test_channel(store: slack.SlackConnections, tenant: TenantContext, channel: str) -> None:
    async with httpx.AsyncClient() as http:
        client = await store.client(http, tenant.tenant_id)
        if client is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "Connect Slack first")
        text = f"{slack.escape(tenant.actor)} connected this channel to harmoni."
        try:
            await client.post(
                channel, text, [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
            )
        except slack.SlackError as exc:
            hint = (
                "Invite the app to the channel and try again"
                if exc.code in ("not_in_channel", "channel_not_found")
                else str(exc)
            )
            raise HTTPException(status.HTTP_409_CONFLICT, hint) from exc


# ----------------------------------------------------------------------
# Answers from Slack
# ----------------------------------------------------------------------


@router.post("/integrations/slack/interactions")
async def slack_interaction(
    request: Request, tasks: BackgroundTasks, settings: _Settings, store: _Slack
) -> dict[str, str]:
    """Accept a button press. Slack waits only 3 seconds, so the work happens afterwards."""
    if int(request.headers.get("content-length") or 0) > _MAX_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Too large")
    body = await request.body()
    if not slack.is_valid_signature(
        settings.slack_signing_secret,
        body,
        request.headers.get("X-Slack-Request-Timestamp"),
        request.headers.get("X-Slack-Signature"),
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")
    try:
        payload = json.loads(parse_qs(body.decode())["payload"][0])
        if payload["type"] == "block_actions":
            pressed = payload["actions"][0]
            block = str(pressed.get("block_id", ""))
            if block.startswith("action:") and pressed["action_id"] in (slack.ACCEPT, slack.REJECT):
                reason = (
                    pressed["selected_option"]["value"]
                    if pressed["action_id"] == slack.REJECT
                    else None
                )
                tasks.add_task(
                    _answer,
                    request.app.state.pool,
                    store,
                    settings,
                    str(payload["team"]["id"]),
                    str(payload["user"]["id"]),
                    block.removeprefix("action:"),
                    reason,
                    str(payload["response_url"]),
                )
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid payload") from exc
    return {}


async def _answer(
    pool: Any,
    store: slack.SlackConnections,
    settings: Settings,
    team_id: str,
    slack_user: str,
    action_id: str,
    reason: str | None,
    response_url: str,
) -> None:
    """Record the answer under the person's own name, then update the message."""
    if urlsplit(response_url).hostname != "hooks.slack.com":
        return
    async with httpx.AsyncClient(timeout=10.0) as http:
        try:
            message = await _record_answer(
                pool, store, settings, http, team_id, slack_user, action_id, reason
            )
        except Exception:
            logger.exception("Slack answer failed")
            message = _only_for_you("harmoni could not record this. Try again.")
        try:
            await http.post(response_url, json=message)
        except httpx.HTTPError as exc:
            logger.warning("Slack message not updated: %s", type(exc).__name__)


def _only_for_you(text: str) -> dict[str, Any]:
    return {"response_type": "ephemeral", "replace_original": False, "text": text}


async def _record_answer(
    pool: Any,
    store: slack.SlackConnections,
    settings: Settings,
    http: httpx.AsyncClient,
    team_id: str,
    slack_user: str,
    action_id: str,
    reason: str | None,
) -> dict[str, Any]:
    tenant_id = await store.tenant_of(team_id)
    directory = TenantDirectory(pool)
    tenant = await directory.by_id(tenant_id) if tenant_id else None
    client = await store.client(http, tenant_id) if tenant_id else None
    if tenant is None or client is None:
        return _only_for_you("This Slack workspace is not connected to harmoni.")
    email = await client.email_of(slack_user)
    user = await UserRepository(pool).by_email(tenant.id, email) if email else None
    if user is None or not role_allows(user.role, "seller"):
        return _only_for_you(
            "Your Slack email needs a harmoni account with the seller role to answer."
        )
    if reason is not None and reason not in REJECTION_REASONS:
        return _only_for_you("Unknown reason.")
    event = "ACCEPTED" if reason is None else "REJECTED"
    async with directory.database(tenant).transaction() as conn:
        try:
            await respond(conn, action_id, event, user.name, user.id, reason)
        except (ResponseError, UnknownActionError) as exc:
            return _only_for_you(f"{exc}.")
        action = await conn.fetchrow(
            "SELECT id, account_domain, action_type::text AS action_type, rationale "
            "FROM next_best_actions WHERE id = $1::uuid",
            action_id,
        )
    outcome = (
        f"Accepted by {user.name}"
        if reason is None
        else f"Rejected by {user.name}: {slack.REASON_LABELS[reason].lower()}"
    )
    return slack.answered(action, settings.dashboard_url, outcome)


# ----------------------------------------------------------------------
# HubSpot card
# ----------------------------------------------------------------------


@router.get("/integrations/hubspot/card")
async def hubspot_card(
    request: Request,
    domain: str,
    portal: Annotated[str, Query(alias="portalId")],
    settings: _Settings,
) -> dict[str, Any]:
    """Return an account's state for the card on its HubSpot company.

    HubSpot signs the request, and its portal decides the tenant.
    """
    query = request.url.query
    base = settings.hubspot_card_url or str(request.url).split("?")[0]
    if not is_valid_hubspot_signature(
        settings.hubspot_client_secret,
        f"{base}?{query}",
        b"",
        request.headers.get("X-HubSpot-Request-Timestamp"),
        request.headers.get("X-HubSpot-Signature-v3"),
        method="GET",
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")
    pool = request.app.state.pool
    store = ConnectionStore(pool, SecretBox(settings.encryption_key))
    tenant_id = await store.tenant_of(portal)
    directory = TenantDirectory(pool)
    tenant = await directory.by_id(tenant_id) if tenant_id else None
    if tenant is None or not is_valid_domain(domain):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not known to harmoni")
    try:
        state = await Governor(directory.database(tenant)).account_state(domain)
    except NotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not known to harmoni") from exc
    return {**state, "url": f"{settings.dashboard_url}/accounts/{state['account_domain']}"}


# ----------------------------------------------------------------------
# Agents that connect by MCP
# ----------------------------------------------------------------------


def _read_agent_request(token: str, settings: Settings) -> dict[str, Any]:
    if not (settings.feature_mcp_server and settings.feature_governor):
        raise FeatureDisabledError("Agents cannot connect to this installation")
    try:
        return grants.read_request(token, settings.api_secret_key, settings.jwt_algorithm)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "The request expired. Connect again from the agent"
        ) from exc


@router.get("/agents/authorization", response_model=AgentRequestResponse)
async def get_agent_request(request: str, _: _Admin, settings: _Settings) -> dict[str, Any]:
    """Describe an agent that asks for access."""
    asked = _read_agent_request(request, settings)
    target = urlsplit(asked["redirect_uri"])
    return {
        "client_name": asked["client_name"],
        "redirect_host": target.hostname or f"an app on this computer ({target.scheme})",
        "permissions": [grants.SCOPES[s] for s in asked["scopes"]],
    }


@router.post("/agents/authorization", response_model=RedirectResponse)
async def answer_agent_request(
    request: Request, body: AgentApprovalRequest, tenant: _Admin, settings: _Settings, db: _Db
) -> dict[str, str]:
    """Approve or refuse an agent. An approved agent becomes a sender of the Governor."""
    asked = _read_agent_request(body.request, settings)
    answer = {"error": "access_denied"}
    if body.approve:
        async with db.transaction() as conn:
            sender = await senders.register_sender(
                conn,
                f"{asked['client_name']} ({secrets.token_hex(3)})",
                "AGENT",
                body.channels,
                [p for p in Purpose if p not in ESSENTIAL],
                body.daily_limit,
                120,
                tenant.actor,
            )
        if sender is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "Try again")
        code = await grants.create_code(request.app.state.pool, tenant.tenant_id, sender, asked)
        answer = {"code": code}
    if asked.get("state"):
        answer["state"] = asked["state"]
    answer["iss"] = asked["iss"]
    separator = "&" if urlsplit(asked["redirect_uri"]).query else "?"
    return {"redirect_url": f"{asked['redirect_uri']}{separator}{urlencode(answer)}"}
