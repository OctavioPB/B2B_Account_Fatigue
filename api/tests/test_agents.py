"""Brief requests, settings and feedback."""

from __future__ import annotations

import asyncio

import psycopg2
import pytest

from agents.tests.fakes import FakeProvider, repeat_evidence
from agents.worker import run_next
from api.tests.conftest import _make_token, make_admin_token, seed_account
from storage.tenancy import TenantDatabase, create_pool

BRIEF = "/v1/accounts/acme.com/brief"


@pytest.fixture
def ana(real_client, postgres_url, make_tenant):
    tenant = make_tenant("ag")
    seed_account(postgres_url, tenant.schema_name)
    real_client.headers["Authorization"] = f"Bearer {make_admin_token(postgres_url, tenant.id)}"
    real_client.tenant, real_client.database_url = tenant, postgres_url
    yield real_client
    del real_client.headers["Authorization"]


def _sql(client, statement: str) -> None:
    conn = psycopg2.connect(client.database_url)
    with conn, conn.cursor() as cursor:
        cursor.execute(f"SET search_path TO {client.tenant.schema_name}, public")
        cursor.execute(statement)
    conn.close()


def _work(client) -> None:
    async def _run():
        pool = await create_pool(client.database_url, min_size=0, max_size=2)
        await run_next(TenantDatabase(pool, client.tenant), FakeProvider(repeat_evidence))
        await pool.close()

    asyncio.run(_run())


def test_from_request_to_feedback(ana):
    assert ana.get(BRIEF).json()["is_enabled"] is False
    assert ana.post(BRIEF).status_code == 409
    settings = {"is_enabled": True, "monthly_budget_usd": 5}
    assert ana.put("/v1/agents/settings", json=settings).status_code == 204
    assert ana.post(BRIEF).status_code == 202
    waiting = ana.get(BRIEF).json()
    assert (waiting["state"], waiting["brief"]) == ("queued", None)

    _work(ana)
    done = ana.get(BRIEF).json()
    assert done["state"] == "completed"
    known = {e["id"] for e in done["evidence"]}
    for claim in done["brief"]["changes"]:
        assert set(claim["evidence"]) <= known

    url = f"/v1/agents/runs/{done['run_id']}/feedback"
    assert ana.post(url, json={"is_useful": False, "reason": "NOTHING_NEW"}).status_code == 204
    assert ana.post(url, json={"is_useful": True}).status_code == 204
    assert ana.get(BRIEF).json()["my_feedback"] is True
    month = ana.get("/v1/agents/settings").json()
    assert month["completed"] == 1
    assert month["average_cost_usd"] == pytest.approx(month["spent_usd"])


def _allow(client, **levels) -> None:
    body = {"is_enabled": True, "monthly_budget_usd": 5, "levels": levels}
    assert client.put("/v1/agents/settings", json=body).status_code == 204


def test_levels(ana):
    kit = "/v1/accounts/acme.com/agents/consensus-kit"
    _allow(ana)
    assert ana.post(kit).status_code == 409
    _allow(ana, CONTENT_KIT=1)
    assert ana.post(kit).status_code == 202
    body = {"is_enabled": True, "monthly_budget_usd": 5, "levels": {"MESSAGE_DRAFT": 2}}
    assert ana.put("/v1/agents/settings", json=body).status_code == 422
    settings = ana.get("/v1/agents/settings").json()
    assert settings["levels"]["CONTENT_KIT"] == 1
    assert settings["max_levels"]["CRM_TASK"] == 2
    assert ana.post("/v1/accounts/acme.com/agents/unknown").status_code == 422


def test_approval_of_a_bounced_address(ana):
    _sql(
        ana,
        """
        INSERT INTO committee_members (account_id, email, title)
        SELECT id, 'gone@acme.com', 'Buyer' FROM accounts;
        INSERT INTO fct_outreach_touch (event_id, account_id, account_domain, member_id, channel,
                                        direction, touch_type, occurred_at)
        SELECT 'b', account_id, 'acme.com', id, 'EMAIL', 'INBOUND', 'BOUNCED', NOW()
        FROM committee_members WHERE email = 'gone@acme.com'
        """,
    )
    _allow(ana, COMMITTEE_UPDATE=1)
    url = "/v1/accounts/acme.com/agents/committee-coverage"
    assert ana.post(url).status_code == 202
    _work(ana)
    result = ana.get(url).json()
    assert len(result["output"]["unreachable"]) == 1
    (proposal,) = ana.get("/v1/agents/proposals").json()
    assert proposal["account_domain"] == "acme.com"
    assert "bounced" in proposal["evidence"][0]["text"]
    assert "gone@" not in str(result) + str(proposal)

    path = f"/v1/agents/proposals/{proposal['id']}"
    viewer = {"Authorization": f"Bearer {_make_token(ana.tenant.id, role='viewer')}"}
    body = {"content_hash": proposal["content_hash"]}
    assert ana.post(f"{path}/approve", json=body, headers=viewer).status_code == 403
    # A system has the role, but only a person can decide
    system = {"Authorization": f"Bearer {_make_token(ana.tenant.id)}"}
    assert ana.post(f"{path}/approve", json=body, headers=system).status_code == 403
    assert ana.post(f"{path}/approve", json={"content_hash": "0" * 64}).status_code == 409
    assert ana.post(f"{path}/approve", json=body).json()["state"] == "done"
    assert ana.post(f"{path}/reject", json={**body, "reason": "DISAGREE"}).status_code == 409
    assert ana.get("/v1/agents/proposals").json() == []
    (old,) = ana.get("/v1/agents/proposals?history=true").json()
    assert old["decision"] == "APPROVED"


def test_content_and_conclusion(ana):
    body = {"title": "Security", "body": "Data is encrypted at rest.", "departments": ["finance"]}
    key = ana.post("/v1/agents/content", json=body).json()["id"]
    assert ana.get("/v1/agents/content").json()[0]["title"] == "Security"
    assert ana.delete(f"/v1/agents/content/{key}").status_code == 204
    assert ana.delete(f"/v1/agents/content/{key}").status_code == 404
    url = f"/v1/agents/runs/{key}/conclusion"
    lost = {"decision": "CLOSE_LOST", "cause": "OTHER"}
    assert ana.post(url, json=lost).status_code == 422  # without a reason for the loss
    assert ana.post(url, json={**lost, "loss_reason": "TIMING"}).status_code == 404


def test_roles(ana):
    viewer = {"Authorization": f"Bearer {_make_token(ana.tenant.id, role='viewer')}"}
    assert ana.get(BRIEF, headers=viewer).status_code == 200
    assert ana.post(BRIEF, headers=viewer).status_code == 403
    body = {"is_enabled": True, "monthly_budget_usd": 5}
    assert ana.put("/v1/agents/settings", json=body, headers=viewer).status_code == 403


def test_unknown_account(ana):
    assert ana.get("/v1/accounts/nobody.com/brief").status_code == 404
