"""The consumer service against a real PostgreSQL and an in-memory Kafka log."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import fastavro
import pytest

from ingestion.connectors.crm import CRMActivityConnector
from ingestion.connectors.email import EmailEngagementConnector
from ingestion.connectors.web import WebAnalyticsConnector
from ingestion.connectors.webinar import WebinarAttendanceConnector
from ingestion.kafka import topics
from ingestion.kafka.config import KafkaConfig
from ingestion.kafka.consumer import ConsumedMessage
from ingestion.machine_activity import Click, detect_machine_activity
from ingestion.service import EventProcessor, IngestionService
from ingestion.writers import InvalidEventError
from storage.tenancy import TenantDirectory

SCHEMAS = Path(__file__).parent.parent / "schemas"
NOW = datetime.now(UTC).replace(microsecond=0)


def ms(when: datetime) -> int:
    return int(when.timestamp() * 1000)


def through_avro(stem: str, record: dict[str, Any]) -> dict[str, Any]:
    """Encode and decode as Kafka would, so tests see the consumer's real types."""
    schema = fastavro.schema.parse_schema(
        json.loads((SCHEMAS / f"{stem}.avsc").read_text(encoding="utf-8"))
    )
    buffer = io.BytesIO()
    fastavro.schemaless_writer(buffer, schema, record)
    buffer.seek(0)
    decoded: Any = fastavro.schemaless_reader(buffer, schema)
    return decoded


def email(kind: str, when: datetime = NOW, **fields: Any) -> dict[str, Any]:
    raw = {"recipient_email": "cfo@acme.com", "event_type": kind, "timestamp": ms(when), **fields}
    return through_avro("email_engagement", EmailEngagementConnector(MagicMock()).normalize(raw)[1])


def crm(**fields: Any) -> dict[str, Any]:
    raw = {"occurredAt": ms(NOW), **fields}
    return through_avro("crm_contact_activity", CRMActivityConnector(MagicMock()).normalize(raw)[1])


EMAIL, CRM = topics.EMAIL_ENGAGEMENT.name, topics.CRM_CONTACT_ACTIVITY.name


@pytest.fixture
def processor(pg_pool, tenant_db) -> EventProcessor:
    return EventProcessor(TenantDirectory(pg_pool), tenant_db.tenant.slug)


async def rows(db: Any, query: str) -> list[dict[str, Any]]:
    async with db.acquire() as conn:
        return [dict(r) for r in await conn.fetch(query)]


class TestProcessor:
    async def test_same_event_ten_times_is_stored_once(self, processor, tenant_db):
        event = email("sent", event_id="abc", message_id="m1")
        outcomes = [await processor.process(EMAIL, event) for _ in range(10)]
        assert outcomes == ["stored"] + ["duplicate"] * 9
        assert len(await rows(tenant_db, "SELECT 1 FROM raw_email_engagements")) == 1
        [touch] = await rows(tenant_db, "SELECT * FROM fct_outreach_touch")
        assert (touch["channel"], touch["direction"]) == ("EMAIL", "OUTBOUND")
        assert touch["member_id"] is not None
        assert touch["occurred_at"] == NOW

    async def test_repeated_webhook_gets_the_same_id(self):
        assert email("open", event_id="x")["event_id"] == email("open", event_id="x")["event_id"]
        assert email("open")["event_id"] != email("open")["event_id"]
        hook = {
            "subscriptionType": "deal.propertyChange",
            "objectId": 5,
            "portalId": 1,
            "propertyName": "amount",
            "propertyValue": "1000",
            "company_domain": "acme.com",
        }
        assert crm(**hook)["event_id"] == crm(**hook)["event_id"]
        assert crm(**hook)["event_id"] != crm(**{**hook, "objectId": 6})["event_id"]

    async def test_email_reported_by_two_tools_counts_once(self, processor, tenant_db):
        await processor.process(EMAIL, email("sent", message_id="m1"))
        await processor.process(
            CRM, crm(activity_type="EMAIL_SENT", contact_email="cfo@acme.com", message_id="m1")
        )
        assert len(await rows(tenant_db, "SELECT 1 FROM fct_outreach_touch")) == 1

    async def test_every_channel_reaches_the_contact_history(self, processor, tenant_db):
        contact = {"contact_email": "cto@acme.com"}
        await processor.process(EMAIL, email("sent"))
        for kind in ("CALL_LOGGED", "MEETING_BOOKED", "MEETING_COMPLETED", "SOCIAL_MESSAGE_SENT"):
            await processor.process(CRM, crm(activity_type=kind, event_id=kind, **contact))
        await processor.process(
            CRM, crm(activity_type="CALL_LOGGED", event_id="in", direction="INBOUND", **contact)
        )
        invite = WebinarAttendanceConnector(MagicMock()).normalize(
            {**contact, "event_type": "invitation", "webinar_id": "w", "webinar_title": "Demo"}
        )[1]
        await processor.process(
            topics.WEBINAR_ATTENDANCE.name, through_avro("webinar_attendance", invite)
        )
        found = await rows(tenant_db, "SELECT channel, direction FROM fct_outreach_touch")
        pairs = {(r["channel"], r["direction"]) for r in found}
        assert {c for c, d in pairs if d == "OUTBOUND"} == {
            "EMAIL",
            "PHONE",
            "MEETING",
            "LINKEDIN",
            "WEBINAR",
        }
        assert ("PHONE", "INBOUND") in pairs

    async def test_page_visit_is_a_signal_but_not_a_contact(self, processor, tenant_db):
        visit = WebAnalyticsConnector(MagicMock()).normalize(
            {"contact_email": "cfo@acme.com", "page_location": "https://x.io/pricing"}
        )[1]
        await processor.process(topics.WEB_PAGEVIEW.name, through_avro("web_pageview", visit))
        assert await rows(tenant_db, "SELECT 1 FROM fct_outreach_touch") == []
        [signal] = await rows(tenant_db, "SELECT * FROM v_account_signals")
        assert signal["is_high_intent"]
        assert signal["signal_strength"] == "STRONG"

    async def test_later_event_without_title_keeps_seniority(self, processor, tenant_db):
        await processor.process(
            CRM,
            crm(
                activity_type="CALL_LOGGED",
                contact_email="cfo@acme.com",
                contact_title="Chief Financial Officer",
            ),
        )
        await processor.process(EMAIL, email("open"))
        [member] = await rows(tenant_db, "SELECT * FROM committee_members")
        assert member["seniority_level"] == "C_SUITE"
        assert float(member["role_weight"]) > 0.9

    async def test_renamed_company_keeps_one_account(self, processor, tenant_db):
        await processor.process(EMAIL, email("sent"))
        async with tenant_db.acquire() as conn:
            await conn.execute(
                "INSERT INTO domain_aliases (alias_domain, canonical_domain) "
                "VALUES ('acme-old.com', 'acme.com')"
            )
        await processor.process(EMAIL, email("sent", recipient_email="cto@acme-old.com"))
        domains = await rows(tenant_db, "SELECT DISTINCT account_domain FROM fct_outreach_touch")
        assert [r["account_domain"] for r in domains] == ["acme.com"]

    async def test_deal_history_and_current_state(self, processor, tenant_db):
        base = {
            "company_domain": "acme.com",
            "deal_id": "d1",
            "activity_type": "DEAL_STAGE_CHANGED",
        }
        for i, change in enumerate(
            (
                {"deal_stage": "proposal", "deal_value_usd": 5000, "close_date": "2027-01-31"},
                {"deal_value_usd": 7500},
                {"deal_stage": "closedlost"},
            )
        ):
            when = ms(NOW + timedelta(minutes=i))
            await processor.process(
                CRM, crm(event_id=i + 1, **base, **change) | {"occurred_at": when}
            )
        assert len(await rows(tenant_db, "SELECT 1 FROM deals")) == 3
        [deal] = await rows(tenant_db, "SELECT * FROM v_current_deals")
        assert (deal["stage"], float(deal["amount_usd"]), deal["result"]) == (
            "closedlost",
            7500.0,
            "LOST",
        )
        assert deal["close_date"].isoformat() == "2027-01-31"

    async def test_contact_change_is_not_a_deal(self):
        event = crm(
            subscriptionType="contact.propertyChange",
            propertyName="jobtitle",
            propertyValue="CFO",
            contact_email="cfo@acme.com",
        )
        assert event["deal_stage"] is None

    async def test_link_sweep_marks_every_click(self, processor, tenant_db):
        for i in range(3):
            await processor.process(
                EMAIL,
                email(
                    "click",
                    NOW + timedelta(hours=1, seconds=i),
                    message_id="m",
                    click_url=f"https://x.io/{i}",
                ),
            )
        found = await rows(tenant_db, "SELECT is_probable_machine FROM fct_outreach_touch")
        assert [r["is_probable_machine"] for r in found] == [True] * 3
        assert await rows(tenant_db, "SELECT 1 FROM v_account_signals") == []

    async def test_unresolvable_event_is_quarantined_once(self, processor, tenant_db):
        event = email("sent", event_id="q") | {
            "contact_email": "someone@gmail.com",
            "account_domain": "",
        }
        assert await processor.process(EMAIL, event) == "quarantined"
        assert await processor.process(EMAIL, event) == "quarantined"
        assert len(await rows(tenant_db, "SELECT 1 FROM resolution_quarantine")) == 1

    async def test_event_goes_only_to_its_tenant(self, pg_pool, make_tenant, tenant_db):
        other = make_tenant()
        processor = EventProcessor(TenantDirectory(pg_pool), tenant_db.tenant.slug)
        await processor.process(EMAIL, email("sent", tenant_id=other.id))
        assert await rows(tenant_db, "SELECT 1 FROM accounts") == []
        with pytest.raises(InvalidEventError):
            await processor.process(EMAIL, email("sent", tenant_id="unknown"))
        with pytest.raises(InvalidEventError):
            await EventProcessor(TenantDirectory(pg_pool)).process(EMAIL, email("sent"))


class FakeLog:
    """A one-partition Kafka log with a committed offset."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events
        self.committed = 0
        self.position = 0

    def restart(self) -> None:
        self.position = self.committed

    def batch_poll(self, max_messages: int = 100, timeout: float = 1.0) -> list[ConsumedMessage]:
        start = self.position
        self.position = min(len(self.events), start + max_messages)
        return [
            ConsumedMessage(EMAIL, 0, i, "acme.com", self.events[i], MagicMock())
            for i in range(start, self.position)
        ]

    def commit_batch(self, messages: list[ConsumedMessage]) -> None:
        self.committed = messages[-1].offset + 1


class TestService:
    def service(self, log: FakeLog, processor: Any) -> tuple[IngestionService, MagicMock]:
        dlq = MagicMock()
        dlq.send_to_dlq.return_value = True
        dlq.flush.return_value = 0
        return IngestionService(log, processor, dlq, max_attempts=2, retry_delay=0), dlq

    async def test_crash_in_the_middle_of_a_batch_loses_nothing(self, processor, tenant_db):
        log = FakeLog([email("sent", event_id=str(i)) for i in range(6)])

        class Crashing:
            calls = 0

            async def process(self, topic: str, event: dict[str, Any]) -> str:
                self.calls += 1
                if self.calls > 3:
                    raise ConnectionError("database is down")
                return await processor.process(topic, event)

        service, _ = self.service(log, Crashing())
        with pytest.raises(ConnectionError):
            await service.handle_batch(log.batch_poll())
        assert log.committed == 3

        log.restart()
        service, _ = self.service(log, processor)
        await service.handle_batch(log.batch_poll())
        assert log.committed == 6
        assert len(await rows(tenant_db, "SELECT 1 FROM raw_email_engagements")) == 6

    async def test_stop_finishes_the_current_event_only(self, processor):
        log = FakeLog([email("sent", event_id=str(i)) for i in range(4)])

        class Stopping:
            async def process(self, topic: str, event: dict[str, Any]) -> str:
                service.stop()
                return await processor.process(topic, event)

        service, _ = self.service(log, Stopping())
        await service.run()
        assert log.committed == 1

    async def test_invalid_event_goes_to_the_dlq_and_does_not_block(self, processor, tenant_db):
        log = FakeLog(
            [{"event_id": "bad", "account_domain": "acme.com"}, email("sent", event_id="good")]
        )
        service, dlq = self.service(log, processor)
        await service.handle_batch(log.batch_poll())
        assert log.committed == 2
        dlq.send_to_dlq.assert_called_once()
        assert len(await rows(tenant_db, "SELECT 1 FROM raw_email_engagements")) == 1

    async def test_offset_is_kept_when_the_dlq_is_down(self, processor):
        log = FakeLog([{"event_id": "bad", "account_domain": "acme.com"}])
        service, dlq = self.service(log, processor)
        dlq.flush.return_value = 1
        with pytest.raises(RuntimeError):
            await service.handle_batch(log.batch_poll())
        assert log.committed == 0


class TestMachineActivity:
    def click(self, **kwargs: Any) -> Any:
        defaults: dict[str, Any] = {"engagement_type": "CLICKED", "occurred_at": NOW, "url": "a"}
        return detect_machine_activity(**(defaults | kwargs))

    def test_rules(self):
        assert self.click() is None
        assert self.click(provider_flag=True).reason == "provider_flag"
        assert self.click(user_agent="Barracuda Sentinel").reason == "scanner_user_agent"
        assert self.click(delivered_at=NOW - timedelta(seconds=2)).reason == "fast_click"
        assert self.click(delivered_at=NOW - timedelta(minutes=2)) is None

    def test_same_link_twice_is_not_a_sweep(self):
        clicks = [Click("1", "a", NOW), Click("2", "b", NOW)]
        assert self.click(earlier_clicks=clicks) is None
        assert self.click(url="c", earlier_clicks=clicks).related_event_ids == ("1", "2")

    def test_replies_and_opt_outs_are_always_real(self):
        for kind in ("REPLIED", "UNSUBSCRIBED", "SPAM_REPORTED"):
            assert self.click(engagement_type=kind, provider_flag=True) is None


def test_kafka_clients_accept_the_configuration():
    from confluent_kafka import Consumer, Producer

    config = KafkaConfig(_env_file=None)
    Producer(config.base_producer_config())
    Consumer(config.base_consumer_config("test")).close()


@pytest.mark.parametrize(
    "stem", ["email_engagement", "crm_contact_activity", "web_pageview", "webinar_attendance"]
)
def test_new_fields_are_backward_compatible(stem):
    """A reader with the new schema must accept messages without the new fields."""
    schema = json.loads((SCHEMAS / f"{stem}.avsc").read_text(encoding="utf-8"))
    names = [f["name"] for f in schema["fields"]]
    added = names[names.index("tenant_id") :]
    fields = {f["name"]: f for f in schema["fields"]}
    assert all("default" in fields[name] for name in added)
