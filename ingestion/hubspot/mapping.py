"""Turns HubSpot records into connector input. Reads metadata only, never content (D3)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

Record = dict[str, Any]

_AUTOMATED_SOURCES = {"SEQUENCES", "SEQUENCE", "AUTOMATION_PLATFORM", "WORKFLOWS", "WORKFLOW"}
_HUMAN_SOURCES = {"CRM_UI", "SALES_MESSAGES", "EMAIL_INTEGRATION", "MOBILE_IOS", "MOBILE_ANDROID"}

CONTACT_PROPERTIES = ("email", "firstname", "lastname", "jobtitle", "associatedcompanyid")
COMPANY_PROPERTIES = ("domain", "name")


def to_ms(value: Any) -> int | None:
    """Return a HubSpot time, which is ISO text or milliseconds, as milliseconds."""
    if value in (None, ""):
        return None
    text = str(value)
    if text.isdigit():
        return int(text)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return int((parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp() * 1000)


def _sender(properties: Record) -> str:
    source = str(properties.get("hs_object_source") or "").upper()
    if source in _AUTOMATED_SOURCES:
        return "AUTOMATION"
    return "HUMAN" if source in _HUMAN_SOURCES else "UNKNOWN"


def _emails(p: Record) -> list[Record]:
    status = p.get("hs_email_status")
    if status not in (None, "", "SENT"):
        return []  # scheduled, failed or bounced: nobody received it
    activity = {"EMAIL": "EMAIL_SENT", "INCOMING_EMAIL": "EMAIL_REPLIED"}.get(
        p.get("hs_email_direction") or ""
    )
    if activity is None:
        return []  # forwarded copies
    return [
        {
            "activity_type": activity,
            "occurredAt": to_ms(p.get("hs_timestamp")),
            "message_id": p.get("hs_email_message_id"),
        }
    ]


def _calls(p: Record) -> list[Record]:
    if p.get("hs_call_status") in ("CANCELED", "FAILED", "QUEUED"):
        return []
    return [
        {
            "activity_type": "CALL_LOGGED",
            "occurredAt": to_ms(p.get("hs_timestamp")),
            "direction": p.get("hs_call_direction") or "OUTBOUND",
        }
    ]


def _meetings(p: Record) -> list[Record]:
    outcome = p.get("hs_meeting_outcome")
    if outcome == "CANCELED":
        return []
    booked = {"activity_type": "MEETING_BOOKED", "occurredAt": to_ms(p.get("hs_createdate"))}
    if outcome != "COMPLETED":
        return [booked]
    start = p.get("hs_meeting_start_time") or p.get("hs_timestamp")
    return [booked, {"activity_type": "MEETING_COMPLETED", "occurredAt": to_ms(start)}]


def _communications(p: Record) -> list[Record]:
    if p.get("hs_communication_channel_type") != "LINKEDIN_MESSAGE":
        return []  # the contact history has no channel for SMS or WhatsApp yet
    return [{"activity_type": "SOCIAL_MESSAGE_SENT", "occurredAt": to_ms(p.get("hs_timestamp"))}]


@dataclass(frozen=True)
class ObjectSpec:
    """How one HubSpot object type is read."""

    name: str
    properties: tuple[str, ...]
    modified: str = "hs_lastmodifieddate"
    #: Returns the activities of a record. None for objects with their own handling.
    activities: Callable[[Record], list[Record]] | None = None
    #: Extra conditions for every search
    filters: tuple[Record, ...] = field(default_factory=tuple)


# Deals and contacts come first: marketing events are kept only for known accounts
OBJECTS = (
    ObjectSpec(
        "deals",
        (
            "dealstage",
            "amount",
            "amount_in_home_currency",
            "closedate",
            "hs_is_closed",
            "hs_is_closed_won",
            "createdate",
            "hs_lastmodifieddate",
        ),
    ),
    ObjectSpec(
        "contacts",
        (*CONTACT_PROPERTIES, "lastmodifieddate"),
        modified="lastmodifieddate",
        # Only people in a sales process, not the whole marketing database
        filters=({"propertyName": "num_associated_deals", "operator": "GT", "value": "0"},),
    ),
    ObjectSpec(
        "emails",
        (
            "hs_timestamp",
            "hs_email_direction",
            "hs_email_status",
            "hs_email_message_id",
            "hs_object_source",
            "hubspot_owner_id",
        ),
        activities=_emails,
    ),
    ObjectSpec(
        "calls",
        (
            "hs_timestamp",
            "hs_call_direction",
            "hs_call_status",
            "hs_object_source",
            "hubspot_owner_id",
        ),
        activities=_calls,
    ),
    ObjectSpec(
        "meetings",
        (
            "hs_timestamp",
            "hs_createdate",
            "hs_meeting_start_time",
            "hs_meeting_outcome",
            "hs_object_source",
            "hubspot_owner_id",
        ),
        activities=_meetings,
    ),
    ObjectSpec(
        "communications",
        ("hs_timestamp", "hs_communication_channel_type", "hs_object_source", "hubspot_owner_id"),
        activities=_communications,
    ),
)


def person_fields(contact_id: str, contact: Record, company: Record | None) -> Record:
    """Return the contact and company fields that the CRM connector reads."""
    company = company or {}
    return {
        "contact_id": contact_id,
        "contact_email": (contact.get("email") or "").strip().lower(),
        "contact_first_name": contact.get("firstname"),
        "contact_last_name": contact.get("lastname"),
        "contact_title": contact.get("jobtitle"),
        "company_id": contact.get("associatedcompanyid"),
        "company_domain": company.get("domain"),
        "company_name": company.get("name"),
    }


def engagement_events(spec: ObjectSpec, record: Record, people: list[Record]) -> list[Record]:
    """Return one event per activity and person."""
    properties = record.get("properties", {})
    activities = spec.activities(properties) if spec.activities else []
    return [
        {
            **activity,
            **person,
            "event_id": f"{spec.name}:{record['id']}:{activity['activity_type']}:"
            f"{person['contact_id']}",
            "crm_source": "HUBSPOT",
            "sender_system": "HUBSPOT",
            "sender_type": _sender(properties),
            # A sequence is sent for its owner, so both count as the same sender
            "sender_ref": properties.get("hubspot_owner_id") or None,
        }
        for activity in activities
        if activity.get("occurredAt")
        for person in people
    ]


def contact_event(record: Record, person: Record) -> Record:
    """Return an event that adds or updates a committee member."""
    modified = record["properties"].get("lastmodifieddate")
    return {
        **person,
        "event_id": f"contacts:{record['id']}:{person['contact_title']}:{person['company_id']}",
        "activity_type": "CONTACT_UPDATED",
        "crm_source": "HUBSPOT",
        "occurredAt": to_ms(modified),
    }


def deal_event(record: Record, company_id: str | None, company: Record) -> Record:
    """Return the current state of a deal. The id changes only when that state changes."""
    p = record["properties"]
    won, closed = p.get("hs_is_closed_won") == "true", p.get("hs_is_closed") == "true"
    amount = p.get("amount_in_home_currency") or p.get("amount")
    result = "WON" if won else "LOST" if closed else "OPEN"
    state = f"{p.get('dealstage')}:{amount}:{p.get('closedate')}:{result}"
    return {
        "event_id": f"deals:{record['id']}:{state}",
        "activity_type": "DEAL_STAGE_CHANGED",
        "crm_source": "HUBSPOT",
        "occurredAt": to_ms(p.get("hs_lastmodifieddate")),
        "company_id": company_id,
        "company_domain": company.get("domain"),
        "company_name": company.get("name"),
        "deal_id": str(record["id"]),
        "deal_stage": p.get("dealstage"),
        "deal_value_usd": amount,
        "close_date": p.get("closedate"),
        "deal_result": result,
    }


_MARKETING_TYPES = {
    "SENT": "sent",
    "OPEN": "open",
    "CLICK": "click",
    "BOUNCE": "bounce",
    "SPAMREPORT": "spam",
}


def marketing_event(event: Record) -> Record | None:
    """Return a marketing email event for the email connector, or None if it has no use."""
    kind = _MARKETING_TYPES.get(event.get("type", ""))
    if event.get("type") == "STATUSCHANGE":
        changes = [event.get("portalSubscriptionStatus")]
        changes += [s.get("status") for s in event.get("subscriptions") or []]
        kind = "unsubscribe" if "UNSUBSCRIBED" in changes else None
    if kind is None:
        return None
    return {
        "event_id": f"marketing:{event['id']}",
        "event_type": kind,
        "recipient_email": (event.get("recipient") or "").strip().lower(),
        "campaign_id": str(event.get("emailCampaignId") or "") or None,
        # Opens and clicks name the send that caused them
        "message_id": (event.get("sentBy") or {}).get("id") or event["id"],
        "click_url": event.get("url"),
        "timestamp": event.get("created"),
        "user_agent": event.get("userAgent"),
        "is_probable_machine": bool(event.get("filteredEvent")),
        "sender_type": "AUTOMATION",
        "sender_system": "HUBSPOT_MARKETING",
    }
