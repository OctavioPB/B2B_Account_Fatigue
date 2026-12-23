"""Setup, committee map and access reviews, through the API."""

from __future__ import annotations

import json

import psycopg2
import pytest

from api.tests.conftest import _make_token, make_admin_token, seed_account

REVIEWS = "/v1/users/reviews"


@pytest.fixture
def ana(real_client, postgres_url, make_tenant):
    tenant = make_tenant("sca")
    seed_account(postgres_url, tenant.schema_name)
    real_client.tenant = tenant
    real_client.headers["Authorization"] = f"Bearer {make_admin_token(postgres_url, tenant.id)}"
    yield real_client
    del real_client.headers["Authorization"]


def execute(url, statement, *values):
    conn = psycopg2.connect(url)
    try:
        with conn, conn.cursor() as cursor:
            cursor.execute(statement, values)
            return cursor.fetchall() if cursor.description else None
    finally:
        conn.close()


def test_setup(ana):
    body = ana.get("/v1/setup").json()
    state = {s["key"]: s["state"] for s in body["steps"]}
    assert (state["CRM"], state["SCORES"], state["PEOPLE"]) == ("OPEN", "DONE", "OPEN")
    assert body["is_complete"] is False


def test_committee_map(ana):
    body = ana.get("/v1/accounts/acme.com/committee-map").json()
    finance = body["departments"][0]
    assert (finance["department"], finance["people"][0]["role"]) == ("finance", "finance executive")
    assert finance["people"][0]["state"] == "SILENT"
    assert "cfo@" not in json.dumps(body)


def _seen(body):
    return {"people": [{"id": p["id"], "role": p["role"]} for p in body["people"]]}


class TestAccessReview:
    def test_confirm(self, ana, postgres_url):
        before = ana.get(REVIEWS).json()
        assert (before["is_due"], before["history"]) == (True, [])
        assert ana.post(REVIEWS, json=_seen(before)).status_code == 204
        after = ana.get(REVIEWS).json()
        assert after["is_due"] is False
        assert (after["history"][0]["reviewed_by"], after["history"][0]["people"]) == ("Ana", 1)
        with pytest.raises(psycopg2.Error, match="cannot be changed"):
            execute(postgres_url, "UPDATE public.access_reviews SET people = '[]'")

    def test_a_change_in_the_meantime(self, ana):
        before = ana.get(REVIEWS).json()
        person = {"email": f"{ana.tenant.id}@example.com", "name": "Ben", "role": "admin"}
        assert ana.post("/v1/users", json=person).status_code == 201
        assert ana.post(REVIEWS, json=_seen(before)).status_code == 409
        assert ana.get(REVIEWS).json()["history"] == []

    def test_what_to_look_at(self, ana, postgres_url):
        execute(
            postgres_url,
            "UPDATE public.users SET created_at = NOW() - INTERVAL '30 days' WHERE tenant_id = %s",
            ana.tenant.id,
        )
        assert ana.get(REVIEWS).json()["people"][0]["findings"] == ["NEVER_SIGNED_IN"]
        execute(
            postgres_url,
            "UPDATE public.users SET last_login_at = NOW() - INTERVAL '91 days' "
            "WHERE tenant_id = %s",
            ana.tenant.id,
        )
        assert ana.get(REVIEWS).json()["people"][0]["findings"] == ["UNUSED"]

    def test_only_a_person_with_the_admin_role(self, ana):
        t = ana.tenant
        for role in ("revops", "admin"):
            token = _make_token(t.id, t.slug, t.schema_name, role=role)
            headers = {"Authorization": f"Bearer {token}"}
            assert ana.post(REVIEWS, json={"people": []}, headers=headers).status_code == 403
