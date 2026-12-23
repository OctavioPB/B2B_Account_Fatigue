"""Governor endpoints: who may ask, what a credential can reach, and what is shown."""

from __future__ import annotations

import pytest

from api.config import get_settings
from api.tests.conftest import _make_token, make_admin_token, seed_account

CONTACT = {"account": "acme.com", "channel": "EMAIL", "purpose": "DEAL"}
SENDER = {
    "name": "Sequence tool",
    "kind": "AUTOMATION",
    "channels": ["EMAIL"],
    "purposes": ["DEAL", "MARKETING"],
}


@pytest.fixture
def ana(real_client, postgres_url, make_tenant):
    tenant = make_tenant("gov")
    seed_account(postgres_url, tenant.schema_name)
    real_client.tenant = tenant
    real_client.ana = {"Authorization": f"Bearer {make_admin_token(postgres_url, tenant.id)}"}
    return real_client


@pytest.fixture
def sender(ana):
    created = ana.post("/v1/governor/senders", json=SENDER, headers=ana.ana)
    assert created.status_code == 201
    body = created.json()
    return {"id": body["id"], "headers": {"Authorization": f"Bearer {body['credential']}"}}


def _reserve(client, headers, key="k", **changes):
    body = {**CONTACT, "idempotency_key": key, **changes}
    return client.post("/v1/governor/reservations", json=body, headers=headers)


def test_sender_reserves_and_confirms(ana, sender):
    answer = _reserve(ana, sender["headers"]).json()
    # New tenants observe
    assert (answer["decision"], answer["mode"]) == ("ALLOW", "observe")
    path = f"/v1/governor/reservations/{answer['id']}"
    assert ana.post(f"{path}/confirm", headers=sender["headers"]).status_code == 204
    assert ana.post(f"{path}/release", headers=sender["headers"]).status_code == 409
    page = ana.get("/v1/governor/overview", headers=ana.ana).json()
    assert (page["requests"], page["within_limits"]) == (1, 1)
    [listed] = ana.get("/v1/governor/senders", headers=ana.ana).json()
    assert listed["requests_7d"] == 1
    assert "credential" not in listed


def test_credential_works_only_for_the_governor(ana, sender):
    for method, path in (
        ("get", "/v1/accounts"),
        ("get", "/v1/accounts/acme.com"),
        ("get", "/v1/playbook"),
        ("get", "/v1/reports/coordination-gap"),
        ("get", "/v1/governor/overview"),
        ("get", "/v1/governor/senders"),
        ("put", "/v1/governor/mode"),
    ):
        response = ana.request(method, path, headers=sender["headers"], json={"mode": "observe"})
        assert response.status_code == 403, path
    state = ana.get("/v1/governor/accounts/acme.com", headers=sender["headers"])
    assert state.json()["action_type"] == "COOLDOWN"


def test_sender_cannot_override(ana, sender):
    body = {**CONTACT, "reason": "WRONG_DATA"}
    refused = ana.post("/v1/governor/overrides", json=body, headers=sender["headers"])
    assert refused.status_code == 409
    done = ana.post("/v1/governor/overrides", json=body, headers=ana.ana)
    assert done.json()["decision"] == "ALLOW"
    [entry] = ana.get("/v1/governor/overview", headers=ana.ana).json()["override_list"]
    assert (entry["sender"], entry["override_reason"]) == ("Ana", "WRONG_DATA")


def test_replaced_and_revoked_credentials_stop(ana, sender):
    path = f"/v1/governor/senders/{sender['id']}"
    new = ana.post(f"{path}/credential", headers=ana.ana).json()["credential"]
    assert _reserve(ana, sender["headers"]).status_code == 401
    headers = {"Authorization": f"Bearer {new}"}
    assert _reserve(ana, headers).status_code == 200
    assert ana.patch(path, json={"is_active": False}, headers=ana.ana).status_code == 200
    assert _reserve(ana, headers, "k2").status_code == 401


def test_mode_changes_the_answer(ana, sender):
    wrong = _reserve(ana, sender["headers"], channel="PHONE").json()
    assert (wrong["decision"], wrong["rule_id"]) == ("DENY", "sender_not_permitted")
    assert (
        ana.put("/v1/governor/mode", json={"mode": "enforce"}, headers=ana.ana).status_code == 204
    )
    # The seeded account has one contact, and its high fatigue halves the limit to 5
    answers = [_reserve(ana, sender["headers"], f"m{i}").json() for i in range(6)]
    assert [a["decision"] for a in answers] == ["ALLOW"] * 4 + ["DELAY"] * 2
    assert answers[4]["retry_at"]


@pytest.mark.parametrize("account", ["gmail.com", "not a domain", ""])
def test_only_company_domains(ana, account):
    response = ana.post("/v1/governor/check", json={**CONTACT, "account": account}, headers=ana.ana)
    assert response.status_code == 422


def test_unregistered_system_is_told_to_register(ana):
    token = _make_token(tenant_id=ana.tenant.id)
    response = _reserve(ana, {"Authorization": f"Bearer {token}"})
    assert response.status_code == 403
    assert "Register" in response.json()["detail"]


def test_flag(ana, app, test_settings):
    off = test_settings.model_copy(update={"feature_governor": False})
    app.dependency_overrides[get_settings] = lambda: off
    assert ana.post("/v1/governor/check", json=CONTACT, headers=ana.ana).status_code == 503


def test_metrics_name_no_account(ana, sender):
    _reserve(ana, sender["headers"])
    assert ana.get("/metrics").status_code == 401
    text = ana.get("/metrics", headers={"Authorization": "Bearer metrics-secret"}).text
    assert 'endpoint="/v1/governor/reservations"' in text
    assert "harmoni_governor_decisions_total{" in text
    assert "acme" not in text
    assert ana.tenant.slug not in text
