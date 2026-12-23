"""HubSpot connection endpoints."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from api.config import get_settings
from api.tests.conftest import make_admin_token

URL = "https://api.example.com/v1/integrations/hubspot/webhooks"
TOKEN_URL = "https://api.hubapi.com/oauth/2026-03/token"


@pytest.fixture
def hubspot_client(app, real_client, test_settings):
    settings = test_settings.model_copy(
        update={
            "hubspot_client_id": "id",
            "hubspot_client_secret": "secret",
            "hubspot_webhook_url": URL,
        }
    )
    app.dependency_overrides[get_settings] = lambda: settings
    return real_client


_admin_tokens: dict[str, str] = {}


@pytest.fixture
def make_tenant(make_tenant, postgres_url):
    """Tenants with an administrator, because only administrators connect a CRM."""

    def _make():
        tenant = make_tenant()
        _admin_tokens[tenant.id] = make_admin_token(postgres_url, tenant.id)
        return tenant

    return _make


def auth(tenant) -> dict[str, str]:
    return {"Authorization": f"Bearer {_admin_tokens[tenant.id]}"}


def state_for(client, tenant) -> str:
    r = client.get("/v1/connections/hubspot/authorize", headers=auth(tenant))
    return parse_qs(urlsplit(r.json()["authorize_url"]).query)["state"][0]


@respx.mock
def test_connect_status_and_disconnect(hubspot_client, make_tenant):
    grant = {"access_token": "a-secret", "refresh_token": "r-secret", "expires_in": 1800}
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json={**grant, "hub_id": 777}))
    tenant, other = make_tenant(), make_tenant()
    path = "/v1/connections/hubspot"
    assert hubspot_client.get(path, headers=auth(tenant)).json()["status"] == "NOT_CONNECTED"

    body = {"code": "c", "state": state_for(hubspot_client, tenant)}
    # A link made for one workspace cannot attach an account to another
    assert hubspot_client.post(path, json=body, headers=auth(other)).status_code == 400
    assert hubspot_client.post(path, json=body, headers=auth(tenant)).status_code == 204

    state = hubspot_client.get(path, headers=auth(tenant))
    assert (state.json()["status"], state.json()["external_id"]) == ("ACTIVE", "777")
    assert "secret" not in state.text
    again = {"code": "c", "state": state_for(hubspot_client, other)}
    assert hubspot_client.post(path, json=again, headers=auth(other)).status_code == 409
    assert hubspot_client.delete(path, headers=auth(tenant)).status_code == 204
    assert hubspot_client.delete(path, headers=auth(tenant)).status_code == 404


def test_webhook_needs_a_valid_signature(hubspot_client):
    body = json.dumps([{"portalId": 777, "eventId": 1}]).encode()
    now = str(int(time.time() * 1000))
    source = b"POST" + URL.encode() + body + now.encode()
    signature = base64.b64encode(hmac.new(b"secret", source, hashlib.sha256).digest()).decode()
    headers = {"X-HubSpot-Request-Timestamp": now, "X-HubSpot-Signature-v3": signature}
    path = "/v1/integrations/hubspot/webhooks"
    assert hubspot_client.post(path, content=body, headers=headers).status_code == 204
    assert hubspot_client.post(path, content=body + b" ", headers=headers).status_code == 401
    assert hubspot_client.post(path, content=body).status_code == 401


def test_not_configured_is_reported(client):
    assert client.get("/v1/connections/hubspot/authorize").status_code == 503
