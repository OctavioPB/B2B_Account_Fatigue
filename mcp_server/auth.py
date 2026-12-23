"""OAuth 2.1 authorization server for the MCP server.

The official SDK implements the protocol. This class stores what it needs and sends the
person to the dashboard for the decision.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import asyncpg
import jwt
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from mcp_server import grants
from mcp_server.config import McpSettings
from storage.crypto import SecretBox
from storage.tenancy import TenantDatabase, TenantDirectory

ACCESS_LIFETIME = timedelta(hours=1)
_UNUSED_CLIENT_AGE = timedelta(days=1)
_MAX_METADATA = 10_000


class _Code(AuthorizationCode):
    grant: dict[str, Any]


class _Refresh(RefreshToken):
    grant: dict[str, Any]


class GrantProvider(OAuthAuthorizationServerProvider[_Code, _Refresh, AccessToken]):
    """Implements the SDK's OAuthAuthorizationServerProvider."""

    def __init__(self, pool: asyncpg.Pool, settings: McpSettings) -> None:
        self._pool = pool
        self._settings = settings
        self._secrets = SecretBox(settings.encryption_key)
        self._tenants = TenantDirectory(pool)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        """Return a registered agent."""
        stored = await self._pool.fetchval(
            "SELECT metadata FROM public.oauth_clients WHERE client_id = $1", client_id
        )
        if stored is None:
            return None
        return OAuthClientInformationFull.model_validate_json(self._secrets.decrypt(stored))

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """Store an agent. Registration gives no access: an administrator must approve it."""
        if not all(grants.is_safe_redirect(str(u)) for u in client_info.redirect_uris or []):
            raise RegistrationError("invalid_redirect_uri", "Use HTTPS or a local address")
        metadata = client_info.model_dump_json(exclude_none=True)
        if len(metadata) > _MAX_METADATA:
            raise RegistrationError("invalid_client_metadata", "The metadata is too long")
        await self._pool.execute(
            """
            DELETE FROM public.oauth_clients c
            WHERE created_at < NOW() - $1::interval AND NOT EXISTS (
                SELECT 1 FROM public.oauth_grants g
                WHERE g.client_id = c.client_id AND g.expires_at > NOW())
            """,
            _UNUSED_CLIENT_AGE,
        )
        await self._pool.execute(
            "INSERT INTO public.oauth_clients (client_id, metadata) VALUES ($1, $2)",
            client_info.client_id,
            self._secrets.encrypt(metadata),
        )

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """Send the person to the dashboard, where an administrator decides."""
        resource = self._settings.mcp_resource
        if params.resource and params.resource.rstrip("/") != resource:
            raise AuthorizeError("invalid_request", "Unknown resource")
        request = grants.sign_request(
            {
                "client_id": client.client_id,
                "client_name": (client.client_name or "Unnamed agent")[:80],
                "scopes": params.scopes or [grants.READ],
                "code_challenge": params.code_challenge,
                "redirect_uri": str(params.redirect_uri),
                "redirect_explicit": params.redirect_uri_provided_explicitly,
                "resource": resource,
                "state": params.state,
                "iss": self._settings.mcp_public_url,
            },
            self._settings.api_secret_key,
            self._settings.jwt_algorithm,
        )
        query = urlencode({"request": request})
        return f"{self._settings.dashboard_url}/connect-agent?{query}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> _Code | None:
        """Return an unused code."""
        grant = await grants.find_grant(self._pool, authorization_code, "CODE", client.client_id)
        if grant is None:
            return None
        return _Code(
            code=authorization_code,
            scopes=grant["scopes"],
            expires_at=grant["expires_at"].timestamp(),
            client_id=client.client_id,
            code_challenge=grant["code_challenge"],
            redirect_uri=AnyUrl(grant["redirect_uri"]),
            redirect_uri_provided_explicitly=grant["redirect_explicit"],
            resource=grant["resource"],
            subject=grant["sender_id"],
            grant=grant,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: _Code
    ) -> OAuthToken:
        """Exchange a code for tokens."""
        return await self._issue(authorization_code.grant, authorization_code.scopes)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> _Refresh | None:
        """Return an unused refresh token."""
        grant = await grants.find_grant(self._pool, refresh_token, "REFRESH", client.client_id)
        if grant is None:
            return None
        return _Refresh(
            token=refresh_token,
            client_id=client.client_id,
            scopes=grant["scopes"],
            expires_at=int(grant["expires_at"].timestamp()),
            resource=grant["resource"],
            subject=grant["sender_id"],
            grant=grant,
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: _Refresh, scopes: list[str]
    ) -> OAuthToken:
        """Replace a refresh token. The old one stops working."""
        if not set(scopes) <= set(refresh_token.scopes):
            raise TokenError("invalid_scope", "More than was approved")
        return await self._issue(refresh_token.grant, scopes or refresh_token.scopes)

    async def _issue(self, grant: dict[str, Any], scopes: list[str]) -> OAuthToken:
        if not await self._sender(grant["tenant_id"], grant["sender_id"], grant["sender_version"]):
            raise TokenError("invalid_grant", "This agent no longer has access")
        refresh = await grants.replace_grant(self._pool, grant, scopes)
        if refresh is None:
            raise TokenError("invalid_grant", "Already used")
        now = datetime.now(UTC)
        access = jwt.encode(
            {
                "iss": self._settings.mcp_public_url,
                # The API refuses this token, because it is for another audience
                "aud": self._settings.mcp_resource,
                "sub": grant["tenant_id"],
                "client_id": grant["client_id"],
                "agent": grant["sender_id"],
                "ver": grant["sender_version"],
                "scope": " ".join(scopes),
                "iat": now,
                "exp": now + ACCESS_LIFETIME,
            },
            self._settings.api_secret_key,
            algorithm=self._settings.jwt_algorithm,
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",  # noqa: S106 - the kind of token, not a secret
            expires_in=int(ACCESS_LIFETIME.total_seconds()),
            scope=" ".join(scopes),
            refresh_token=refresh,
        )

    def scopes_of(self, token: str) -> list[str] | None:
        """Return what a valid access token allows, without a database query."""
        claims = self._claims(token)
        return claims["scope"].split() if claims else None

    def _claims(self, token: str) -> dict[str, Any] | None:
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                self._settings.api_secret_key,
                algorithms=[self._settings.jwt_algorithm],
                audience=self._settings.mcp_resource,
                issuer=self._settings.mcp_public_url,
            )
        except jwt.PyJWTError:
            return None
        return claims

    async def load_access_token(self, token: str) -> AccessToken | None:
        """Return the agent of a token, if it still has access."""
        claims = self._claims(token)
        if claims is None or claims["exp"] < time.time():
            return None
        sender = await self._sender(claims["sub"], claims["agent"], claims["ver"])
        if sender is None:
            return None
        return AccessToken(
            token=token,
            client_id=claims["client_id"],
            scopes=claims["scope"].split(),
            expires_at=int(claims["exp"]),
            resource=claims["aud"],
            subject=claims["agent"],
            claims={
                "tenant_id": claims["sub"],
                "version": claims["ver"],
                "name": sender["name"],
                "rpm": sender["rate_limit_rpm"],
            },
        )

    async def database(self, tenant_id: str) -> TenantDatabase | None:
        """Return the database of an active tenant."""
        tenant = await self._tenants.by_id(tenant_id)
        return self._tenants.database(tenant) if tenant else None

    async def _sender(self, tenant_id: str, sender_id: str, version: int) -> dict[str, Any] | None:
        """Return an agent that was not revoked."""
        db = await self.database(tenant_id)
        if db is None:
            return None
        async with db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT name, rate_limit_rpm FROM governor_senders "
                "WHERE id = $1::uuid AND credential_version = $2 AND is_active",
                sender_id,
                version,
            )
        return dict(row) if row else None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        """End the authorization of an agent that signs out."""
        if token.subject is None:
            return
        await grants.revoke(self._pool, token.subject)
        if isinstance(token, _Refresh):
            db = await self.database(token.grant["tenant_id"])
        else:
            claims = (token.claims if isinstance(token, AccessToken) else None) or {}
            db = await self.database(str(claims.get("tenant_id")))
        if db is not None:
            async with db.transaction() as conn:
                await conn.execute(
                    "UPDATE governor_senders SET is_active = FALSE WHERE id = $1::uuid",
                    token.subject,
                )


def json_error(error: str, description: str) -> bytes:
    """Return an OAuth error body."""
    return json.dumps({"error": error, "error_description": description}).encode()
