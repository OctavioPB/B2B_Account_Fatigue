"""Authorizations of agents: requests, one-time codes and refresh tokens (ADR 0013).

An administrator approves an agent in the dashboard. The approval registers the agent
as a sender, so the Governor's limits, its log and its revocation apply to it.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import asyncpg
import jwt

READ = "governor:read"
RESERVE = "governor:reserve"
SCOPES = {
    READ: "See whether an account can be contacted, its limits and the current recommendation",
    RESERVE: "Reserve, confirm and release contacts",
}

_REQUEST_AUDIENCE = "mcp-authorization"
_REQUEST_LIFETIME = timedelta(minutes=10)
_CODE_LIFETIME = timedelta(minutes=2)
REFRESH_LIFETIME = timedelta(days=30)
_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_UNSAFE_SCHEMES = ("javascript", "data", "vbscript", "file", "blob", "about", "")


def hash_token(token: str) -> str:
    """Return the form in which codes and tokens are stored."""
    return hashlib.sha256(token.encode()).hexdigest()


def is_safe_redirect(uri: str) -> bool:
    """Return True for HTTPS, this computer, or the address of a desktop app."""
    parts = urlsplit(uri)
    if parts.fragment or parts.username:
        return False
    if parts.scheme == "http":
        return parts.hostname in _LOOPBACK
    if parts.scheme == "https":
        return bool(parts.hostname)
    return parts.scheme not in _UNSAFE_SCHEMES


def sign_request(claims: dict[str, Any], secret: str, algorithm: str) -> str:
    """Return the agent's request in a form that the browser cannot change."""
    return jwt.encode(
        {**claims, "aud": _REQUEST_AUDIENCE, "exp": datetime.now(UTC) + _REQUEST_LIFETIME},
        secret,
        algorithm=algorithm,
    )


def read_request(token: str, secret: str, algorithm: str) -> dict[str, Any]:
    """Return the claims of sign_request().

    Raises:
        jwt.PyJWTError: If the request is not valid or older than 10 minutes.
    """
    claims: dict[str, Any] = jwt.decode(
        token, secret, algorithms=[algorithm], audience=_REQUEST_AUDIENCE
    )
    return claims


async def create_code(
    pool: asyncpg.Pool, tenant_id: str, sender: dict[str, Any], request: dict[str, Any]
) -> str:
    """Store an approval and return its one-time code."""
    code = secrets.token_urlsafe(32)
    await pool.execute(
        """
        INSERT INTO public.oauth_grants (token_hash, kind, client_id, tenant_id, sender_id,
            sender_version, scopes, resource, code_challenge, redirect_uri, redirect_explicit,
            expires_at)
        VALUES ($1, 'CODE', $2, $3::uuid, $4::uuid, $5, $6, $7, $8, $9, $10, $11)
        """,
        hash_token(code),
        request["client_id"],
        tenant_id,
        sender["id"],
        sender["credential_version"],
        request["scopes"],
        request["resource"],
        request["code_challenge"],
        request["redirect_uri"],
        request["redirect_explicit"],
        datetime.now(UTC) + _CODE_LIFETIME,
    )
    return code


async def find_grant(
    pool: asyncpg.Pool, token: str, kind: str, client_id: str
) -> dict[str, Any] | None:
    """Return an unused grant.

    A code or token that is used twice was probably stolen, so the authorization ends.
    """
    row = await pool.fetchrow(
        """
        SELECT *, id::text AS id, tenant_id::text AS tenant_id, sender_id::text AS sender_id
        FROM public.oauth_grants
        WHERE token_hash = $1 AND kind = $2 AND client_id = $3 AND expires_at > NOW()
        """,
        hash_token(token),
        kind,
        client_id,
    )
    if row is None:
        return None
    if row["used_at"] is not None:
        await revoke(pool, row["sender_id"])
        return None
    return dict(row)


async def replace_grant(pool: asyncpg.Pool, grant: dict[str, Any], scopes: list[str]) -> str | None:
    """Use a grant and return a new refresh token. Returns None if it was used meanwhile."""
    token = secrets.token_urlsafe(32)
    async with pool.acquire() as conn, conn.transaction():
        used = await conn.fetchval(
            "UPDATE public.oauth_grants SET used_at = NOW() "
            "WHERE id = $1::uuid AND used_at IS NULL RETURNING TRUE",
            grant["id"],
        )
        if not used:
            return None
        await conn.execute(
            """
            INSERT INTO public.oauth_grants (token_hash, kind, client_id, tenant_id, sender_id,
                sender_version, scopes, resource, expires_at)
            VALUES ($1, 'REFRESH', $2, $3::uuid, $4::uuid, $5, $6, $7, $8)
            """,
            hash_token(token),
            grant["client_id"],
            grant["tenant_id"],
            grant["sender_id"],
            grant["sender_version"],
            scopes,
            grant["resource"],
            datetime.now(UTC) + REFRESH_LIFETIME,
        )
    return token


async def revoke(pool: asyncpg.Pool, sender_id: str) -> None:
    """End every authorization of an agent. Its access token ends within the hour."""
    await pool.execute("DELETE FROM public.oauth_grants WHERE sender_id = $1::uuid", sender_id)
