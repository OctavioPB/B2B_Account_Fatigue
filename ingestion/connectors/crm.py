"""CRM Activity Connector.

Ingests HubSpot (and optionally Salesforce) webhook payloads and produces
to harmoni.crm.contact_activity.

HubSpot webhooks arrive as a list of subscription event objects. This connector
handles both the standard subscription format and the simpler single-event format.

Reference: https://developers.hubspot.com/docs/api/webhooks
"""

from __future__ import annotations

import random
from datetime import UTC, datetime
from typing import Any

from faker import Faker

from ingestion.connectors.base import BaseConnector
from ingestion.kafka.topics import CRM_CONTACT_ACTIVITY, TopicConfig

_fake = Faker()

# HubSpot subscriptionType → canonical CRMActivityType
_HUBSPOT_TYPE_MAP: dict[str, str] = {
    "contact.creation": "CONTACT_CREATED",
    "contact.propertyChange": "PROPERTY_CHANGED",
    "contact.deletion": "CONTACT_UPDATED",
    "deal.creation": "DEAL_CREATED",
    "deal.propertyChange": "DEAL_STAGE_CHANGED",
    "deal.deletion": "DEAL_STAGE_CHANGED",
    "meeting.creation": "MEETING_BOOKED",
    "meeting.completion": "MEETING_COMPLETED",
    "call.creation": "CALL_LOGGED",
    "note.creation": "NOTE_CREATED",
    "task.creation": "TASK_CREATED",
    "task.completion": "TASK_COMPLETED",
}

_MOCK_COMPANY_DOMAINS = [
    "acme-corp.com",
    "globex.io",
    "initech.com",
    "hooli.com",
    "pied-piper.com",
    "umbrella.co",
    "stark-industries.com",
]

_MOCK_TITLES = [
    "Chief Financial Officer",
    "Chief Technology Officer",
    "VP of Revenue",
    "Director of Operations",
    "Head of Procurement",
    "VP Engineering",
]

_MOCK_DEAL_STAGES = [
    "Prospecting",
    "Qualification",
    "Demo Scheduled",
    "Proposal Sent",
    "Negotiation",
    "Closed Won",
    "Closed Lost",
]


# Kept for auditing. Excludes message content, which harmoni does not store (D3)
_AUDITED_FIELDS = frozenset(
    {
        "eventId",
        "subscriptionId",
        "subscriptionType",
        "portalId",
        "appId",
        "objectId",
        "occurredAt",
        "attemptNumber",
        "changeSource",
        "propertyName",
        "activity_type",
        "deal_id",
        "company_id",
        "contact_id",
    }
)

_CANONICAL_ACTIVITIES = frozenset(_HUBSPOT_TYPE_MAP.values()) | {
    "EMAIL_SENT",
    "EMAIL_REPLIED",
    "EMAIL_OPENED",
    "EMAIL_CLICKED",
    "LIFECYCLE_STAGE_CHANGED",
    "SOCIAL_MESSAGE_SENT",
    "SOCIAL_MESSAGE_RECEIVED",
}


def _activity_type(raw_type: str) -> str:
    if raw_type in _CANONICAL_ACTIVITIES:
        return raw_type
    return _HUBSPOT_TYPE_MAP.get(raw_type, "PROPERTY_CHANGED")


def _event_identity(raw_event: dict[str, Any]) -> tuple[Any, ...]:
    """Return what makes this event unique at the source.

    HubSpot does not guarantee that eventId is unique, so its webhooks are
    identified by the object, the change and the time.
    """
    if raw_event.get("event_id"):
        return (raw_event["event_id"],)
    if raw_event.get("objectId") and raw_event.get("occurredAt"):
        keys = ("portalId", "subscriptionType", "objectId", "propertyName", "occurredAt")
        return tuple(raw_event.get(key) for key in keys)
    return ()


def _as_float(value: Any) -> float | None:
    """Return a number, or None if the CRM field is empty or not numeric."""
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _as_date(value: Any) -> str | None:
    """Return YYYY-MM-DD from an ISO date or a timestamp in milliseconds."""
    if value in (None, ""):
        return None
    text = str(value)
    try:
        if text.isdigit():
            return datetime.fromtimestamp(int(text) / 1000, UTC).date().isoformat()
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


class CRMActivityConnector(BaseConnector):
    """Ingests CRM contact activity from HubSpot / Salesforce webhooks."""

    @property
    def topic(self) -> TopicConfig:
        return CRM_CONTACT_ACTIVITY

    def ingest_hubspot_batch(self, webhook_payload: list[dict[str, Any]]) -> None:
        """Ingest a HubSpot webhook batch (list of subscription events)."""
        for event in webhook_payload:
            self.ingest(event)

    def normalize(self, raw_event: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
        """Normalize a HubSpot (or generic CRM) webhook event.

        HubSpot format keys:
            subscriptionType, objectId, portalId, occurredAt,
            propertyName, propertyValue, changeSource, attemptNumber

        Enriched keys (added by identity resolution layer):
            contact_email, contact_title, company_domain, deal_id, deal_stage
        """
        # Identity resolution must supply contact_email
        contact_email = raw_event.get("contact_email") or ""
        account_domain = self._resolve_domain(contact_email)

        # Fall back to explicit company_domain field
        if account_domain is None:
            account_domain = self._resolve_domain(raw_event.get("company_domain") or "")

        if account_domain is None:
            return None, {}

        raw_type = raw_event.get("subscriptionType") or raw_event.get("activity_type", "")
        activity_type = _activity_type(raw_type)
        property_name = raw_event.get("propertyName")
        property_value = raw_event.get("propertyValue")

        # A deal event carries one changed property. Only use it as what it is
        changed = {property_name: property_value} if raw_type.startswith("deal.") else {}

        # Flatten raw payload for auditability (all values as strings)
        raw_payload = {
            k: str(v) for k, v in raw_event.items() if v is not None and k in _AUDITED_FIELDS
        }

        normalized: dict[str, Any] = {
            "event_id": self._stable_event_id("crm", *_event_identity(raw_event)),
            "tenant_id": raw_event.get("tenant_id"),
            "account_domain": account_domain,
            "contact_email": contact_email,
            "crm_contact_id": str(raw_event.get("contact_id") or raw_event.get("objectId") or ""),
            # portalId is the customer's own HubSpot account, not the company
            "crm_company_id": str(raw_event.get("company_id") or "") or None,
            "crm_source": raw_event.get("crm_source", "HUBSPOT"),
            "activity_type": activity_type,
            "deal_id": raw_event.get("deal_id"),
            "deal_stage": raw_event.get("deal_stage") or changed.get("dealstage"),
            "deal_value_usd": _as_float(raw_event.get("deal_value_usd") or changed.get("amount")),
            "property_name": property_name,
            "property_value": property_value,
            "raw_payload": raw_payload,
            "sender_type": raw_event.get("sender_type"),
            "sender_system": raw_event.get("sender_system"),
            "sender_ref": raw_event.get("sender_ref"),
            "contact_first_name": raw_event.get("contact_first_name"),
            "contact_last_name": raw_event.get("contact_last_name"),
            "contact_title": raw_event.get("contact_title"),
            "company_name": raw_event.get("company_name"),
            "message_id": raw_event.get("message_id"),
            "direction": raw_event.get("direction"),
            "close_date": _as_date(raw_event.get("close_date") or changed.get("closedate")),
            "deal_result": raw_event.get("deal_result"),
            "occurred_at": raw_event.get("occurredAt") or self._now_ms(),
            "ingested_at": self._now_ms(),
        }
        return account_domain, normalized

    def generate_mock_event(self) -> dict[str, Any]:
        """Generate a realistic HubSpot-style CRM activity event."""
        domain = random.choice(_MOCK_COMPANY_DOMAINS)
        first, last = _fake.first_name(), _fake.last_name()
        activity = random.choices(
            population=[
                "contact.creation",
                "deal.propertyChange",
                "meeting.creation",
                "meeting.completion",
                "contact.propertyChange",
                "call.creation",
            ],
            weights=[15, 25, 20, 15, 15, 10],
        )[0]
        deal_stage = random.choice(_MOCK_DEAL_STAGES)
        return {
            "subscriptionType": activity,
            "objectId": _fake.random_int(min=10000, max=9999999),
            "portalId": _fake.random_int(min=1000, max=9999),
            "occurredAt": self._now_ms() - random.randint(0, 3_600_000),
            "propertyName": "dealstage" if "deal" in activity else "jobtitle",
            "propertyValue": deal_stage if "deal" in activity else random.choice(_MOCK_TITLES),
            "contact_email": f"{first.lower()}.{last.lower()}@{domain}",
            "company_domain": domain,
            "deal_id": _fake.uuid4() if "deal" in activity else None,
            "deal_stage": deal_stage if "deal" in activity else None,
            "deal_value_usd": round(random.uniform(15_000, 500_000), 2)
            if "deal" in activity
            else None,
            "crm_source": "HUBSPOT",
        }
