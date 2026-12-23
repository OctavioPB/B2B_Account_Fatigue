"""The tools, and the HTTP application around them."""

from __future__ import annotations

import base64
import logging
import time
from collections import deque
from datetime import timedelta
from typing import Annotated, Any
from urllib.parse import urlsplit

import asyncpg
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl, BaseModel, Field
from starlette.types import ASGIApp, Receive, Scope, Send

from governor.rules import Channel, Purpose
from governor.service import Caller, ContactRequest, Governor, GovernorError
from identity.resolver import extract_domain_from_email, is_valid_domain
from mcp_server.auth import GrantProvider, json_error
from mcp_server.config import McpSettings
from mcp_server.grants import READ, RESERVE, SCOPES

logger = logging.getLogger(__name__)

_RESERVE_TOOLS = frozenset({"reserve_contact", "confirm_contact", "release_contact"})
_INSTRUCTIONS = (
    "Ask before contacting a company. Call reserve_contact first and make the contact only if the "
    "decision is ALLOW. Then call confirm_contact, or release_contact if it did not happen. If "
    "the decision is DELAY, wait until retry_at. If it is DENY, do not contact. Never try "
    "another purpose or channel to get a different answer."
)


class Answer(BaseModel):
    """Answer to a planned contact."""

    decision: str = Field(description="ALLOW, DELAY or DENY")
    reason: str
    rule_id: str
    retry_at: str | None = Field(None, description="For DELAY: when to ask again")
    reservation_id: str | None = Field(None, description="For an allowed reservation")
    expires_at: str | None = Field(None, description="Confirm or release before this time")
    recipient_known: bool = Field(description="If false, an opt-out could not be checked")


class AccountState(BaseModel):
    """How much an account can be contacted now."""

    account: str
    available: bool
    reason: str
    next_available_at: str | None
    units_used: float
    units_limit: float
    fatigue_severity: str | None
    recommended_action: str | None
    recommendation_reason: str | None


class Closed(BaseModel):
    """Result of a confirmation or release."""

    reservation_id: str
    state: str


_Account = Annotated[str, Field(description="Company domain, such as acme.com", max_length=255)]
_Channel = Annotated[Channel, Field(description="How the contact is made")]
_Purpose = Annotated[Purpose, Field(description="The true purpose. It is logged")]
_Recipient = Annotated[
    str | None,
    Field(description="Email of the person. Needed to check opt-outs", max_length=320),
]
_Reservation = Annotated[str, Field(description="reservation_id from reserve_contact")]


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


class _Tools:
    def __init__(self, provider: GrantProvider) -> None:
        self._provider = provider
        self._calls: dict[str, deque[float]] = {}

    def _count(self, sender_id: str, limit: int) -> None:
        """Apply the agent's limit per minute, in this process."""
        now, calls = time.monotonic(), self._calls.setdefault(sender_id, deque())
        while calls and calls[0] < now - 60:
            calls.popleft()
        if len(calls) >= limit:
            raise ToolError("Too many requests. Try again in a minute")
        calls.append(now)

    async def _open(self, scope: str) -> tuple[Governor, Caller]:
        """Return the Governor of the token's tenant. No argument can choose another one."""
        token = get_access_token()
        if token is None or token.claims is None:
            raise ToolError("Not signed in")
        if scope not in token.scopes:
            raise ToolError(f"This needs the permission {scope}")
        self._count(str(token.subject), token.claims["rpm"])
        db = await self._provider.database(token.claims["tenant_id"])
        if db is None:
            raise ToolError("The workspace is not active")
        return Governor(db), Caller(token.claims["name"], token.subject, token.claims["version"])

    @staticmethod
    def _contact(
        account: str, channel: Channel, purpose: Purpose, recipient: str | None
    ) -> ContactRequest:
        if not is_valid_domain(account) or extract_domain_from_email(account) is None:
            raise ToolError(f"Not a company domain: {account!r}")
        return ContactRequest(account, channel, purpose, recipient)

    @staticmethod
    def _answer(result: dict[str, Any], is_reservation: bool) -> Answer:
        return Answer(
            decision=result["decision"].value,
            reason=result["reason"],
            rule_id=result["rule_id"],
            retry_at=_iso(result["retry_at"]),
            reservation_id=result["id"] if is_reservation and result["expires_at"] else None,
            expires_at=_iso(result["expires_at"]),
            recipient_known=result["recipient_known"],
        )

    async def check_contact(
        self,
        account: _Account,
        channel: _Channel,
        purpose: _Purpose,
        recipient: _Recipient = None,
    ) -> Answer:
        """See what a reservation would answer now. This holds nothing and is not a permission."""
        governor, caller = await self._open(READ)
        try:
            request = self._contact(account, channel, purpose, recipient)
            return self._answer(await governor.check(caller, request), False)
        except GovernorError as exc:
            raise ToolError(str(exc)) from exc

    async def reserve_contact(
        self,
        account: _Account,
        channel: _Channel,
        purpose: _Purpose,
        idempotency_key: Annotated[
            str,
            Field(
                description="Your own id for this contact. Repeat it if you repeat the call",
                min_length=1,
                max_length=200,
            ),
        ],
        recipient: _Recipient = None,
        hold_minutes: Annotated[int, Field(ge=1, le=1440)] = 15,
    ) -> Answer:
        """Ask to contact an account and hold part of its limit. Contact only if it is ALLOW."""
        governor, caller = await self._open(RESERVE)
        try:
            request = self._contact(account, channel, purpose, recipient)
            hold = timedelta(minutes=hold_minutes)
            return self._answer(
                await governor.reserve(caller, request, idempotency_key, hold), True
            )
        except GovernorError as exc:
            raise ToolError(str(exc)) from exc

    async def confirm_contact(self, reservation_id: _Reservation) -> Closed:
        """Record that a reserved contact was made."""
        governor, caller = await self._open(RESERVE)
        return await self._close(
            governor.confirm(caller, reservation_id), reservation_id, "CONFIRMED"
        )

    async def release_contact(self, reservation_id: _Reservation) -> Closed:
        """Return the limit of a reserved contact that will not be made."""
        governor, caller = await self._open(RESERVE)
        return await self._close(
            governor.release(caller, reservation_id), reservation_id, "RELEASED"
        )

    @staticmethod
    async def _close(work: Any, reservation_id: str, state: str) -> Closed:
        try:
            await work
        except GovernorError as exc:
            raise ToolError(str(exc)) from exc
        except asyncpg.DataError as exc:
            raise ToolError("Unknown reservation") from exc
        return Closed(reservation_id=reservation_id, state=state)

    async def get_account_state(self, account: _Account) -> AccountState:
        """Return an account's limit, its next available date and the recommended action."""
        governor, _ = await self._open(READ)
        if not is_valid_domain(account):
            raise ToolError(f"Not a company domain: {account!r}")
        try:
            state = await governor.account_state(account)
        except GovernorError as exc:
            raise ToolError(str(exc)) from exc
        return AccountState(
            account=state["account_domain"],
            available=state["available"],
            reason=state["reason"],
            next_available_at=_iso(state["next_available_at"]),
            units_used=state["units_used"],
            units_limit=state["units_limit"],
            fatigue_severity=state["fatigue_severity"],
            recommended_action=state["action_type"],
            recommendation_reason=state["action_reason"],
        )


def build_app(pool: asyncpg.Pool, settings: McpSettings) -> ASGIApp:
    """Return the application: the tools, OAuth and its metadata."""
    provider = GrantProvider(pool, settings)
    public = AnyHttpUrl(settings.mcp_public_url)
    server = MCPServer(
        "harmoni",
        title="harmoni Outreach Governor",
        instructions=_INSTRUCTIONS,
        version="1.0.0",
        auth_server_provider=provider,
        log_level=None,
        subscriptions=False,
        auth=AuthSettings(
            issuer_url=public,
            resource_server_url=AnyHttpUrl(settings.mcp_resource),
            required_scopes=[READ],
            scopes_supported=list(SCOPES),
            validate_token_resource=True,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=list(SCOPES), default_scopes=list(SCOPES)
            ),
            revocation_options=RevocationOptions(enabled=True),
        ),
    )
    tools = _Tools(provider)
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    changes = ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    )
    server.add_tool(tools.check_contact, annotations=read_only)
    server.add_tool(tools.get_account_state, annotations=read_only)
    server.add_tool(tools.reserve_contact, annotations=changes)
    server.add_tool(tools.confirm_contact, annotations=changes)
    server.add_tool(tools.release_contact, annotations=changes)
    host = urlsplit(settings.mcp_public_url).netloc
    app = server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[host], allowed_origins=[str(public).rstrip("/"), settings.dashboard_url]
        ),
    )
    return RegistrationLimit(ScopeChallenge(app, provider, settings))


class ScopeChallenge:
    """Tells a client which permission a tool needs, so it can ask the person for it.

    The tools check the permission themselves. This only adds the HTTP answer that the
    specification describes, for clients that name the tool in a header.
    """

    def __init__(self, app: ASGIApp, provider: GrantProvider, settings: McpSettings) -> None:
        self._app = app
        self._provider = provider
        self._metadata = f"{settings.mcp_public_url}/.well-known/oauth-protected-resource/mcp"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer 403 with a challenge, or pass the request on."""
        if scope["type"] == "http" and scope["path"] == "/mcp":
            headers = {k.decode().lower(): v.decode("latin-1") for k, v in scope["headers"]}
            name = _decode_header(headers.get("mcp-name", ""))
            allowed = self._provider.scopes_of(
                headers.get("authorization", "").removeprefix("Bearer ")
            )
            if name in _RESERVE_TOOLS and allowed is not None and RESERVE not in allowed:
                challenge = (
                    f'Bearer error="insufficient_scope", scope="{READ} {RESERVE}", '
                    f'resource_metadata="{self._metadata}"'
                )
                await _respond(send, 403, "insufficient_scope", f"Needs {RESERVE}", challenge)
                return
        await self._app(scope, receive, send)


class RegistrationLimit:
    """Limits how many agents can register per minute, because registration is public."""

    _LIMIT = 30

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self._recent: deque[float] = deque()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer 429 above the limit."""
        if scope["type"] == "http" and scope["path"] == "/register" and scope["method"] == "POST":
            now = time.monotonic()
            while self._recent and self._recent[0] < now - 60:
                self._recent.popleft()
            if len(self._recent) >= self._LIMIT:
                await _respond(send, 429, "temporarily_unavailable", "Try again in a minute")
                return
            self._recent.append(now)
        await self._app(scope, receive, send)


def _decode_header(value: str) -> str:
    if value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2]).decode()
        except ValueError:
            return ""
    return value


async def _respond(
    send: Send, status: int, error: str, description: str, challenge: str | None = None
) -> None:
    headers = [(b"content-type", b"application/json")]
    if challenge:
        headers.append((b"www-authenticate", challenge.encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": json_error(error, description)})
