"""Slack answers, the HubSpot card, what is sent, agent approval, and the ledger endpoints."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx
import psycopg2
import pytest
import respx

from api.config import get_settings
from api.tests.conftest import JWT_SECRET, _make_token, make_admin_token, seed_account
from mcp_server import grants

CARD_URL = "https://api.example.com/v1/integrations/hubspot/card"
RESPONSE_URL = "https://hooks.slack.com/actions/T/1/x"


@pytest.fixture
def site(app, real_client, test_settings, postgres_url, make_tenant):
    """An administrator's session on a tenant with one paused account."""
    settings = test_settings.model_copy(
        update={
            "slack_client_id": "id",
            "slack_client_secret": "secret",
            "slack_signing_secret": "signing",
            "hubspot_client_secret": "hub-secret",
            "hubspot_card_url": CARD_URL,
        }
    )
    app.dependency_overrides[get_settings] = lambda: settings
    tenant = make_tenant("int")
    seed_account(postgres_url, tenant.schema_name)
    real_client.headers["Authorization"] = f"Bearer {make_admin_token(postgres_url, tenant.id)}"
    yield SimpleNamespace(client=real_client, tenant=tenant, url=postgres_url)
    del real_client.headers["Authorization"]


def _query(url: str, statement: str, *values):
    conn = psycopg2.connect(url)
    with conn, conn.cursor() as cursor:
        cursor.execute(statement, values)
        rows = cursor.fetchall() if cursor.description else []
    conn.close()
    return rows


def _connect(site) -> str:
    """Connect Slack the way the dashboard does. Returns the workspace id."""
    team = f"T{uuid.uuid4().hex[:8]}"
    grant = {"ok": True, "access_token": "xoxb-secret", "team": {"id": team, "name": "Acme"}}
    respx.post("https://slack.com/api/oauth.v2.access").mock(httpx.Response(200, json=grant))
    address = site.client.get("/v1/connections/slack/authorize").json()["authorize_url"]
    state = parse_qs(urlsplit(address).query)["state"][0]
    body = {"code": "c", "state": state}
    assert site.client.post("/v1/connections/slack", json=body).status_code == 204
    return team


def _press(site, team: str, action_id: str, reason: str | None = None, secret="signing"):
    pressed: dict[str, object] = {"block_id": f"action:{action_id}", "action_id": "accept_action"}
    if reason:
        pressed |= {"action_id": "reject_action", "selected_option": {"value": reason}}
    payload = {
        "type": "block_actions",
        "team": {"id": team},
        "user": {"id": "U1"},
        "response_url": RESPONSE_URL,
        "actions": [pressed],
    }
    body = urlencode({"payload": json.dumps(payload)}).encode()
    now = str(int(time.time()))
    digest = hmac.new(secret.encode(), b"v0:" + now.encode() + b":" + body, hashlib.sha256)
    headers = {
        "X-Slack-Request-Timestamp": now,
        "X-Slack-Signature": f"v0={digest.hexdigest()}",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    return site.client.post("/v1/integrations/slack/interactions", content=body, headers=headers)


def _person(site, role: str) -> str:
    email = f"{uuid.uuid4().hex}@example.com"
    _query(
        site.url,
        "INSERT INTO public.users (tenant_id, email, name, role) VALUES (%s, %s, 'Luis', %s)",
        site.tenant.id,
        email,
        role,
    )
    profile = {"ok": True, "user": {"profile": {"email": email.upper()}}}
    respx.post("https://slack.com/api/users.info").mock(httpx.Response(200, json=profile))
    return email


class TestSlack:
    @respx.mock
    def test_answer_appears_with_the_persons_name(self, site):
        """The definition of done of Sprint 16."""
        team = _connect(site)
        _person(site, "seller")
        update = respx.post(RESPONSE_URL).mock(httpx.Response(200))
        action = site.client.get("/v1/accounts/acme.com").json()["current_nba"]
        assert _press(site, team, action["id"]).status_code == 200
        assert _press(site, team, action["id"], "WRONG_TIMING").status_code == 200
        trace = site.client.get(f"/v1/actions/{action['id']}").json()
        assert [(e["event_type"], e["actor"], e["reason"]) for e in trace["events"]] == [
            ("ACCEPTED", "Luis", None),
            ("REJECTED", "Luis", "WRONG_TIMING"),
        ]
        shown = json.loads(update.calls[1].request.content)
        assert shown["replace_original"]
        assert shown["text"] == "Rejected by Luis: wrong timing"

    @respx.mock
    @pytest.mark.parametrize("role", ["viewer", None])
    def test_only_sellers_can_answer(self, site, role):
        team = _connect(site)
        if role:
            _person(site, role)
        else:
            unknown = {"ok": True, "user": {"profile": {"email": "stranger@example.com"}}}
            respx.post("https://slack.com/api/users.info").mock(httpx.Response(200, json=unknown))
        update = respx.post(RESPONSE_URL).mock(httpx.Response(200))
        action = site.client.get("/v1/accounts/acme.com").json()["current_nba"]
        _press(site, team, action["id"])
        assert "seller role" in json.loads(update.calls[0].request.content)["text"]
        assert site.client.get(f"/v1/actions/{action['id']}").json()["events"] == []

    @respx.mock
    def test_another_workspace_cannot_answer(self, site, make_tenant):
        """The action's id is known, but the Slack workspace belongs to another tenant."""
        action = site.client.get("/v1/accounts/acme.com").json()["current_nba"]
        other = make_tenant("int")
        headers = {"Authorization": f"Bearer {make_admin_token(site.url, other.id)}"}
        mine = site.client.headers["Authorization"]
        site.client.headers.update(headers)
        team = _connect(site)
        _person(SimpleNamespace(url=site.url, tenant=other), "admin")
        site.client.headers["Authorization"] = mine
        update = respx.post(RESPONSE_URL).mock(httpx.Response(200))
        _press(site, team, action["id"])
        assert "Action not found" in json.loads(update.calls[0].request.content)["text"]
        assert site.client.get(f"/v1/actions/{action['id']}").json()["events"] == []

    def test_unsigned_and_broken_requests(self, site):
        assert _press(site, "T1", "x", secret="wrong").status_code == 401
        now = str(int(time.time()))
        digest = hmac.new(b"signing", f"v0:{now}:payload=x".encode(), hashlib.sha256)
        headers = {
            "X-Slack-Request-Timestamp": now,
            "X-Slack-Signature": f"v0={digest.hexdigest()}",
        }
        path = "/v1/integrations/slack/interactions"
        assert site.client.post(path, content=b"payload=x", headers=headers).status_code == 400

    @respx.mock
    def test_connection(self, site, make_tenant):
        path = "/v1/connections/slack"
        assert site.client.get(path).json()["status"] == "NOT_CONNECTED"
        _connect(site)
        state = site.client.get(path)
        assert (state.json()["status"], state.json()["team_name"]) == ("ACTIVE", "Acme")
        assert "xoxb" not in state.text
        (stored,) = _query(
            site.url,
            "SELECT bot_token FROM public.slack_connections WHERE tenant_id = %s",
            site.tenant.id,
        )[0]
        assert "xoxb" not in stored
        assert site.client.delete(path).status_code == 204
        assert site.client.delete(path).status_code == 404
        body = {"code": "c", "state": "forged"}
        assert site.client.post(path, json=body).status_code == 400


class TestSettings:
    PATH = "/v1/connections/settings"

    @respx.mock
    def test_new_channel_is_tested_first(self, site):
        body = {"slack_channel": "C1234567", "slack_alerts": True}
        assert site.client.put(self.PATH, json=body).status_code == 409  # not connected
        _connect(site)
        post = respx.post("https://slack.com/api/chat.postMessage")
        post.mock(httpx.Response(200, json={"ok": False, "error": "not_in_channel"}))
        refused = site.client.put(self.PATH, json=body)
        assert refused.status_code == 409
        assert "Invite the app" in refused.json()["detail"]
        assert site.client.get(self.PATH).json()["slack_alerts"] is False
        post.mock(httpx.Response(200, json={"ok": True, "ts": "1"}))
        assert site.client.put(self.PATH, json=body).status_code == 204
        assert site.client.get(self.PATH).json()["slack_alerts"] is True
        calls = post.call_count
        assert site.client.put(self.PATH, json=body).status_code == 204
        assert post.call_count == calls  # the same channel is not tested again

    def test_hubspot_needs_the_permission(self, site):
        body = {"hubspot_state": True}
        assert site.client.put(self.PATH, json=body).status_code == 409
        _query(
            site.url,
            "INSERT INTO public.crm_connections (tenant_id, provider, external_id, access_token, "
            "refresh_token, token_expires_at, scopes) VALUES (%s, 'HUBSPOT', %s, 'x', 'x', NOW(), "
            "'{crm.objects.companies.write,crm.schemas.companies.write}')",
            site.tenant.id,
            uuid.uuid4().hex,
        )
        assert site.client.put(self.PATH, json=body).status_code == 204
        state = site.client.get(self.PATH).json()
        assert state["hubspot_state"]
        assert not state["hubspot_can_write_tasks"]
        assert site.client.put(self.PATH, json={"hubspot_tasks": True}).status_code == 409

    @pytest.mark.parametrize(
        "body",
        [
            {"slack_alerts": True},
            {"slack_channel": "general"},
            {"summary_user_ids": [str(uuid.uuid4())]},
        ],
    )
    def test_invalid(self, site, body):
        assert site.client.put(self.PATH, json=body).status_code == 422


class TestHubSpotCard:
    def _get(self, client, portal: str, domain="acme.com", secret="hub-secret"):
        query = f"portalId={portal}&domain={domain}&userEmail={quote('a@b.com')}"
        now = str(int(time.time() * 1000))
        source = f"GET{CARD_URL}?{query}".replace("%40", "@") + now
        digest = hmac.new(secret.encode(), source.encode(), hashlib.sha256).digest()
        headers = {
            "X-HubSpot-Request-Timestamp": now,
            "X-HubSpot-Signature-v3": base64.b64encode(digest).decode(),
        }
        return client.get(f"/v1/integrations/hubspot/card?{query}", headers=headers)

    def test_portal_decides_the_tenant(self, site):
        portal = str(uuid.uuid4().int)[:12]
        assert self._get(site.client, portal).status_code == 404
        _query(
            site.url,
            "INSERT INTO public.crm_connections (tenant_id, provider, external_id, access_token, "
            "refresh_token, token_expires_at) VALUES (%s, 'HUBSPOT', %s, 'x', 'x', NOW())",
            site.tenant.id,
            portal,
        )
        card = self._get(site.client, portal).json()
        assert (card["fatigue_severity"], card["action_type"]) == ("HIGH", "COOLDOWN")
        assert card["url"].endswith("/accounts/acme.com")
        assert self._get(site.client, portal, "unknown.com").status_code == 404
        assert self._get(site.client, portal, secret="wrong").status_code == 401


class TestAgents:
    PATH = "/v1/agents/authorization"

    def _request(self, **changes) -> str:
        claims = {
            "client_id": "c1",
            "client_name": "Research agent",
            "scopes": [grants.READ],
            "code_challenge": "x",
            "redirect_uri": "http://localhost:9/callback",
            "redirect_explicit": True,
            "resource": "http://mcp.test/mcp",
            "state": "a b",
            "iss": "http://mcp.test",
        }
        return grants.sign_request({**claims, **changes}, JWT_SECRET, "HS256")

    def test_approval_registers_a_sender(self, site):
        _query(
            site.url,
            "INSERT INTO public.oauth_clients VALUES ('c1', 'x') ON CONFLICT DO NOTHING",
        )
        request = self._request()
        shown = site.client.get(self.PATH, params={"request": request}).json()
        assert (shown["client_name"], shown["redirect_host"]) == ("Research agent", "localhost")
        assert len(shown["permissions"]) == 1
        body = {"request": request, "approve": True, "daily_limit": 5}
        target = site.client.post(self.PATH, json=body).json()["redirect_url"]
        answer = parse_qs(urlsplit(target).query)
        assert target.startswith("http://localhost:9/callback?")
        assert (answer["state"], answer["iss"]) == (["a b"], ["http://mcp.test"])
        (sender,) = site.client.get("/v1/governor/senders").json()
        assert sender["name"].startswith("Research agent (")
        assert (sender["daily_limit"], sender["channels"]) == (5, ["EMAIL"])
        assert "SECURITY" not in sender["purposes"]  # agents get no unlimited purpose
        assert answer["code"][0] not in str(
            _query(site.url, "SELECT * FROM public.oauth_grants WHERE client_id = 'c1'")
        )

    def test_refusal(self, site):
        body = {"request": self._request(), "approve": False}
        target = site.client.post(self.PATH, json=body).json()["redirect_url"]
        assert "error=access_denied" in target
        assert site.client.get("/v1/governor/senders").json() == []

    def test_changed_request_and_other_roles(self, site):
        assert site.client.get(self.PATH, params={"request": "x"}).status_code == 400
        headers = {"Authorization": f"Bearer {_make_token(tenant_id=site.tenant.id)}"}
        body = {"request": self._request(), "approve": True}
        assert site.client.post(self.PATH, json=body, headers=headers).status_code == 403


def test_comparison_and_ledger(site):
    path = "/v1/governor/comparison"
    assert site.client.get(path).json() is None
    body = {"name": "Pilot", "control_share": 0.5}
    assert site.client.post(path, json=body).status_code == 204
    assert site.client.post(path, json=body).status_code == 409
    running = site.client.get(path).json()
    assert running["treatment"] + running["control"] == 1

    month = time.strftime("%Y-%m", time.gmtime())
    report = site.client.get(f"/v1/reports/value/{month}").json()
    assert report["activity"]["contacts"] in (0, 1)  # yesterday can be in the last month
    assert report["comparison"]["metrics"] == []
    assert report["is_complete"] is False
    assert site.client.get(f"/v1/reports/value/{month}/contacts").status_code == 200
    assert site.client.get(f"/v1/reports/value/{month}/nothing").status_code == 404
    assert site.client.get("/v1/reports/value/last").status_code == 422
    assert site.client.delete(path).status_code == 204
    assert site.client.delete(path).status_code == 404
