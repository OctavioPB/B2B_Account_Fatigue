"""The whole path of an agent: registration, approval, tokens and tools.

The server runs on a real port and is used by the official SDK, in the 2026-07-28 protocol
and in the older one with a handshake. test_typescript_client.py adds a second client.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
import uvicorn
from cryptography.fernet import Fernet
from mcp import Client
from mcp.client.oauth import BearerAuth

from governor.rules import Channel, Mode, Purpose
from governor.senders import register_sender, set_active
from governor.service import set_mode
from mcp_server import grants
from mcp_server.config import McpSettings
from mcp_server.server import build_app
from pipelines.tests.test_transforms import add_account

SECRET = "test-jwt-secret-32-chars-minimum!"
CALLBACK = "http://127.0.0.1:9999/callback"
EMAIL = {"account": "acme.com", "channel": "EMAIL", "purpose": "DEAL"}


@asynccontextmanager
async def serve(pool, url):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    settings = McpSettings(
        database_url=url,
        encryption_key=Fernet.generate_key().decode(),
        api_secret_key=SECRET,
        mcp_public_url=base,
        dashboard_url="http://dashboard.test",
    )
    server = uvicorn.Server(
        uvicorn.Config(build_app(pool, settings), port=port, log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    async with httpx.AsyncClient(base_url=base) as http:
        yield SimpleNamespace(base=base, settings=settings, http=http, pool=pool)
    server.should_exit = True
    await task


@pytest.fixture
async def site(pg_pool, postgres_url):
    async with serve(pg_pool, postgres_url) as running:
        yield running


@pytest.fixture
async def account(tenant_db):
    """An account in a tenant that enforces, with room for five emails."""
    await add_account(tenant_db)
    async with tenant_db.transaction() as conn:
        await set_mode(conn, Mode.ENFORCE, "test")
    return tenant_db


async def start(site, scope="governor:read governor:reserve", **changes):
    """Register an agent and open the approval. Returns what the agent keeps and the request."""
    registered = await site.http.post(
        "/register",
        json={
            "client_name": "Test agent",
            "redirect_uris": [CALLBACK],
            "token_endpoint_auth_method": "none",
            **changes,
        },
    )
    assert registered.status_code == 201, registered.text
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    client_id = registered.json()["client_id"]
    response = await site.http.get(
        "/authorize",
        params={
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": CALLBACK,
            "code_challenge": challenge.decode(),
            "code_challenge_method": "S256",
            "scope": scope,
            "state": "s1",
            "resource": f"{site.base}/mcp",
        },
    )
    target = urlsplit(response.headers["location"])
    assert target.netloc == "dashboard.test", response.headers["location"]
    request = grants.read_request(parse_qs(target.query)["request"][0], SECRET, "HS256")
    return client_id, verifier, request


async def approve(site, db, request):
    """What the API does when an administrator approves."""
    async with db.transaction() as conn:
        sender = await register_sender(
            conn, secrets.token_hex(4), "AGENT", list(Channel), list(Purpose), None, 600, "Ana"
        )
    return sender, await grants.create_code(site.pool, db.tenant.id, sender, request)


async def exchange(site, client_id, verifier, code):
    return await site.http.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "redirect_uri": CALLBACK,
            "code_verifier": verifier,
            "resource": f"{site.base}/mcp",
        },
    )


async def sign_in(site, db, scope="governor:read governor:reserve"):
    client_id, verifier, request = await start(site, scope)
    sender, code = await approve(site, db, request)
    tokens = await exchange(site, client_id, verifier, code)
    assert tokens.status_code == 200, tokens.text
    return SimpleNamespace(client_id=client_id, sender=sender, code=code, verifier=verifier,
                           **tokens.json())  # fmt: skip


class TestTools:
    @pytest.mark.parametrize("mode", ["auto", "legacy"])
    async def test_agent_cannot_exceed_the_limit(self, site, account, mode):
        """The definition of done of Sprint 16, in both generations of the protocol."""
        signed = await sign_in(site, account)
        auth = BearerAuth(signed.access_token)
        async with Client(f"{site.base}/mcp", auth=auth, mode=mode) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            assert tools == {
                "check_contact",
                "reserve_contact",
                "confirm_contact",
                "release_contact",
                "get_account_state",
            }
            answers = await asyncio.gather(
                *(
                    client.call_tool("reserve_contact", {**EMAIL, "idempotency_key": f"k{i}"})
                    for i in range(12)
                )
            )
            allowed = [a for a in answers if a.structured_content["decision"] == "ALLOW"]
            assert len(allowed) == 5  # half of 10, because the fatigue is unknown
            delayed = next(a for a in answers if a not in allowed).structured_content
            assert delayed["decision"] == "DELAY"
            assert delayed["retry_at"]
            assert delayed["reservation_id"] is None

            held = allowed[0].structured_content["reservation_id"]
            released = await client.call_tool("release_contact", {"reservation_id": held})
            assert released.structured_content["state"] == "RELEASED"
            again = await client.call_tool("release_contact", {"reservation_id": "nonsense"})
            assert again.is_error
            state = await client.call_tool("get_account_state", {"account": "acme.com"})
            assert state.structured_content["units_used"] == 4

    async def test_tenant_comes_from_the_token(self, site, account, make_tenant):
        """An agent of another tenant sees its own empty account, not this one's."""
        from storage.tenancy import TenantDatabase

        other = TenantDatabase(site.pool, make_tenant())
        signed = await sign_in(site, other)
        async with Client(f"{site.base}/mcp", auth=BearerAuth(signed.access_token)) as client:
            state = await client.call_tool("get_account_state", {"account": "acme.com"})
            assert state.is_error
            assert "Unknown account" in str(state.content[0])

    async def test_read_permission_cannot_reserve(self, site, account):
        signed = await sign_in(site, account, "governor:read")
        auth = BearerAuth(signed.access_token)
        async with Client(f"{site.base}/mcp", auth=auth, mode="legacy") as client:
            assert not (await client.call_tool("check_contact", EMAIL)).is_error
            refused = await client.call_tool("reserve_contact", {**EMAIL, "idempotency_key": "k"})
            assert refused.is_error
        response = await site.http.post(
            "/mcp",
            json={},
            headers={
                "Authorization": f"Bearer {signed.access_token}",
                "Mcp-Method": "tools/call",
                "Mcp-Name": "reserve_contact",
            },
        )
        assert response.status_code == 403
        assert "governor:reserve" in response.headers["www-authenticate"]

    async def test_revoked_agent_stops_at_once(self, site, account):
        signed = await sign_in(site, account)
        headers = {"Authorization": f"Bearer {signed.access_token}"}
        async with account.transaction() as conn:
            await set_active(conn, signed.sender["id"], False)
        assert (await site.http.post("/mcp", json={}, headers=headers)).status_code == 401
        refreshed = await site.http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "client_id": signed.client_id,
                "refresh_token": signed.refresh_token,
            },
        )
        assert refreshed.json()["error"] == "invalid_grant"


class TestAuthorization:
    async def test_discovery(self, site):
        refused = await site.http.post("/mcp", json={})
        assert refused.status_code == 401
        challenge = refused.headers["www-authenticate"]
        address = challenge.split('resource_metadata="')[1].split('"')[0]
        resource = (await site.http.get(address)).json()
        assert resource["resource"] == f"{site.base}/mcp"
        assert set(resource["scopes_supported"]) == {"governor:read", "governor:reserve"}
        metadata = (await site.http.get("/.well-known/oauth-authorization-server")).json()
        assert metadata["code_challenge_methods_supported"] == ["S256"]

    async def test_code_works_once(self, site, account):
        """A stolen code ends the authorization, for the thief and the agent."""
        signed = await sign_in(site, account)
        second = await exchange(site, signed.client_id, signed.verifier, signed.code)
        assert second.json()["error"] == "invalid_grant"
        left = await site.pool.fetchval(
            "SELECT COUNT(*) FROM public.oauth_grants WHERE sender_id = $1::uuid",
            signed.sender["id"],
        )
        assert left == 0

    async def test_code_needs_the_verifier(self, site, account):
        client_id, _, request = await start(site)
        _, code = await approve(site, account, request)
        response = await exchange(site, client_id, secrets.token_urlsafe(48), code)
        assert response.json()["error"] == "invalid_grant"

    async def test_refresh_replaces_the_token(self, site, account):
        signed = await sign_in(site, account)
        data = {
            "grant_type": "refresh_token",
            "client_id": signed.client_id,
            "refresh_token": signed.refresh_token,
        }
        renewed = await site.http.post("/token", data=data)
        assert renewed.status_code == 200
        assert renewed.json()["refresh_token"] != signed.refresh_token
        assert (await site.http.post("/token", data=data)).json()["error"] == "invalid_grant"

    async def test_sign_out(self, site, account):
        signed = await sign_in(site, account)
        done = await site.http.post(
            "/revoke", data={"client_id": signed.client_id, "token": signed.refresh_token}
        )
        assert done.status_code == 200
        headers = {"Authorization": f"Bearer {signed.access_token}"}
        assert (await site.http.post("/mcp", json={}, headers=headers)).status_code == 401

    @pytest.mark.parametrize("change", [{"aud": "https://other.test/mcp"}, {"iss": "x"}])
    async def test_token_for_another_audience(self, site, account, change):
        signed = await sign_in(site, account)
        claims = jwt.decode(signed.access_token, options={"verify_signature": False})
        forged = jwt.encode({**claims, **change}, SECRET, algorithm="HS256")
        headers = {"Authorization": f"Bearer {forged}"}
        assert (await site.http.post("/mcp", json={}, headers=headers)).status_code == 401

    async def test_unknown_resource(self, site):
        client_id, _, _ = await start(site)
        response = await site.http.get(
            "/authorize",
            params={
                "client_id": client_id,
                "response_type": "code",
                "code_challenge": "x" * 43,
                "resource": "https://other.test",
            },
        )
        assert "error=invalid_request" in response.headers["location"]

    async def test_registration_is_limited(self, site):
        body = {"redirect_uris": [CALLBACK]}
        codes = [(await site.http.post("/register", json=body)).status_code for _ in range(32)]
        assert codes.count(201) == 30
        assert codes[-1] == 429


@pytest.mark.parametrize(
    ("uri", "is_safe"),
    [
        ("https://agent.example/callback", True),
        ("http://localhost:3000/callback", True),
        ("cursor://anysphere/callback", True),
        ("http://agent.example/callback", False),
        ("javascript:alert(1)", False),
        ("data:text/html,x", False),
        ("https://user@agent.example/", False),
        ("https://agent.example/#x", False),
    ],
)
def test_redirect_addresses(uri, is_safe):
    assert grants.is_safe_redirect(uri) is is_safe


async def test_does_not_start_when_off(monkeypatch):
    from mcp_server import __main__

    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("API_SECRET_KEY", SECRET)
    monkeypatch.setenv("FEATURE_MCP_SERVER", "false")
    assert await __main__.main() == 1
