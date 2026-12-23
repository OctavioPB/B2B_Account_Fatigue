"""Slack: workspace connection, alerts with buttons, and signature checks."""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any
from urllib.parse import urlencode

import asyncpg
import httpx

from orchestrator.actions.circuit_breakers import get_circuit_breaker
from orchestrator.actions.hubspot import ACTION_LABELS
from orchestrator.models import ActionType
from storage.crypto import SecretBox

AUTHORIZE_URL = "https://slack.com/oauth/v2/authorize"
_API = "https://slack.com/api/"
SCOPES = ("chat:write", "users:read", "users:read.email")
_SIGNATURE_MAX_AGE = 300

ACCEPT = "accept_action"
REJECT = "reject_action"
_RECONNECT = ("invalid_auth", "account_inactive", "token_revoked", "token_expired", "not_authed")

REASON_LABELS = {
    "WRONG_TIMING": "Wrong timing",
    "ALREADY_DONE": "Already done",
    "MISSING_CONTEXT": "Context is missing",
    "WRONG_DATA": "The data is wrong",
    "DISAGREE": "I disagree",
}


class SlackError(RuntimeError):
    """Slack refused a request or did not answer."""

    def __init__(self, code: str) -> None:
        super().__init__(f"Slack: {code}")
        self.code = code

    @property
    def needs_reconnect(self) -> bool:
        """True if the workspace removed the app or its token."""
        return self.code in _RECONNECT


class SlackConnectionInUseError(RuntimeError):
    """The Slack workspace is already connected to another tenant."""


def authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
    """Return the page where a Slack administrator approves the app."""
    query = {
        "client_id": client_id,
        "scope": ",".join(SCOPES),
        "redirect_uri": redirect_uri,
        "state": state,
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


async def _call(http: httpx.AsyncClient, method: str, **options: Any) -> dict[str, Any]:
    refused: list[str] = []

    async def _send() -> dict[str, Any]:
        try:
            response = await http.post(_API + method, timeout=10.0, **options)
        except httpx.HTTPError as exc:
            raise SlackError(type(exc).__name__) from exc
        if response.status_code == 429:
            refused.append("rate_limited")
            return {}
        if response.status_code != 200:
            raise SlackError(f"status_{response.status_code}")
        body: dict[str, Any] = response.json()
        if not body.get("ok"):
            refused.append(str(body.get("error", "unknown_error")))
        return body

    # Only an outage opens the circuit, not one workspace's missing permission
    result: dict[str, Any] = await get_circuit_breaker("slack")(_send)()
    if refused:
        raise SlackError(refused[0])
    return result


async def exchange_code(
    http: httpx.AsyncClient, client_id: str, client_secret: str, redirect_uri: str, code: str
) -> dict[str, str]:
    """Exchange an authorization code. Returns the team and the bot token."""
    body = await _call(
        http,
        "oauth.v2.access",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "code": code,
        },
    )
    if not body.get("team"):
        raise SlackError("installed_without_a_workspace")
    return {
        "team_id": body["team"]["id"],
        "team_name": body["team"]["name"],
        "token": body["access_token"],
    }


class SlackClient:
    """Sends messages as the app."""

    def __init__(self, http: httpx.AsyncClient, token: str) -> None:
        self._http = http
        self._headers = {"Authorization": f"Bearer {token}"}

    async def post(self, channel: str, text: str, blocks: list[dict[str, Any]]) -> str:
        """Post a message and return its timestamp, which is its id."""
        body = await _call(
            self._http,
            "chat.postMessage",
            headers=self._headers,
            json={"channel": channel, "text": text, "blocks": blocks, "unfurl_links": False},
        )
        return str(body["ts"])

    async def email_of(self, user_id: str) -> str | None:
        """Return the email of a workspace member."""
        body = await _call(self._http, "users.info", headers=self._headers, data={"user": user_id})
        email = body["user"].get("profile", {}).get("email")
        return str(email).lower() if email else None


class SlackConnections:
    """Reads and writes ``slack_connections``."""

    def __init__(self, pool: asyncpg.Pool, secrets: SecretBox) -> None:
        self._pool = pool
        self._secrets = secrets

    async def save(self, tenant_id: str, team_id: str, team_name: str, token: str) -> None:
        """Store a workspace.

        Raises:
            SlackConnectionInUseError: If another tenant uses the workspace.
        """
        try:
            await self._pool.execute(
                """
                INSERT INTO public.slack_connections (tenant_id, team_id, team_name, bot_token)
                VALUES ($1::uuid, $2, $3, $4)
                ON CONFLICT (tenant_id) DO UPDATE SET team_id = EXCLUDED.team_id,
                    team_name = EXCLUDED.team_name, bot_token = EXCLUDED.bot_token,
                    status = 'ACTIVE', updated_at = NOW()
                """,
                tenant_id,
                team_id,
                team_name,
                self._secrets.encrypt(token),
            )
        except asyncpg.UniqueViolationError as exc:
            raise SlackConnectionInUseError(
                "This Slack workspace is already connected to another workspace"
            ) from exc

    async def status(self, tenant_id: str) -> dict[str, Any] | None:
        """Return the state of the connection, without the token."""
        row = await self._pool.fetchrow(
            "SELECT status, team_name FROM public.slack_connections WHERE tenant_id = $1::uuid",
            tenant_id,
        )
        return dict(row) if row else None

    async def set_status(self, tenant_id: str, status: str) -> bool:
        """Mark the connection as disconnected or broken, and delete the token."""
        return bool(
            await self._pool.fetchval(
                """
                UPDATE public.slack_connections
                SET status = $2, bot_token = '', updated_at = NOW()
                WHERE tenant_id = $1::uuid AND status = 'ACTIVE' RETURNING TRUE
                """,
                tenant_id,
                status,
            )
        )

    async def client(self, http: httpx.AsyncClient, tenant_id: str) -> SlackClient | None:
        """Return a client for the tenant's workspace, if it is connected."""
        token = await self._pool.fetchval(
            """
            SELECT bot_token FROM public.slack_connections
            WHERE tenant_id = $1::uuid AND status = 'ACTIVE'
            """,
            tenant_id,
        )
        return SlackClient(http, self._secrets.decrypt(token)) if token else None

    async def tenant_of(self, team_id: str) -> str | None:
        """Return the tenant that connected a Slack workspace."""
        found: str | None = await self._pool.fetchval(
            """
            SELECT tenant_id::text FROM public.slack_connections
            WHERE team_id = $1 AND status = 'ACTIVE'
            """,
            team_id,
        )
        return found


def is_valid_signature(
    secret: str, body: bytes, timestamp: str | None, signature: str | None
) -> bool:
    """Check that Slack sent this request, less than 5 minutes ago."""
    if not secret or not timestamp or not signature or not timestamp.isdigit():
        return False
    if abs(time.time() - int(timestamp)) > _SIGNATURE_MAX_AGE:
        return False
    source = b"v0:" + timestamp.encode() + b":" + body
    expected = "v0=" + hmac.new(secret.encode(), source, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def escape(text: str) -> str:
    """Escape the characters that Slack reads as formatting or mentions."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _section(text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:3000]}}


def _plain(text: str) -> dict[str, str]:
    return {"type": "plain_text", "text": text}


def _describe(action: Any, app_url: str) -> str:
    label = ACTION_LABELS[ActionType(action["action_type"])]
    domain = escape(action["account_domain"])
    return f"*{label}* for <{app_url}/accounts/{domain}|{domain}>\n{escape(action['rationale'])}"


def alert(action: Any, app_url: str) -> tuple[str, list[dict[str, Any]]]:
    """Return the text and blocks of a recommendation with its two answers."""
    label = ACTION_LABELS[ActionType(action["action_type"])]
    return (
        f"{label}: {escape(action['account_domain'])}",
        [
            _section(_describe(action, app_url)),
            {
                "type": "actions",
                "block_id": f"action:{action['id']}",
                "elements": [
                    {
                        "type": "button",
                        "action_id": ACCEPT,
                        "text": _plain("Accept"),
                        "style": "primary",
                        "value": "ACCEPTED",
                    },
                    {
                        "type": "static_select",
                        "action_id": REJECT,
                        "placeholder": _plain("Reject because"),
                        "options": [
                            {"text": _plain(label), "value": code}
                            for code, label in REASON_LABELS.items()
                        ],
                    },
                ],
            },
        ],
    )


def answered(action: Any, app_url: str, outcome: str) -> dict[str, Any]:
    """Return the replacement for an alert after someone answered."""
    return {
        "replace_original": True,
        "text": outcome,
        "blocks": [_section(_describe(action, app_url)), _section(f"_{escape(outcome)}_")],
    }
