"""Brief requests, settings and feedback."""

from __future__ import annotations

import asyncio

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


def test_roles(ana):
    viewer = {"Authorization": f"Bearer {_make_token(ana.tenant.id, role='viewer')}"}
    assert ana.get(BRIEF, headers=viewer).status_code == 200
    assert ana.post(BRIEF, headers=viewer).status_code == 403
    body = {"is_enabled": True, "monthly_budget_usd": 5}
    assert ana.put("/v1/agents/settings", json=body, headers=viewer).status_code == 403


def test_unknown_account(ana):
    assert ana.get("/v1/accounts/nobody.com/brief").status_code == 404
