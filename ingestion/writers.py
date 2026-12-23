"""Stores consumed events: raw tables, contact history and deals."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from identity.models import ResolutionInput
from identity.pipeline import EnrichedEvent
from ingestion.kafka import topics
from ingestion.machine_activity import Click, detect_machine_activity

RAW_TABLES = {
    topics.WEB_PAGEVIEW.name: "raw_web_pageviews",
    topics.EMAIL_ENGAGEMENT.name: "raw_email_engagements",
    topics.CRM_CONTACT_ACTIVITY.name: "raw_crm_contact_activities",
    topics.WEBINAR_ATTENDANCE.name: "raw_webinar_attendances",
}


class InvalidEventError(ValueError):
    """The event can never be stored, so retrying does not help."""


@dataclass(frozen=True)
class Touch:
    """How an event appears in the contact history."""

    channel: str
    direction: str
    touch_type: str


# Responses that a person took time to give. The fatigue engine calls them meaningful.
MEANINGFUL_TYPES = ("EMAIL_REPLIED", "MEETING_BOOKED", "MEETING_HELD", "SOCIAL_REPLIED")

_EMAIL_TOUCHES = {
    "SENT": Touch("EMAIL", "OUTBOUND", "EMAIL_SENT"),
    "OPENED": Touch("EMAIL", "INBOUND", "EMAIL_OPENED"),
    "CLICKED": Touch("EMAIL", "INBOUND", "EMAIL_CLICKED"),
    "FORWARDED": Touch("EMAIL", "INBOUND", "EMAIL_CLICKED"),
    "REPLIED": Touch("EMAIL", "INBOUND", "EMAIL_REPLIED"),
    "UNSUBSCRIBED": Touch("EMAIL", "INBOUND", "UNSUBSCRIBED"),
    "BOUNCED": Touch("EMAIL", "INBOUND", "BOUNCED"),
    "SPAM_REPORTED": Touch("EMAIL", "INBOUND", "SPAM_REPORTED"),
}
_CRM_TOUCHES = {
    "EMAIL_SENT": Touch("EMAIL", "OUTBOUND", "EMAIL_SENT"),
    "EMAIL_OPENED": Touch("EMAIL", "INBOUND", "EMAIL_OPENED"),
    "EMAIL_CLICKED": Touch("EMAIL", "INBOUND", "EMAIL_CLICKED"),
    "EMAIL_REPLIED": Touch("EMAIL", "INBOUND", "EMAIL_REPLIED"),
    "CALL_LOGGED": Touch("PHONE", "OUTBOUND", "CALL"),
    "MEETING_BOOKED": Touch("MEETING", "INBOUND", "MEETING_BOOKED"),
    # A meeting takes the account's time, so it counts as contact and as response
    "MEETING_COMPLETED": Touch("MEETING", "OUTBOUND", "MEETING_HELD"),
    "SOCIAL_MESSAGE_SENT": Touch("LINKEDIN", "OUTBOUND", "SOCIAL_SENT"),
    "SOCIAL_MESSAGE_RECEIVED": Touch("LINKEDIN", "INBOUND", "SOCIAL_REPLIED"),
}
_WEBINAR_TOUCHES = {
    "INVITED": Touch("WEBINAR", "OUTBOUND", "WEBINAR_INVITED"),
    "REGISTERED": Touch("WEBINAR", "INBOUND", "WEBINAR_REGISTERED"),
    "ATTENDED_LIVE": Touch("WEBINAR", "INBOUND", "WEBINAR_ATTENDED"),
    "WATCHED_RECORDING": Touch("WEBINAR", "INBOUND", "WEBINAR_ATTENDED"),
}

_STRONG = {
    "REPLIED",
    "MEETING_BOOKED",
    "MEETING_COMPLETED",
    "ATTENDED_LIVE",
    "PRICING",
    "DEMO",
}
_MEDIUM = {
    "CLICKED",
    "FORWARDED",
    "REGISTERED",
    "WATCHED_RECORDING",
    "PRODUCT",
    "CASE_STUDY",
    "DEAL_STAGE_CHANGED",
    "DEAL_CREATED",
    "SOCIAL_MESSAGE_RECEIVED",
}


def event_time(event: dict[str, Any], key: str = "occurred_at") -> datetime:
    """Return a timestamp field as UTC. Avro gives a datetime and JSON gives milliseconds."""
    value = event.get(key)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000, UTC)
    raise InvalidEventError(f"Event has no valid {key}")


def resolution_input(topic: str, event: dict[str, Any]) -> ResolutionInput:
    """Describe an event for the identity pipeline."""
    email = (event.get("contact_email") or "").strip().lower() or None
    domain = event.get("account_domain") or None
    # The email domain can be an alias, so let the resolver look it up. A different
    # account domain means the source matched the contact to a company itself.
    same_domain = email is not None and domain is not None and email.endswith(f"@{domain}")
    return ResolutionInput(
        email=email,
        ip_address=event.get("ip_address"),
        crm_contact_id=event.get("crm_contact_id") or None,
        crm_company_id=event.get("crm_company_id"),
        crm_source=event.get("crm_source"),
        explicit_domain=None if same_domain else domain,
        source_event_id=event["event_id"],
        source_topic=topic,
        raw_context={
            "title": event.get("contact_title"),
            "first_name": event.get("contact_first_name"),
            "last_name": event.get("contact_last_name"),
        },
    )


def _kind(topic: str, event: dict[str, Any]) -> str:
    key = {
        topics.WEB_PAGEVIEW.name: "page_category",
        topics.EMAIL_ENGAGEMENT.name: "engagement_type",
        topics.CRM_CONTACT_ACTIVITY.name: "activity_type",
        topics.WEBINAR_ATTENDANCE.name: "attendance_type",
    }[topic]
    return str(event[key])


def _strength(kind: str) -> str:
    return "STRONG" if kind in _STRONG else "MEDIUM" if kind in _MEDIUM else "WEAK"


def _specific_columns(topic: str, event: dict[str, Any]) -> dict[str, Any]:
    if topic == topics.WEB_PAGEVIEW.name:
        return {
            "page_url": event["page_url"],
            "page_title": event.get("page_title"),
            "page_category": event["page_category"],
            "time_on_page_seconds": event.get("time_on_page_seconds"),
            "session_id": event["session_id"],
            "user_agent": event.get("user_agent"),
        }
    if topic == topics.EMAIL_ENGAGEMENT.name:
        return {
            "campaign_id": event.get("campaign_id"),
            "message_id": event.get("message_id"),
            "engagement_type": event["engagement_type"],
            "is_negative": event.get("is_negative", False),
            "properties": json.dumps({"click_url": event.get("click_url")}),
        }
    if topic == topics.CRM_CONTACT_ACTIVITY.name:
        return {
            "crm_source": event["crm_source"],
            "crm_contact_id": event.get("crm_contact_id"),
            "crm_company_id": event.get("crm_company_id"),
            "activity_type": event["activity_type"],
            "raw_payload": json.dumps(event.get("raw_payload") or {}),
        }
    minutes = event.get("attendance_duration_minutes")
    return {
        "webinar_id": event["webinar_id"],
        "webinar_title": event["webinar_title"],
        "webinar_provider": event["platform"],
        "attendance_type": event["attendance_type"],
        "attended_duration_seconds": None if minutes is None else minutes * 60,
        "questions_asked": event.get("questions_asked", 0),
        "polls_answered": event.get("polls_answered", 0),
        "webinar_topic": event["webinar_topic"],
    }


_CASTS = {"properties": "::jsonb", "raw_payload": "::jsonb", "signal_strength": "::signal_strength"}


async def is_stored(conn: Any, topic: str, event_id: str) -> bool:
    """Return True if the event is already in its raw table."""
    query = f"SELECT EXISTS (SELECT 1 FROM {RAW_TABLES[topic]} WHERE event_id = $1)"  # noqa: S608
    return bool(await conn.fetchval(query, event_id))


async def insert_raw(conn: Any, topic: str, event: dict[str, Any], domain: str | None) -> bool:
    """Store the event in its raw table. Returns False if it was already there."""
    kind = _kind(topic, event)
    columns = {
        "event_id": event["event_id"],
        "account_domain": domain,
        "contact_email": (event.get("contact_email") or "").lower() or None,
        "event_type": kind,
        "occurred_at": event_time(event),
        "ingested_at": event_time(event, "ingested_at"),
        "signal_strength": _strength(kind),
        **_specific_columns(topic, event),
    }
    values = ", ".join(f"${i}{_CASTS.get(c, '')}" for i, c in enumerate(columns, 1))
    # Table and column names come from the constants above, never from the event
    query = (
        f"INSERT INTO {RAW_TABLES[topic]} ({', '.join(columns)}) VALUES ({values}) "  # noqa: S608
        "ON CONFLICT (event_id) DO NOTHING RETURNING id"
    )
    return await conn.fetchval(query, *columns.values()) is not None


def touch_for(topic: str, event: dict[str, Any]) -> Touch | None:
    """Return the contact-history entry for an event, or None if it is not a contact."""
    if topic == topics.WEB_PAGEVIEW.name:
        return None
    table = {
        topics.EMAIL_ENGAGEMENT.name: _EMAIL_TOUCHES,
        topics.CRM_CONTACT_ACTIVITY.name: _CRM_TOUCHES,
        topics.WEBINAR_ATTENDANCE.name: _WEBINAR_TOUCHES,
    }[topic]
    touch = table.get(_kind(topic, event))
    if touch is not None and touch.touch_type == "CALL" and event.get("direction") == "INBOUND":
        return Touch("PHONE", "INBOUND", "CALL_RECEIVED")
    return touch


async def insert_touch(
    conn: Any, topic: str, event: dict[str, Any], resolved: EnrichedEvent
) -> bool:
    """Add the event to the contact history. Returns True if a row was added."""
    touch = touch_for(topic, event)
    if touch is None or resolved.account_id is None:
        return False
    occurred_at = event_time(event)

    verdict = None
    if topic == topics.EMAIL_ENGAGEMENT.name:
        verdict = await _detect_machine(conn, event, occurred_at)
        if verdict is not None and verdict.related_event_ids:
            await conn.execute(
                """
                UPDATE fct_outreach_touch
                SET is_probable_machine = TRUE, machine_reason = $2
                WHERE event_id = ANY($1::text[]) AND NOT is_probable_machine
                """,
                list(verdict.related_event_ids),
                verdict.reason,
            )

    status = await conn.execute(
        """
        INSERT INTO fct_outreach_touch (
            event_id, account_id, account_domain, member_id, channel, direction, touch_type,
            sender_type, sender_system, sender_ref, message_id, is_probable_machine, machine_reason,
            occurred_at
        ) VALUES ($1, $2::uuid, $3, $4::uuid, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
        ON CONFLICT DO NOTHING
        """,
        event["event_id"],
        resolved.account_id,
        resolved.domain,
        resolved.member_id,
        touch.channel,
        touch.direction,
        touch.touch_type,
        event.get("sender_type") or "UNKNOWN",
        event.get("sender_system") or event.get("crm_source") or "UNKNOWN",
        event.get("sender_ref"),
        event.get("message_id"),
        verdict is not None,
        verdict.reason if verdict else None,
        occurred_at,
    )
    return bool(status.endswith(" 1"))


async def _detect_machine(conn: Any, event: dict[str, Any], occurred_at: datetime) -> Any:
    kind = event["engagement_type"]
    delivered_at, clicks = None, []
    if kind == "CLICKED" and event.get("message_id"):
        rows = await conn.fetch(
            """
            SELECT event_id, engagement_type, occurred_at, properties ->> 'click_url' AS url
            FROM raw_email_engagements
            WHERE message_id = $1 AND contact_email = $2 AND event_id <> $3
              AND engagement_type IN ('SENT', 'DELIVERED', 'CLICKED')
            """,
            event["message_id"],
            (event.get("contact_email") or "").lower(),
            event["event_id"],
        )
        arrivals = [r["occurred_at"] for r in rows if r["engagement_type"] != "CLICKED"]
        delivered_at = max(arrivals, default=None)
        clicks = [
            Click(r["event_id"], r["url"], r["occurred_at"])
            for r in rows
            if r["engagement_type"] == "CLICKED"
        ]
    return detect_machine_activity(
        engagement_type=kind,
        occurred_at=occurred_at,
        provider_flag=event.get("is_probable_machine", False),
        user_agent=event.get("user_agent"),
        url=event.get("click_url"),
        delivered_at=delivered_at,
        earlier_clicks=clicks,
    )


async def insert_deal(conn: Any, event: dict[str, Any], resolved: EnrichedEvent) -> bool:
    """Add the known state of a deal to its history. Returns True if a row was added."""
    if not event.get("deal_id") or resolved.account_id is None:
        return False
    if not event["activity_type"].startswith("DEAL_"):
        return False
    stage = event.get("deal_stage")
    close_date = event.get("close_date")
    status = await conn.execute(
        """
        INSERT INTO deals (event_id, crm_source, external_id, account_id, account_domain,
                           stage, amount_usd, close_date, result, occurred_at)
        VALUES ($1, $2, $3, $4::uuid, $5, $6, $7::float8::numeric, $8, $9, $10)
        ON CONFLICT (event_id) DO NOTHING
        """,
        event["event_id"],
        event["crm_source"],
        event["deal_id"],
        resolved.account_id,
        resolved.domain,
        stage,
        event.get("deal_value_usd"),
        date.fromisoformat(close_date) if close_date else None,
        event.get("deal_result") or deal_result(stage),
        event_time(event),
    )
    return bool(status.endswith(" 1"))


def deal_result(stage: str | None) -> str:
    """Return WON, LOST or OPEN from a stage name such as ``closedwon`` or ``Closed Lost``."""
    name = (stage or "").lower().replace(" ", "").replace("_", "")
    if "closedwon" in name:
        return "WON"
    if "closedlost" in name:
        return "LOST"
    return "OPEN"
