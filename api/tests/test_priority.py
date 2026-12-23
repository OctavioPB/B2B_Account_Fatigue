"""Priority list and controlled tests, through the API."""

from __future__ import annotations

import json

import jwt
import psycopg2
import pytest

from api.config import get_settings
from api.tests.conftest import (
    JWT_ALGORITHM,
    JWT_SECRET,
    _make_token,
    make_admin_token,
    seed_account,
)

TEST = {"name": "Wait", "rule_action": "RE_ENGAGE", "alternative": "NURTURE", "effect": 0.1}


@pytest.fixture
def ana(app, real_client, postgres_url, make_tenant):
    tenant = make_tenant("pri")
    seed_account(postgres_url, tenant.schema_name)
    real_client.headers["Authorization"] = f"Bearer {make_admin_token(postgres_url, tenant.id)}"
    real_client.tenant = tenant
    real_client.viewer = {
        "Authorization": "Bearer "
        + _make_token(tenant.id, tenant.slug, tenant.schema_name, role="viewer")
    }
    yield real_client
    del real_client.headers["Authorization"]


def test_list(ana):
    body = ana.get("/v1/priority", headers=ana.viewer).json()
    assert body["items"][0]["account_domain"] == "acme.com"
    assert body["items"][0]["status"] == "PAUSED"
    assert (body["weekly_hours"], body["hourly_cost"], body["effects"]) == (40, 75, [])
    assert len(body["assumptions"]) == 6


def test_start_read_and_end(ana):
    url = "/v1/experiments"
    assert ana.get(url).json() is None
    assert ana.delete(url).status_code == 404
    assert ana.post(url, json=TEST).status_code == 204
    assert ana.post(url, json=TEST).status_code == 409
    running = ana.get(url).json()
    assert running["accounts_needed"] > 100
    assert (running["result"]["status"], running["ended_at"]) == ("TOO_EARLY", None)
    assert ana.delete(url).status_code == 204
    ended = ana.get(url).json()
    assert ended["result"]["ended_because"] == "STOPPED_BY_PERSON"


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"rule_action": "COOLDOWN"}, 409),
        ({"rule_action": "DEAL_REVIEW", "alternative": "NURTURE"}, 409),
        ({"effect": 0.001}, 422),
        ({"horizon": 14}, 422),
        ({"measure": "WON"}, 422),
    ],
)
def test_refused(ana, changes, status):
    assert ana.post("/v1/experiments", json={**TEST, **changes}).status_code == status


def test_needs_admin(ana):
    assert ana.get("/v1/experiments", headers=ana.viewer).status_code == 200
    assert ana.post("/v1/experiments", json=TEST, headers=ana.viewer).status_code == 403
    assert ana.delete("/v1/experiments", headers=ana.viewer).status_code == 403


def test_off_by_default(app, ana):
    before = app.dependency_overrides[get_settings]
    off = before().model_copy(update={"feature_exploration": False})
    app.dependency_overrides[get_settings] = lambda: off
    try:
        assert ana.get("/v1/experiments").status_code == 503
        assert ana.get("/v1/priority").status_code == 200
    finally:
        app.dependency_overrides[get_settings] = before


@pytest.mark.parametrize(("role", "status"), [("seller", 403), ("revops", 409)])
def test_only_revops_approves_a_playbook_change(ana, postgres_url, role, status):
    """With the right role, the request gets as far as the fingerprint, which is wrong here."""
    tenant = ana.tenant
    conn = psycopg2.connect(postgres_url)
    with conn, conn.cursor() as cursor:
        cursor.execute(f"SET search_path TO {tenant.schema_name}, public")
        cursor.execute(
            "INSERT INTO agent_runs (workflow, version, state, requested_by, expires_at) "
            "VALUES ('PLAYBOOK_ANALYST', 'x', 'completed', 'x', NOW()) RETURNING id"
        )
        cursor.execute(
            "INSERT INTO agent_proposals (run_id, kind, content, content_hash, expires_at) "
            "VALUES (%s, 'PLAYBOOK_CHANGE', %s, 'x', NOW() + INTERVAL '1 day') RETURNING id",
            (cursor.fetchone()[0], json.dumps({"path": "high_intent_score"})),
        )
        key = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO public.users (tenant_id, email, name, role, password_hash) "
            "VALUES (%s, %s, 'Ben', %s, 'x') RETURNING id",
            (tenant.id, f"{key}@example.com", role),
        )
        claims = {"sub": tenant.id, "uid": str(cursor.fetchone()[0]), "ver": 1}
    conn.close()
    token = jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALGORITHM)
    response = ana.post(
        f"/v1/agents/proposals/{key}/approve",
        json={"content_hash": "0" * 64},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == status
    assert ("RevOps" in response.text) == (status == 403)
