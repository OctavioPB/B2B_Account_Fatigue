"""Responses to recommendations, the trace and the report endpoints."""

from __future__ import annotations

import pytest

from api.middleware.auth import get_current_tenant
from api.tests.conftest import MOCK_SCHEMA, _make_token, make_admin_token, seed_account


@pytest.fixture
def ana(real_client, postgres_url, make_tenant):
    """A person's session on a tenant with one paused account."""
    tenant = make_tenant("act")
    seed_account(postgres_url, tenant.schema_name)
    token = make_admin_token(postgres_url, tenant.id)
    real_client.headers["Authorization"] = f"Bearer {token}"
    real_client.tenant = tenant
    yield real_client
    del real_client.headers["Authorization"]


def _action(client) -> dict:
    return client.get("/v1/accounts/acme.com").json()["current_nba"]


def _respond(client, action_id: str, **body):
    return client.post(f"/v1/actions/{action_id}/events", json=body)


def test_response_appears_with_the_persons_name(ana):
    action = _action(ana)
    assert action["response"] is None
    assert _respond(ana, action["id"], event_type="SHOWN").status_code == 204
    assert _action(ana)["response"] is None
    rejected = _respond(ana, action["id"], event_type="REJECTED", reason="WRONG_TIMING")
    assert rejected.status_code == 204
    assert _respond(ana, action["id"], event_type="ACCEPTED").status_code == 204
    # The last response counts, and the first one stays in the record
    assert _action(ana)["response"]["event_type"] == "ACCEPTED"
    trace = ana.get(f"/v1/actions/{action['id']}").json()
    assert [e["event_type"] for e in trace["events"]] == ["SHOWN", "REJECTED", "ACCEPTED"]
    assert trace["events"][1]["actor"] == "Ana"


@pytest.mark.parametrize(
    "body",
    [
        {"event_type": "REJECTED"},
        {"event_type": "REJECTED", "reason": "because"},
        {"event_type": "ACCEPTED", "reason": "DISAGREE"},
        {"event_type": "CHANGED"},
        {"event_type": "EXPIRED"},
    ],
)
def test_incomplete_responses_are_refused(ana, body):
    assert _respond(ana, _action(ana)["id"], **body).status_code == 422


def test_pause_cannot_become_another_action(ana):
    response = _respond(ana, _action(ana)["id"], event_type="CHANGED", changed_to="ACCELERATE")
    assert response.status_code == 409


def test_system_cannot_respond(ana):
    action_id = _action(ana)["id"]
    headers = {"Authorization": f"Bearer {_make_token(tenant_id=ana.tenant.id)}"}
    response = ana.post(
        f"/v1/actions/{action_id}/events", json={"event_type": "ACCEPTED"}, headers=headers
    )
    assert response.status_code == 403


def test_report_and_benchmark(client):
    assert get_current_tenant in client.app.dependency_overrides
    report = client.get("/v1/reports/coordination-gap").json()
    assert report["accounts"] >= 1
    assert "@" not in str(report)
    assert client.get("/v1/accounts/acme.com/benchmark").json() is None
    assert MOCK_SCHEMA not in str(report)


def test_the_account_list_shows_which_actions_wait(ana):
    def listed() -> tuple:
        item = ana.get("/v1/accounts").json()["items"][0]
        return item["action_type"], item["action_priority"], item["action_response"]

    action_id = _action(ana)["id"]
    assert listed() == ("COOLDOWN", 2, None)
    # Reading an action does not answer it
    _respond(ana, action_id, event_type="SHOWN")
    assert listed() == ("COOLDOWN", 2, None)
    _respond(ana, action_id, event_type="REJECTED", reason="WRONG_TIMING")
    _respond(ana, action_id, event_type="ACCEPTED")
    assert listed() == ("COOLDOWN", 2, "ACCEPTED")
