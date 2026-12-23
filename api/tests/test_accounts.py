"""Tests for account endpoints.

Covers: happy paths, authentication failures, cross-tenant isolation,
domain validation, and signal ingestion.
"""

from __future__ import annotations

import psycopg2
from fastapi.testclient import TestClient

from api.tests.conftest import MOCK_TENANT_ID, _make_token

# ===========================================================================
# GET /health (sanity — no auth)
# ===========================================================================


def test_health_no_auth(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


# ===========================================================================
# GET /v1/accounts
# ===========================================================================


def test_list_accounts_200(client):
    r = client.get("/v1/accounts")
    assert r.status_code == 200
    body = r.json()
    assert "items" in body
    assert "total" in body
    assert isinstance(body["items"], list)
    assert body["total"] == len(body["items"])


def test_list_accounts_pagination_fields(client):
    r = client.get("/v1/accounts?page=1&page_size=10")
    assert r.status_code == 200
    body = r.json()
    assert body["page"] == 1
    assert body["page_size"] == 10
    assert "has_next" in body


def test_list_accounts_no_auth_returns_403_or_401(app):
    """Without dependency override, missing auth returns 401/403."""
    app.dependency_overrides.clear()
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/v1/accounts")
    assert r.status_code in (401, 403)


# ===========================================================================
# GET /v1/accounts/{domain}
# ===========================================================================


def test_get_account_200(client):
    r = client.get("/v1/accounts/acme.com")
    assert r.status_code == 200
    body = r.json()
    assert body["account"]["domain"] == "acme.com"
    assert "fatigue" in body
    assert "intent" in body
    assert "churn" in body
    assert "current_nba" in body


def test_get_account_domain_normalized(client):
    r = client.get("/v1/accounts/ACME.COM")
    assert r.status_code == 200
    assert r.json()["account"]["domain"] == "acme.com"


def test_get_account_invalid_domain(client):
    r = client.get("/v1/accounts/notadomain")
    assert r.status_code == 422


def test_get_account_domain_with_subdomain(client):
    """A subdomain is a different key and no account has it."""
    r = client.get("/v1/accounts/api.acme.com")
    assert r.status_code == 404


# ===========================================================================
# GET /v1/accounts/{domain}/fatigue
# ===========================================================================


def test_get_fatigue_200(client):
    r = client.get("/v1/accounts/acme.com/fatigue")
    assert r.status_code == 200
    body = r.json()
    assert "score" in body
    assert "severity" in body
    assert 0.0 <= body["score"] <= 100.0
    assert body["severity"] in ("LOW", "MEDIUM", "HIGH", "CRITICAL")


def test_get_fatigue_invalid_domain(client):
    r = client.get("/v1/accounts/invalid/fatigue")
    assert r.status_code == 422


# ===========================================================================
# GET /v1/accounts/{domain}/intent
# ===========================================================================


def test_get_intent_200(client):
    r = client.get("/v1/accounts/acme.com/intent")
    assert r.status_code == 200
    body = r.json()
    assert 0.0 <= body["intent_score"] <= 100.0
    assert 0.0 <= body["confidence"] <= 1.0


# ===========================================================================
# GET /v1/accounts/{domain}/nba
# ===========================================================================


def test_get_nba_200(client):
    r = client.get("/v1/accounts/acme.com/nba")
    assert r.status_code == 200
    body = r.json()
    assert "action_type" in body
    assert "rationale" in body
    assert body["is_active"] is True


def test_get_nba_has_priority(client):
    r = client.get("/v1/accounts/acme.com/nba")
    assert r.status_code == 200
    assert 1 <= r.json()["priority"] <= 7


# ===========================================================================
# POST /v1/accounts/{domain}/signals
# ===========================================================================


def test_ingest_signal_202(client):
    payload = {
        "member_email": "alice@acme.com",
        "signal_type": "pricing_page_view",
        "channel": "web",
        "occurred_at": "2024-07-01T10:00:00Z",
    }
    r = client.post("/v1/accounts/acme.com/signals", json=payload)
    assert r.status_code == 202
    body = r.json()
    assert body["accepted"] is True
    assert body["account_domain"] == "acme.com"
    assert "signal_id" in body


def test_ingest_signal_invalid_email(client):
    payload = {
        "member_email": "not-an-email",
        "signal_type": "email_open",
        "channel": "email",
        "occurred_at": "2024-07-01T10:00:00Z",
    }
    r = client.post("/v1/accounts/acme.com/signals", json=payload)
    assert r.status_code == 422


def test_ingest_signal_missing_fields(client):
    r = client.post("/v1/accounts/acme.com/signals", json={"member_email": "alice@acme.com"})
    assert r.status_code == 422


def test_ingest_signal_invalid_domain(client):
    payload = {
        "member_email": "alice@acme.com",
        "signal_type": "email_open",
        "channel": "email",
        "occurred_at": "2024-07-01T10:00:00Z",
    }
    r = client.post("/v1/accounts/notadomain/signals", json=payload)
    assert r.status_code == 422


# ===========================================================================
# Authentication edge cases
# ===========================================================================


def test_expired_token_returns_401(app, test_settings):
    """Real JWT decode path — expired token must return 401."""
    from api.config import get_settings

    # Clear overrides to hit real JWT decode
    app.dependency_overrides.clear()
    app.dependency_overrides[get_settings] = lambda: test_settings

    expired = _make_token(expired=True)
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/v1/accounts", headers={"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401

    app.dependency_overrides.clear()


def test_invalid_token_returns_401(app, test_settings):
    from api.config import get_settings

    app.dependency_overrides.clear()
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/v1/accounts", headers={"Authorization": "Bearer totally.invalid.token"})
    assert r.status_code == 401

    app.dependency_overrides.clear()


# ===========================================================================
# Stored data
# ===========================================================================


def test_summary_returns_stored_scores_and_their_evidence(client):
    body = client.get("/v1/accounts/acme.com").json()
    assert body["account"]["arr_band"] == "ENTERPRISE"
    assert body["fatigue"]["score"] == 72.5
    assert body["churn"]["churn_probability"] == 0.5512
    assert body["current_nba"]["action_type"] == "COOLDOWN"
    assert body["data_as_of"] is not None
    assert body["signal_coverage"]["sources_connected"] == ["email"]
    assert "crm" in body["signal_coverage"]["sources_missing"]


def test_list_includes_scores(client):
    item = client.get("/v1/accounts").json()["items"][0]
    assert (item["domain"], item["fatigue_severity"]) == ("acme.com", "HIGH")
    assert item["intent_score"] == 61.2


def test_unknown_account_is_404_and_not_invented(client):
    for path in ("", "/fatigue", "/intent", "/nba", "/timeline", "/committee"):
        r = client.get(f"/v1/accounts/unknown-company.com{path}")
        assert r.status_code == 404, path


def test_account_without_scores_returns_null(real_client, postgres_url, make_tenant):
    tenant = make_tenant()
    conn = psycopg2.connect(postgres_url)
    with conn, conn.cursor() as cursor:
        cursor.execute(f"INSERT INTO {tenant.schema_name}.accounts (domain) VALUES ('new.com')")  # noqa: S608
    conn.close()
    headers = {"Authorization": f"Bearer {_make_token(tenant_id=tenant.id)}"}
    body = real_client.get("/v1/accounts/new.com", headers=headers).json()
    assert body["fatigue"] is body["intent"] is body["churn"] is body["current_nba"] is None
    assert body["data_as_of"] is None
    r = real_client.get("/v1/accounts/new.com/fatigue", headers=headers)
    assert (r.status_code, r.json()["code"]) == (404, "ScoreNotFoundError")


def test_timeline_and_committee_describe_roles_without_contact_details(client):
    timeline = client.get("/v1/accounts/acme.com/timeline")
    committee = client.get("/v1/accounts/acme.com/committee")
    assert timeline.json()[0]["member_title"] == "CFO"
    assert committee.json()[0]["email"] == 1
    assert "cfo@" not in timeline.text + committee.text


def test_signal_reaches_the_publisher(app, client):
    payload = {
        "member_email": "alice@acme.com",
        "signal_type": "email_click",
        "channel": "email",
        "occurred_at": "2026-07-01T10:00:00Z",
    }
    assert client.post("/v1/accounts/acme.com/signals", json=payload).status_code == 202
    assert app.state.publisher.sent[-1][:4] == (
        MOCK_TENANT_ID,
        "acme.com",
        "alice@acme.com",
        "email_click",
    )


def test_unknown_signal_type_is_rejected(client):
    payload = {
        "member_email": "alice@acme.com",
        "signal_type": "telepathy",
        "channel": "email",
        "occurred_at": "2026-07-01T10:00:00Z",
    }
    assert client.post("/v1/accounts/acme.com/signals", json=payload).status_code == 422
