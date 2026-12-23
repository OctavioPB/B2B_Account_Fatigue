"""HubSpot connection and sync, against a simulated HubSpot and a real PostgreSQL."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet

from ingestion.connectors.crm import CRMActivityConnector
from ingestion.connectors.email import EmailEngagementConnector
from ingestion.hubspot import client as client_module
from ingestion.hubspot import mapping, worker
from ingestion.hubspot.client import HubSpotClient, HubSpotError, HubSpotOAuth, is_valid_signature
from ingestion.hubspot.connections import (
    ConnectionInUseError,
    ConnectionStore,
    ReconnectRequiredError,
)
from ingestion.hubspot.sync import HubSpotSync
from ingestion.service import EventProcessor
from pipelines.reports.gap import gap_report
from storage.crypto import SecretBox
from storage.tenancy import TenantDirectory

NOW = datetime.now(UTC).replace(microsecond=0)


def iso(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")


class FakeHubSpot:
    """Answers the endpoints that the client uses, including the search filters."""

    def __init__(self) -> None:
        self.objects: dict[str, dict[str, dict]] = {}
        self.links: dict[tuple[str, str], dict[str, list[str]]] = {}
        self.marketing: list[dict] = []
        self.searches: list[dict] = []
        self.fail: dict[str, int] = {}  # path fragment -> status
        self.grants = 0
        self.refuse_grants = False
        self.valid_token = "token-0"

    def add(self, kind: str, object_id: str, modified: float = 1, **properties: str) -> None:
        key = "lastmodifieddate" if kind == "contacts" else "hs_lastmodifieddate"
        self.objects.setdefault(kind, {})[object_id] = {
            "hs_object_id": object_id,
            key: iso(modified),
            **properties,
        }

    def link(self, source: str, target: str, source_id: str, *ids: str) -> None:
        self.links.setdefault((source, target), {})[source_id] = list(ids)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/token"):
            if self.refuse_grants:
                return httpx.Response(400, json={"message": "BAD_REFRESH_TOKEN"})
            self.grants += 1
            self.valid_token = f"token-{self.grants}"
            body = {
                "access_token": self.valid_token,
                "refresh_token": "refresh",
                "expires_in": 1800,
                "hub_id": 42,
                "scopes": ["oauth"],
            }
            return httpx.Response(200, json=body)
        if request.headers["Authorization"] != f"Bearer {self.valid_token}":
            return httpx.Response(401)
        for fragment, status in self.fail.items():
            if fragment in path:
                return httpx.Response(status)
        if path == "/email/public/v1/events":
            return httpx.Response(200, json={"events": self.marketing, "hasMore": False})
        parts = path.strip("/").split("/")
        body = json.loads(request.content)
        if path.startswith("/crm/associations"):
            links = self.links.get((parts[3], parts[4]), {})
            results = [
                {"from": {"id": i["id"]}, "to": [{"toObjectId": t} for t in links[i["id"]]]}
                for i in body["inputs"]
                if i["id"] in links
            ]
            return httpx.Response(200, json={"results": results})
        stored = self.objects.get(parts[3], {})
        if path.endswith("/batch/read"):
            found = [i["id"] for i in body["inputs"] if i["id"] in stored]
            return httpx.Response(
                207, json={"results": [{"id": i, "properties": stored[i]} for i in found]}
            )
        self.searches.append({"type": parts[3], **body})
        matches = [
            i
            for i, p in stored.items()
            if any(all(self._match(p, f) for f in g["filters"]) for g in body["filterGroups"])
        ]
        page = sorted(matches, key=int)[: body["limit"]]
        return httpx.Response(
            200, json={"results": [{"id": i, "properties": stored[i]} for i in page]}
        )

    @staticmethod
    def _match(properties: dict, condition: dict) -> bool:
        actual, wanted = properties.get(condition["propertyName"]), condition["value"]
        if actual is None:
            return False
        if condition["operator"] == "EQ":
            return actual == wanted
        a, b = mapping.to_ms(actual), int(wanted)
        if a is None:
            return False
        return {"GT": a > b, "GTE": a >= b, "LTE": a <= b}[condition["operator"]]


class DirectPublisher:
    """Runs the connectors and the consumer without Kafka."""

    def __init__(self, pool, tenant_id: str) -> None:
        self._processor = EventProcessor(TenantDirectory(pool))
        self._tenant_id = tenant_id
        self.results: list[str] = []
        self.fail_after: int | None = None

    async def publish(self, kind: str, events: list[dict]) -> None:
        if self.fail_after is not None:
            if self.fail_after == 0:
                raise RuntimeError("Kafka is down")
            self.fail_after -= 1
        connector = {"crm": CRMActivityConnector, "email": EmailEngagementConnector}[kind](None)
        for event in events:
            domain, normalized = connector.normalize({**event, "tenant_id": self._tenant_id})
            if domain:
                self.results.append(await self._processor.process(connector.topic.name, normalized))


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(client_module, "_SEARCH_INTERVAL", 0)

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(client_module.asyncio, "sleep", no_sleep)


@pytest.fixture
def hubspot():
    fake = FakeHubSpot()
    fake.add("companies", "900", domain="acme.com", name="Acme")
    fake.add(
        "contacts",
        "1",
        email="cfo@acme.com",
        firstname="Ana",
        jobtitle="CFO",
        associatedcompanyid="900",
        num_associated_deals="1",
    )
    # Writes from a personal address, but HubSpot knows the company
    fake.add("contacts", "2", email="bo@gmail.com", jobtitle="CTO", associatedcompanyid="900")
    fake.add("contacts", "3", email="reader@newsletter-only.com")
    fake.add(
        "deals",
        "50",
        dealstage="proposal",
        amount="1000",
        amount_in_home_currency="1200",
        closedate=iso(-30),
        hs_is_closed="false",
        createdate=iso(200),
    )
    fake.link("deals", "companies", "50", "900")
    fake.add("emails", "10", hs_timestamp=iso(5), hs_email_direction="EMAIL", hubspot_owner_id="77")
    fake.link("emails", "contacts", "10", "1", "2")
    fake.add("emails", "11", hs_timestamp=iso(4), hs_email_direction="INCOMING_EMAIL")
    fake.link("emails", "contacts", "11", "1")
    fake.add(
        "meetings",
        "20",
        hs_timestamp=iso(2),
        hs_createdate=iso(6),
        hs_meeting_start_time=iso(2),
        hs_meeting_outcome="COMPLETED",
    )
    fake.link("meetings", "contacts", "20", "1")
    fake.marketing = [
        {
            "id": f"m-{i}",
            "type": kind,
            "recipient": recipient,
            "created": int((NOW - timedelta(days=3)).timestamp() * 1000) + i * 60_000,
            "sentBy": {"id": "m-0"},
        }
        for i, (kind, recipient) in enumerate(
            [
                ("SENT", "cfo@acme.com"),
                ("CLICK", "cfo@acme.com"),
                ("DEFERRED", "cfo@acme.com"),
                ("SENT", "reader@newsletter-only.com"),
            ]
        )
    ]
    return fake


@pytest.fixture
async def api(hubspot):
    async def token(renew: bool) -> str:
        return hubspot.valid_token

    async with httpx.AsyncClient(transport=httpx.MockTransport(hubspot)) as http:
        yield HubSpotClient(http, token)


async def rows(db, query: str):
    async with db.acquire() as conn:
        return [tuple(r) for r in await conn.fetch(query)]


TOUCHES = "SELECT touch_type, COUNT(*) FROM fct_outreach_touch GROUP BY 1 ORDER BY 1"


class TestSync:
    async def test_import_fills_contact_history_committee_and_deals(
        self, pg_pool, tenant_db, api, hubspot
    ):
        publisher = DirectPublisher(pg_pool, tenant_db.tenant.id)
        await HubSpotSync(tenant_db, api, publisher).run(NOW)
        assert dict(await rows(tenant_db, TOUCHES)) == {
            "EMAIL_SENT": 3,  # two people on one email, and one marketing email
            "EMAIL_CLICKED": 1,
            "EMAIL_REPLIED": 1,
            "MEETING_BOOKED": 1,
            "MEETING_HELD": 1,
        }
        assert await rows(tenant_db, "SELECT domain FROM accounts") == [("acme.com",)]
        deals = await rows(
            tenant_db, "SELECT external_id, stage, amount_usd::int, result FROM v_current_deals"
        )
        assert deals == [("50", "proposal", 1200, "OPEN")]

    async def test_report_needs_only_the_import(self, pg_pool, tenant_db, api):
        """The sender is known from the activity's owner. No score or model exists yet."""
        await HubSpotSync(tenant_db, api, DirectPublisher(pg_pool, tenant_db.tenant.id)).run(NOW)
        senders = "SELECT DISTINCT sender_ref FROM fct_outreach_touch WHERE sender_ref IS NOT NULL"
        assert await rows(tenant_db, senders) == [("77",)]
        report = await gap_report(tenant_db, NOW)
        assert report["accounts"] == 1
        assert report["coverage"]["contacts"] >= 3

    async def test_repeated_sync_reads_only_changes_and_adds_nothing(
        self, pg_pool, tenant_db, api, hubspot
    ):
        publisher = DirectPublisher(pg_pool, tenant_db.tenant.id)
        await HubSpotSync(tenant_db, api, publisher).run(NOW)
        before = await rows(tenant_db, TOUCHES)
        publisher.results.clear()
        hubspot.add("deals", "50", 0, dealstage="won", hs_is_closed="true", hs_is_closed_won="true")
        later = NOW + timedelta(minutes=1)
        counts = await HubSpotSync(tenant_db, api, publisher).run(later)
        assert (counts["deals"], counts["emails"]) == (1, 0)
        assert await rows(tenant_db, TOUCHES) == before
        assert await rows(tenant_db, "SELECT result FROM v_current_deals") == [("WON",)]

    async def test_interrupted_import_continues_from_the_saved_page(
        self, pg_pool, tenant_db, api, hubspot, monkeypatch
    ):
        from ingestion.hubspot import sync

        monkeypatch.setattr(client_module, "PAGE_SIZE", 2)
        monkeypatch.setattr(sync, "PAGE_SIZE", 2)
        for i in range(30, 37):
            hubspot.add("calls", str(i), hs_timestamp=iso(1), hs_call_direction="OUTBOUND")
            hubspot.link("calls", "contacts", str(i), "1")
        publisher = DirectPublisher(pg_pool, tenant_db.tenant.id)
        # deals, contacts, emails (one full page and an empty one), then one page of calls
        publisher.fail_after = 4
        with pytest.raises(RuntimeError):
            await HubSpotSync(tenant_db, api, publisher).run(NOW)
        hubspot.searches.clear()
        publisher.fail_after = None
        await HubSpotSync(tenant_db, api, publisher).run(NOW + timedelta(hours=1))
        first = next(s for s in hubspot.searches if s["type"] == "calls")
        assert first["filterGroups"][0]["filters"][0]["value"] != "0"
        assert dict(await rows(tenant_db, TOUCHES))["CALL"] == 7

    async def test_missing_marketing_permission_does_not_fail_the_sync(
        self, pg_pool, tenant_db, api, hubspot
    ):
        hubspot.fail["/email/public"] = 403
        publisher = DirectPublisher(pg_pool, tenant_db.tenant.id)
        counts = await HubSpotSync(tenant_db, api, publisher).run(NOW)
        assert counts["emails"] == 2

    async def test_one_failing_type_is_reported_after_the_others(
        self, pg_pool, tenant_db, api, hubspot
    ):
        hubspot.fail["/calls/"] = 400
        publisher = DirectPublisher(pg_pool, tenant_db.tenant.id)
        with pytest.raises(HubSpotError, match="calls"):
            await HubSpotSync(tenant_db, api, publisher).run(NOW)
        assert dict(await rows(tenant_db, TOUCHES))["MEETING_HELD"] == 1
        state = dict(await rows(tenant_db, "SELECT object_type, status FROM import_progress"))
        assert (state["calls"], state["meetings"]) == ("FAILED", "DONE")


class TestMapping:
    @pytest.mark.parametrize(
        ("spec", "properties"),
        [
            ("emails", {"hs_email_direction": "EMAIL", "hs_email_status": "SCHEDULED"}),
            ("emails", {"hs_email_direction": "FORWARDED_EMAIL"}),
            ("calls", {"hs_call_status": "CANCELED"}),
            ("meetings", {"hs_meeting_outcome": "CANCELED", "hs_createdate": iso(1)}),
            ("communications", {"hs_communication_channel_type": "SMS"}),
        ],
    )
    def test_what_nobody_received_is_not_a_contact(self, spec, properties):
        found = next(s for s in mapping.OBJECTS if s.name == spec)
        record = {"id": "1", "properties": {"hs_timestamp": iso(1), **properties}}
        assert mapping.engagement_events(found, record, [{"contact_id": "1"}]) == []

    def test_no_message_content_is_requested(self):
        requested = " ".join(p for spec in mapping.OBJECTS for p in spec.properties)
        for word in ("subject", "body", "text", "html", "title_", "notes"):
            assert word not in requested

    def test_unsubscribe_is_read_from_a_status_change(self):
        event = {"id": "1", "type": "STATUSCHANGE", "recipient": "A@b.com"}
        assert mapping.marketing_event(event) is None
        changed = mapping.marketing_event({**event, "portalSubscriptionStatus": "UNSUBSCRIBED"})
        assert changed is not None
        assert (changed["event_type"], changed["recipient_email"]) == ("unsubscribe", "a@b.com")


@pytest.fixture
async def connected(pg_pool, tenant_db, hubspot):
    # One test server, so a HubSpot account id must be free again after each test
    box = SecretBox(Fernet.generate_key().decode())
    store = ConnectionStore(pg_pool, box)
    async with httpx.AsyncClient(transport=httpx.MockTransport(hubspot)) as http:
        oauth = HubSpotOAuth(http, "id", "secret", "https://app/cb")
        await store.save(tenant_db.tenant.id, await oauth.exchange("code"))
        yield store, oauth, http
    await pg_pool.execute("DELETE FROM public.crm_connections")


class TestConnection:
    async def test_tokens_are_encrypted_and_not_returned(self, pg_pool, tenant_db, connected):
        store, *_ = connected
        stored = await pg_pool.fetchval("SELECT access_token FROM public.crm_connections")
        assert "token-1" not in stored
        assert "token" not in " ".join(await store.status(tenant_db.tenant.id))

    async def test_expiring_token_is_refreshed_once(self, pg_pool, connected, hubspot):
        import asyncio

        store, oauth, _ = connected
        row = await pg_pool.fetchrow("SELECT id FROM public.crm_connections")
        assert await store.access_token(row["id"], oauth) == "token-1"
        await pg_pool.execute("UPDATE public.crm_connections SET token_expires_at = NOW()")
        found = await asyncio.gather(*(store.access_token(row["id"], oauth) for _ in range(5)))
        assert set(found) == {"token-2"}
        assert hubspot.grants == 2

    async def test_refused_refresh_asks_the_user_to_reconnect(
        self, pg_pool, tenant_db, connected, hubspot
    ):
        store, oauth, _ = connected
        hubspot.refuse_grants = True
        connection = await pg_pool.fetchval("SELECT id FROM public.crm_connections")
        with pytest.raises(ReconnectRequiredError):
            await store.access_token(connection, oauth, renew=True)
        assert (await store.status(tenant_db.tenant.id))["status"] == "NEEDS_RECONNECT"

    async def test_account_of_another_tenant_is_refused(self, connected, make_tenant):
        store, oauth, _ = connected
        with pytest.raises(ConnectionInUseError):
            await store.save(make_tenant().id, await oauth.exchange("code"))

    async def test_worker_syncs_each_due_connection_once(
        self, pg_pool, tenant_db, connected, monkeypatch
    ):
        store, oauth, http = connected
        monkeypatch.setattr(
            worker, "KafkaPublisher", lambda _, tenant: DirectPublisher(pg_pool, tenant)
        )
        directory = TenantDirectory(pg_pool)
        assert await worker.sync_one(store, directory, oauth, http, None) is True
        assert await worker.sync_one(store, directory, oauth, http, None) is False
        state = await store.status(tenant_db.tenant.id)
        assert state["last_sync_error"] is None
        assert state["last_synced_at"] is not None
        # A notification from HubSpot makes it due again
        assert await store.request_sync(["42", "unknown"]) == 1
        assert await worker.sync_one(store, directory, oauth, http, None) is True

    async def test_disconnect_deletes_the_tokens(self, pg_pool, tenant_db, connected):
        store, *_ = connected
        assert await store.disconnect(tenant_db.tenant.id) is True
        row = await pg_pool.fetchrow("SELECT * FROM public.crm_connections")
        assert (row["access_token"], row["refresh_token"]) == ("", "")
        assert await store.claim_due() is None


def test_webhook_signature():
    now = str(int(time.time() * 1000))
    url, body = "https://api.example.com/hook?a=b%3Ac", b'[{"portalId":1}]'

    def sign(timestamp: str) -> str:
        source = b"POST" + b"https://api.example.com/hook?a=b:c" + body + timestamp.encode()
        return base64.b64encode(hmac.new(b"s", source, hashlib.sha256).digest()).decode()

    assert is_valid_signature("s", url, body, now, sign(now))
    assert not is_valid_signature("s", url, body + b" ", now, sign(now))
    assert not is_valid_signature("", url, body, now, sign(now))
    old = str(int(time.time() * 1000) - 301_000)
    assert not is_valid_signature("s", url, body, old, sign(old))
