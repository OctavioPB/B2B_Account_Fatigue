"""Publishes signals received by the API to the ingestion pipeline."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime
from typing import Any, Protocol

from api.exceptions import KafkaProducerError
from ingestion.connectors.base import BaseConnector
from ingestion.connectors.crm import CRMActivityConnector
from ingestion.connectors.email import EmailEngagementConnector
from ingestion.connectors.web import WebAnalyticsConnector
from ingestion.connectors.webinar import WebinarAttendanceConnector
from ingestion.kafka.producer import HarmoniProducer

_EMAIL_TYPES = {
    "email_open": "open",
    "email_click": "click",
    "email_reply": "reply",
    "unsubscribe": "unsubscribe",
    "spam_report": "spam",
    "bounce": "bounce",
}
_WEB_PAGES = {"page_view": "/", "pricing_page_view": "/pricing", "video_view": "/video"}
SIGNAL_TYPES = frozenset({*_EMAIL_TYPES, *_WEB_PAGES, "webinar_attend", "crm_note"})


class SignalPublisher(Protocol):
    """Accepts one signal and returns its event id."""

    async def publish(
        self,
        tenant_id: str,
        domain: str,
        email: str,
        signal_type: str,
        occurred_at: datetime,
        metadata: dict[str, Any],
    ) -> str:
        """Queue the signal. Raises KafkaProducerError if it was not accepted."""


def to_event(
    producer: HarmoniProducer,
    tenant_id: str,
    domain: str,
    email: str,
    signal_type: str,
    occurred_at: datetime,
    metadata: dict[str, Any],
) -> tuple[BaseConnector, dict[str, Any]]:
    """Convert an API signal to the event of its source topic."""
    timestamp = int(occurred_at.timestamp() * 1000)
    # The same signal sent twice gets the same id and is stored once
    source_id = (
        metadata.get("event_id")
        or hashlib.sha256(f"{domain}|{email}|{signal_type}|{timestamp}".encode()).hexdigest()
    )
    common = {"event_id": source_id, "tenant_id": tenant_id, "contact_email": email}

    connector: BaseConnector
    if signal_type in _EMAIL_TYPES:
        connector = EmailEngagementConnector(producer)
        raw = {
            **common,
            "recipient_email": email,
            "event_type": _EMAIL_TYPES[signal_type],
            "timestamp": timestamp,
            "message_id": metadata.get("message_id"),
            "campaign_id": metadata.get("campaign_id"),
            "click_url": metadata.get("click_url"),
        }
    elif signal_type in _WEB_PAGES:
        connector = WebAnalyticsConnector(producer)
        page = metadata.get("page_url") or f"https://{signal_type}{_WEB_PAGES[signal_type]}"
        raw = {**common, "page_location": page, "occurred_at": timestamp}
    elif signal_type == "webinar_attend":
        connector = WebinarAttendanceConnector(producer)
        raw = {
            **common,
            "event_type": "attendance",
            "webinar_id": metadata.get("webinar_id") or "unknown",
            "webinar_title": metadata.get("webinar_title"),
            "occurred_at": timestamp,
        }
    else:
        connector = CRMActivityConnector(producer)
        raw = {
            **common,
            "activity_type": "NOTE_CREATED",
            "company_domain": domain,
            "crm_source": "CUSTOM",
            "occurredAt": timestamp,
        }
    _, event = connector.normalize(raw)
    if not event:
        # A personal email address. The caller named the account, so trust it
        _, event = connector.normalize(
            {**raw, "contact_email": f"x@{domain}", "recipient_email": f"x@{domain}"}
        )
        event["contact_email"] = email
    event["account_domain"] = domain
    return connector, event


class KafkaSignalPublisher:
    """Publishes to Kafka. Connects on first use, so the API starts without it."""

    def __init__(self) -> None:
        self._producer: HarmoniProducer | None = None
        self._lock = asyncio.Lock()

    async def publish(
        self,
        tenant_id: str,
        domain: str,
        email: str,
        signal_type: str,
        occurred_at: datetime,
        metadata: dict[str, Any],
    ) -> str:
        """Send the signal and wait until Kafka confirms it."""
        try:
            async with self._lock:
                if self._producer is None:
                    self._producer = await asyncio.to_thread(HarmoniProducer.from_env)
            producer = self._producer
            connector, event = to_event(
                producer, tenant_id, domain, email, signal_type, occurred_at, metadata
            )
            await asyncio.to_thread(producer.produce, connector.topic, event, domain)
            undelivered = await asyncio.to_thread(producer.flush, 10.0)
        except Exception as exc:
            raise KafkaProducerError("The signal could not be queued. Try again later") from exc
        if undelivered:
            raise KafkaProducerError("The signal could not be queued. Try again later")
        return str(event["event_id"])
