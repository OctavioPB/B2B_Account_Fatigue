"""Webhook outbox against a real PostgreSQL."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet

from api.db.webhooks import WebhookRepository
from api.webhooks import outbox
from api.webhooks.dispatcher import _sign_payload
from storage.crypto import SecretBox

KEY = Fernet.generate_key().decode()
BOX = SecretBox(KEY)


class Receiver:
    """A webhook endpoint that answers with the given status."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, text="answer")


@pytest.fixture
def public_host(monkeypatch):
    async def allow(url: str) -> bool:
        return True

    monkeypatch.setattr(outbox, "is_public_url", allow)


@pytest.fixture
async def webhook(pg_pool, tenant_db):
    return await WebhookRepository(pg_pool, tenant_db.tenant.id).create(
        "https://hooks.example.com/h", None, ["nba.created", "fatigue.high"], BOX.encrypt("s3cret")
    )


async def add_decision(db, when=None):
    when = when or datetime.now(UTC) + timedelta(seconds=1)
    async with db.acquire() as conn:
        account = await conn.fetchval(
            "INSERT INTO accounts (domain) VALUES ('acme.com') RETURNING id"
        )
        for minutes in (0, 30):  # HIGH twice in a row is one change
            await conn.execute(
                """
                INSERT INTO account_fatigue_scores
                    (account_id, account_domain, score, severity, components, computed_at)
                VALUES ($1, 'acme.com', 70, 'HIGH', '{}', $2)
                """,
                account,
                when + timedelta(minutes=minutes),
            )
        await conn.execute(
            """
            INSERT INTO next_best_actions (account_id, account_domain, action_type, priority,
                                           rationale, expires_at, created_at)
            VALUES ($1, 'acme.com', 'COOLDOWN', 2, 'High fatigue', NOW() + INTERVAL '1 day', $2)
            """,
            account,
            when,
        )


async def deliver(pool, receiver):
    async with httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as client:
        return await outbox.deliver_due(pool, BOX, client)


async def make_due(pool, tenant_db):
    await pool.execute(
        "UPDATE public.webhook_delivery_log SET next_attempt_at = NOW() WHERE tenant_id = $1::uuid",
        tenant_db.tenant.id,
    )


async def test_each_change_is_delivered_once_and_signed(pg_pool, tenant_db, webhook, public_host):
    await add_decision(tenant_db)
    assert await outbox.enqueue_events(pg_pool, tenant_db) == 2
    assert await outbox.enqueue_events(pg_pool, tenant_db) == 0
    receiver = Receiver()
    assert (await deliver(pg_pool, receiver))["success"] == 2
    assert (await deliver(pg_pool, receiver))["success"] == 0
    for request in receiver.requests:
        assert request.headers["X-Harmoni-Signature"] == _sign_payload(request.content, "s3cret")
    bodies = [json.loads(r.content) for r in receiver.requests]
    assert {b["event"] for b in bodies} == {"nba.created", "fatigue.high"}
    assert all(b["data"]["account_domain"] == "acme.com" for b in bodies)


async def test_failure_is_retried_later_and_then_given_up(
    pg_pool, tenant_db, webhook, public_host, monkeypatch
):
    monkeypatch.setattr(outbox, "MAX_ATTEMPTS", 2)
    await add_decision(tenant_db)
    await outbox.enqueue_events(pg_pool, tenant_db)
    receiver = Receiver(500)
    assert (await deliver(pg_pool, receiver))["retrying"] == 2
    assert sum((await deliver(pg_pool, receiver)).values()) == 0  # not due yet
    await make_due(pg_pool, tenant_db)
    assert (await deliver(pg_pool, receiver))["failed"] == 2
    log = await WebhookRepository(pg_pool, tenant_db.tenant.id).deliveries(10)
    assert {(d["status"], d["http_status"], d["attempt_count"]) for d in log} == {
        ("failed", 500, 2)
    }


async def test_changes_before_registration_are_not_sent(pg_pool, tenant_db, webhook):
    await add_decision(tenant_db, datetime.now(UTC) - timedelta(hours=5))
    assert await outbox.enqueue_events(pg_pool, tenant_db) == 0


async def test_removed_webhook_receives_nothing(pg_pool, tenant_db, webhook, public_host):
    await add_decision(tenant_db)
    await outbox.enqueue_events(pg_pool, tenant_db)
    await WebhookRepository(pg_pool, tenant_db.tenant.id).deactivate(webhook["id"])
    receiver = Receiver()
    assert (await deliver(pg_pool, receiver))["failed"] == 2
    assert receiver.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/x",
        "https://169.254.169.254/latest",
        "https://10.0.0.5/",
        "https://[::1]/",
    ],
)
async def test_internal_addresses_are_blocked(url):
    assert await outbox.is_public_url(url) is False


async def test_public_address_is_allowed():
    assert await outbox.is_public_url("https://8.8.8.8/x") is True


async def test_worker_delivers_until_stopped(
    pg_pool, tenant_db, webhook, public_host, monkeypatch, test_settings
):
    import asyncio

    from api import worker

    settings = test_settings.model_copy(update={"encryption_key": KEY})
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "_IDLE_SECONDS", 0.05)
    receiver = Receiver()
    original = httpx.AsyncClient
    monkeypatch.setattr(
        worker.httpx,
        "AsyncClient",
        lambda **kw: original(transport=httpx.MockTransport(receiver), **kw),
    )
    await add_decision(tenant_db)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    for _ in range(100):
        if len(receiver.requests) == 2:
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 5)
    assert len(receiver.requests) == 2
