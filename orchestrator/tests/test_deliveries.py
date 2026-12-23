"""Messages to HubSpot, Slack and email, against simulated services and a real database."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from cryptography.fernet import Fernet

from agents.proposals import Kind
from agents.runs import save_settings as save_agent_settings
from governor import experiment
from ingestion.hubspot import client as client_module
from ingestion.hubspot.client import HubSpotClient, HubSpotError, Tokens
from ingestion.hubspot.connections import ConnectionStore
from orchestrator.actions import deliveries, worker
from orchestrator.actions.hubspot import protected, publish_states
from orchestrator.actions.settings import load_settings, save_settings
from orchestrator.actions.slack import SlackConnections, alert, is_valid_signature
from orchestrator.approvals import approve
from orchestrator.decision_log import respond
from orchestrator.tests.test_approvals import ANA, propose
from pipelines.tests.test_transforms import add_account
from storage import circuit_breakers
from storage.circuit_breakers import CircuitBreaker, CircuitOpenError, CircuitState
from storage.config import StorageSettings
from storage.crypto import SecretBox

NOW = datetime.now(UTC)
MONDAY = datetime(2026, 12, 21, 9, tzinfo=UTC)


class Outside:
    """HubSpot and Slack: keeps what it receives."""

    def __init__(self) -> None:
        self.companies = {"1": {"domain": "acme.com", "hubspot_owner_id": "77"}}
        self.tasks: dict[str, dict] = {}
        self.properties: list[str] = []
        self.messages: list[dict] = []
        self.lose_answer = False
        self.slack_error: str | None = None
        self.status: int | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "slack.com":
            if self.slack_error:
                return httpx.Response(200, json={"ok": False, "error": self.slack_error})
            self.messages.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "ts": f"{len(self.messages)}.0"})
        if self.status:
            return httpx.Response(self.status)
        if path.startswith("/crm/v3/properties"):
            if request.method == "GET":
                known = path.rsplit("/", 1)[1] in self.properties
                return httpx.Response(200 if known else 404, json={})
            self.properties.append(json.loads(request.content)["name"])
            return httpx.Response(201, json={})
        body = json.loads(request.content)
        if path.endswith("/companies/search"):
            wanted = body["filterGroups"][0]["filters"][0]["values"]
            found = {i: p for i, p in self.companies.items() if p["domain"] in wanted}
        elif path.endswith("/tasks/search"):
            subject = body["filterGroups"][0]["filters"][0]["value"]
            found = {i: p for i, p in self.tasks.items() if p["hs_task_subject"] == subject}
        elif path.endswith("/companies/batch/update"):
            for item in body["inputs"]:
                self.companies[item["id"]].update(item["properties"])
            return httpx.Response(200, json={"results": [{"id": i["id"]} for i in body["inputs"]]})
        else:
            assert path.endswith("/tasks"), path
            task = str(900 + len(self.tasks))
            self.tasks[task] = {**body["properties"], "to": body["associations"][0]}
            if self.lose_answer:
                self.lose_answer = False
                return httpx.Response(504)
            return httpx.Response(201, json={"id": task})
        return httpx.Response(
            200, json={"results": [{"id": i, "properties": p} for i, p in found.items()]}
        )


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    async def _no_wait(_):
        return None

    monkeypatch.setattr(client_module.asyncio, "sleep", _no_wait)
    monkeypatch.setattr(circuit_breakers, "_REGISTRY", {})


@pytest.fixture
async def outside(pg_pool, postgres_url, tenant_db):
    """A tenant connected to both services, and a worker."""
    fake = Outside()
    settings = StorageSettings(
        database_url=postgres_url,
        encryption_key=Fernet.generate_key().decode(),
        smtp_host="mail.test",
    )
    secrets = SecretBox(settings.encryption_key)
    tenant = tenant_db.tenant
    await ConnectionStore(pg_pool, secrets).save(
        tenant.id, Tokens("t", "r", NOW + timedelta(hours=1), f"hub-{tenant.slug}", ())
    )
    slack = SlackConnections(pg_pool, secrets)
    await slack.save(tenant.id, f"T-{tenant.slug}", "Acme", "xoxb")
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        fake.sender = worker.Sender(pg_pool, http, settings)
        fake.slack = slack
        yield fake


async def _turn_on(db, **choices):
    async with db.transaction() as conn:
        await save_settings(
            conn,
            **{
                "slack_channel": "C1234567",
                "slack_alerts": False,
                "slack_summary": False,
                "summary_user_ids": [],
                "hubspot_tasks": False,
                "hubspot_state": False,
                "updated_by": "Ana",
                **choices,
            },
        )


async def _action(db, account, kind="DEAL_REVIEW", domain="acme.com"):
    async with db.transaction() as conn:
        return str(
            await conn.fetchval(
                """
                INSERT INTO next_best_actions (account_id, account_domain, action_type, priority,
                    rationale, expires_at, created_at)
                VALUES ($1, $2, $3::text::nba_action_type, 2, 'Risk <high> & rising', $4,
                        clock_timestamp()) RETURNING id
                """,
                account,
                domain,
                kind,
                NOW + timedelta(days=2),
            )
        )


async def _deliveries(db):
    async with db.acquire() as conn:
        return [dict(r) for r in await conn.fetch("SELECT * FROM action_deliveries")]


async def _soon():
    return datetime.now(UTC) + timedelta(seconds=1)


class TestTasks:
    async def test_accepted_action_becomes_one_task(self, tenant_db, outside):
        account, _ = await add_account(tenant_db)
        await _turn_on(tenant_db, hubspot_tasks=True)
        action = await _action(tenant_db, account)
        await outside.sender.run(tenant_db)
        assert outside.tasks == {}  # nobody accepted it
        async with tenant_db.transaction() as conn:
            await respond(conn, action, "ACCEPTED", "Ana")
        for _ in range(3):
            await outside.sender.run(tenant_db, await _soon())
        (task,) = outside.tasks.values()
        assert task["hubspot_owner_id"] == "77"
        assert task["to"]["to"]["id"] == "1"
        assert "Accepted by Ana" in task["hs_task_body"]
        assert (await _deliveries(tenant_db))[0]["external_id"] == "900"

    async def test_lost_answer_does_not_create_a_second_task(self, tenant_db, outside):
        account, _ = await add_account(tenant_db)
        await _turn_on(tenant_db, hubspot_tasks=True)
        action = await _action(tenant_db, account)
        async with tenant_db.transaction() as conn:
            await respond(conn, action, "ACCEPTED", "Ana")
        outside.lose_answer = True
        await outside.sender.run(tenant_db, await _soon())
        assert (await _deliveries(tenant_db))[0]["state"] == "PENDING"
        await outside.sender.run(tenant_db, NOW + timedelta(hours=1))
        assert len(outside.tasks) == 1
        assert (await _deliveries(tenant_db))[0]["state"] == "SENT"

    async def test_unknown_company_is_tried_again_and_then_given_up(self, tenant_db, outside):
        account, _ = await add_account(tenant_db)
        await _turn_on(tenant_db, hubspot_tasks=True)
        outside.companies.clear()
        async with tenant_db.transaction() as conn:
            await respond(conn, await _action(tenant_db, account), "ACCEPTED", "Ana")
        for i in range(deliveries.MAX_ATTEMPTS):
            assert (await _deliveries(tenant_db) or [{"state": "PENDING"}])[0]["state"] == "PENDING"
            await outside.sender.run(tenant_db, NOW + timedelta(hours=3 * i + 1))
        (delivery,) = await _deliveries(tenant_db)
        assert delivery["state"] == "FAILED"
        assert "no company" in delivery["error"]


class TestAgentTasks:
    async def _approved(self, db):
        account, _ = await add_account(db)
        content = {"title": "Deal review", "items": ["Who decides <now>?"]}
        key, digest = await propose(db, Kind.CRM_TASK, content, account)
        return key, digest

    async def _result(self, db, key):
        async with db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT state, result::text AS result FROM agent_proposals WHERE id = $1::uuid", key
            )
        return row["state"], json.loads(row["result"])

    async def test_only_an_approved_task_is_created_and_only_once(self, tenant_db, outside):
        key, digest = await self._approved(tenant_db)
        await outside.sender.run(tenant_db, await _soon())
        assert outside.tasks == {}
        await approve(tenant_db, key, digest, ANA)
        outside.lose_answer = True
        await outside.sender.run(tenant_db, await _soon())
        await outside.sender.run(tenant_db, NOW + timedelta(hours=1))
        (task,) = outside.tasks.values()
        assert "Who decides &lt;now&gt;?" in task["hs_task_body"]
        assert await self._result(tenant_db, key) == ("done", {"task_id": "900"})

    async def test_level_two_creates_it_without_a_person(self, tenant_db, outside):
        key, _ = await self._approved(tenant_db)
        async with tenant_db.transaction() as conn:
            await save_agent_settings(conn, True, Decimal(20), "Ana", {"CRM_TASK": 2})
        await outside.sender.run(tenant_db, await _soon())
        assert (await self._result(tenant_db, key))[0] == "done"

    async def test_failure_is_shown(self, tenant_db, outside):
        key, digest = await self._approved(tenant_db)
        await approve(tenant_db, key, digest, ANA)
        outside.status = 403
        await outside.sender.run(tenant_db, await _soon())
        state, result = await self._result(tenant_db, key)
        assert state == "failed"
        assert "403" in result["error"]


class TestCompanyStatus:
    async def _pause(self, db, account, hours):
        async with db.transaction() as conn:
            await conn.execute(
                "INSERT INTO account_cooldowns (entity_type, entity_id, account_domain, severity, "
                "expires_at) VALUES ('account', $1, 'acme.com', 'HIGH', $2)",
                account,
                NOW + timedelta(hours=hours),
            )

    async def test_pause_appears_and_ends_without_manual_action(self, tenant_db, outside):
        account, _ = await add_account(tenant_db)
        await _turn_on(tenant_db, hubspot_state=True)
        await self._pause(tenant_db, account, 5)
        await outside.sender.run(tenant_db)
        assert outside.companies["1"]["harmoni_outreach_status"] == "PAUSED"
        assert "harmoni_outreach_status" in outside.properties

        client = await outside.sender._hubspot_client(tenant_db.tenant)
        assert await publish_states(tenant_db, client, True) == 0  # nothing changed
        assert await publish_states(tenant_db, client, True, NOW + timedelta(hours=6)) == 1
        assert outside.companies["1"]["harmoni_outreach_status"] == "AVAILABLE"
        assert outside.companies["1"]["harmoni_paused_until"] == ""

    async def test_turning_it_off_clears_the_values(self, tenant_db, outside):
        """An old "Paused" would stop the customer's workflows forever."""
        account, _ = await add_account(tenant_db)
        await _turn_on(tenant_db, hubspot_state=True)
        await self._pause(tenant_db, account, 5)
        await outside.sender.run(tenant_db)
        await _turn_on(tenant_db)
        await outside.sender.run(tenant_db)
        assert outside.companies["1"]["harmoni_outreach_status"] == ""

    async def test_comparison_group_has_no_status(self, tenant_db, outside):
        for i in range(4):
            outside.companies[str(10 + i)] = {"domain": f"c{i}.com"}
            await add_account(tenant_db, f"c{i}.com", members=0)
        await _turn_on(tenant_db, hubspot_state=True)
        async with tenant_db.transaction() as conn:
            await experiment.start(conn, "Pilot", 0.5, "Ana")
        await outside.sender.run(tenant_db)
        shown = [c for c in outside.companies.values() if c.get("harmoni_outreach_status")]
        assert len(shown) == 2

    async def test_missing_company_is_looked_for_again_after_a_day(self, tenant_db, outside):
        await add_account(tenant_db, "new.com", members=0)
        client = await outside.sender._hubspot_client(tenant_db.tenant)
        assert await publish_states(tenant_db, client, True, NOW) == 0
        outside.companies["5"] = {"domain": "new.com"}
        assert await publish_states(tenant_db, client, True, NOW + timedelta(hours=1)) == 0
        assert await publish_states(tenant_db, client, True, NOW + timedelta(hours=25)) == 1


class TestSlack:
    async def test_alert_once_with_escaped_text(self, tenant_db, outside):
        account, _ = await add_account(tenant_db)
        old = await _action(tenant_db, account)
        await _turn_on(tenant_db, slack_alerts=True)
        await _action(tenant_db, account, "NURTURE")
        new = await _action(tenant_db, account, "EXEC_ESCALATION")
        for _ in range(2):
            await outside.sender.run(tenant_db, await _soon())
        (message,) = outside.messages  # not the old one, and not a routine action
        assert message["channel"] == "C1234567"
        assert old not in str(message)
        assert message["blocks"][1]["block_id"] == f"action:{new}"
        assert "Risk &lt;high&gt; &amp; rising" in message["blocks"][0]["text"]["text"]

    async def test_removed_app_needs_a_new_connection(self, tenant_db, outside):
        account, _ = await add_account(tenant_db)
        await _turn_on(tenant_db, slack_alerts=True)
        await _action(tenant_db, account)
        outside.slack_error = "token_revoked"
        await outside.sender.run(tenant_db, await _soon())
        status = await outside.slack.status(tenant_db.tenant.id)
        assert status["status"] == "NEEDS_RECONNECT"

    def test_buttons(self):
        row = {"id": "1", "account_domain": "a.com", "action_type": "COOLDOWN", "rationale": "x"}
        accept, reject = alert(row, "https://app")[1][1]["elements"]
        assert accept["value"] == "ACCEPTED"
        assert len(reject["options"]) == 5

    def test_signature_of_the_documentation(self, monkeypatch):
        """The worked example that Slack publishes."""
        from orchestrator.actions import slack

        monkeypatch.setattr(slack.time, "time", lambda: 1531420618)
        body = (
            b"token=xyzz0WbapA4vBCDEFasx0q6G&team_id=T1DC2JH3J&team_domain=testteamnow"
            b"&channel_id=G8PSS9T3V&channel_name=foobar&user_id=U2CERLKJA&user_name=roadrunner"
            b"&command=%2Fwebhook-collect&text=&response_url=https%3A%2F%2Fhooks.slack.com"
            b"%2Fcommands%2FT1DC2JH3J%2F397700885554%2F96rGlfmibIGlgcZRskXaIFfN"
            b"&trigger_id=398738663015.47445629121.803a0bc887a14d10d2c447fce8b6703c"
        )
        key = "8f742231b10e8888abcd99yyyzzz85a5"
        good = "v0=a2114d57b48eac39b9ad189dd8316235a7b4a8d21a10bd27519666489c69b503"
        assert is_valid_signature(key, body, "1531420618", good)
        assert not is_valid_signature(key, body + b"x", "1531420618", good)
        assert not is_valid_signature("", body, "1531420618", good)
        monkeypatch.setattr(slack.time, "time", lambda: 1531420618 + 301)
        assert not is_valid_signature(key, body, "1531420618", good)


class TestSummary:
    async def test_one_message_per_week_and_person(self, tenant_db, outside, pg_pool, monkeypatch):
        mails = []

        async def _mail(settings, recipient, subject, text):
            mails.append((recipient, text))

        monkeypatch.setattr(worker, "send_email", _mail)
        user = await pg_pool.fetchval(
            "INSERT INTO public.users (tenant_id, email, name, role) "
            "VALUES ($1::uuid, $2, 'Ana', 'admin') RETURNING id::text",
            tenant_db.tenant.id,
            f"ana@{tenant_db.tenant.slug}.com",
        )
        await _turn_on(tenant_db, slack_summary=True, summary_user_ids=[user])
        # The queue's clock decides what is due, and the rows are due from now on
        async with tenant_db.transaction() as conn:
            choices = await load_settings(conn)
            for _ in range(2):
                await deliveries.enqueue(conn, choices, MONDAY)
            await deliveries.enqueue(conn, choices, MONDAY - timedelta(hours=3))
            await deliveries.enqueue(conn, choices, MONDAY + timedelta(days=1))
        assert {d["key"].split(":")[0] for d in await _deliveries(tenant_db)} == {"2026-12-14"}
        await outside.sender.run(tenant_db, await _soon())
        assert len(outside.messages) == 1
        assert [m[0] for m in mails] == [f"ana@{tenant_db.tenant.slug}.com"]
        assert "week of 14 December 2026" in mails[0][1]


class TestCircuitBreaker:
    async def test_only_an_outage_opens_it(self):
        breaker = CircuitBreaker("x", failure_threshold=2)

        def failing(status):
            async def _call():
                raise HubSpotError("no", status)

            return _call

        for status in (403, 404, 429):
            for _ in range(3):
                with pytest.raises(HubSpotError):
                    await protected(failing(status), breaker)
        assert breaker.state == CircuitState.CLOSED
        for _ in range(2):
            with pytest.raises(HubSpotError):
                await protected(failing(503), breaker)
        with pytest.raises(CircuitOpenError):
            await protected(failing(503), breaker)

    async def test_recovers(self):
        breaker = CircuitBreaker("x", failure_threshold=1, recovery_timeout=0)

        async def _fail():
            raise RuntimeError

        async def _work():
            return 1

        with pytest.raises(RuntimeError):
            await breaker(_fail)()
        assert breaker.is_open
        assert [await breaker(_work)() for _ in range(2)] == [1, 1]
        assert breaker.state == CircuitState.CLOSED


async def test_create_is_never_repeated_by_the_client():
    calls = []

    def _handler(request):
        calls.append(request)
        return httpx.Response(502)

    async def _token(renew):
        return "t"

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http:
        with pytest.raises(HubSpotError):
            await HubSpotClient(http, _token).create("tasks", {}, [])
    assert len(calls) == 1
