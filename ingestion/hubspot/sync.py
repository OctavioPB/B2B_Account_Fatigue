"""Imports the last 90 days from HubSpot and then only what changed.

Every object type is read in time windows. Inside a window, records are read by
increasing id and the last id is saved after each page, so an interrupted import
continues where it stopped. Paging by id also avoids the limit of 10,000 results
per search. Events have stable ids, so reading a record twice stores it once.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from identity.resolver import normalize_domain
from ingestion.connectors.base import BaseConnector
from ingestion.connectors.crm import CRMActivityConnector
from ingestion.connectors.email import EmailEngagementConnector
from ingestion.hubspot import mapping
from ingestion.hubspot.client import PAGE_SIZE, HubSpotClient, HubSpotError
from ingestion.kafka.producer import HarmoniProducer
from storage.tenancy import TenantDatabase

logger = logging.getLogger(__name__)

IMPORT_WINDOW = timedelta(days=90)
# Search results can lag behind a change, so consecutive windows overlap
_OVERLAP = timedelta(minutes=10)
_SOURCE = "HUBSPOT"
_MARKETING = "marketing_emails"


class Publisher(Protocol):
    """Accepts events in the format of the connectors."""

    async def publish(self, kind: str, events: list[dict[str, Any]]) -> None:
        """Return only after every event is safely stored."""


class KafkaPublisher:
    """Sends events to Kafka and waits for the confirmation."""

    def __init__(self, producer: HarmoniProducer, tenant_id: str) -> None:
        self._producer = producer
        self._tenant_id = tenant_id
        self._connectors: dict[str, BaseConnector] = {
            "crm": CRMActivityConnector(producer),
            "email": EmailEngagementConnector(producer),
        }

    async def publish(self, kind: str, events: list[dict[str, Any]]) -> None:
        """Queue the events. Raises if Kafka does not confirm all of them."""

        def _send() -> int:
            for event in events:
                self._connectors[kind].ingest({**event, "tenant_id": self._tenant_id})
            return self._producer.flush()

        if await asyncio.to_thread(_send):
            raise RuntimeError("Kafka did not confirm every event")


@dataclass(slots=True)
class _Window:
    start: datetime
    end: datetime
    cursor: str | None
    is_first: bool


class HubSpotSync:
    """Reads one tenant's HubSpot account."""

    def __init__(self, db: TenantDatabase, client: HubSpotClient, publisher: Publisher) -> None:
        self._db = db
        self._client = client
        self._publisher = publisher
        self._domains: set[str] = set()

    async def run(self, now: datetime | None = None) -> dict[str, int]:
        """Read every object type.

        Returns:
            Number of records read per type.

        Raises:
            HubSpotError: After the other types are done, if one of them failed.
        """
        now = now or datetime.now(UTC)
        counts: dict[str, int] = {}
        failures: list[str] = []
        for name in [*(spec.name for spec in mapping.OBJECTS), _MARKETING]:
            window = await self._open_window(name, now)
            try:
                counts[name] = await self._read(name, window)
            except HubSpotError as exc:
                await self._mark(name, "FAILED", str(exc))
                if name == _MARKETING and exc.status == 403:
                    logger.info("Marketing emails are not available for this account")
                    continue
                failures.append(f"{name}: {exc}")
            else:
                await self._mark(name, "DONE", None)
        if failures:
            raise HubSpotError("; ".join(failures))
        return counts

    async def _read(self, name: str, window: _Window) -> int:
        if name == _MARKETING:
            return await self._marketing(window)
        spec = next(s for s in mapping.OBJECTS if s.name == name)
        total = 0
        while True:
            records = await self._client.search(
                spec.name, spec.properties, self._filters(spec, window)
            )
            if not records:
                return total
            events = await self._events(spec, records)
            await self._publisher.publish("crm", events)
            self._remember(events)
            window.cursor = str(max(int(r["id"]) for r in records))
            total += len(records)
            await self._save_cursor(name, window.cursor, len(records))
            if len(records) < PAGE_SIZE:
                return total

    @staticmethod
    def _filters(spec: mapping.ObjectSpec, window: _Window) -> list[list[dict[str, Any]]]:
        def condition(name: str, operator: str, value: str) -> dict[str, Any]:
            return {"propertyName": name, "operator": operator, "value": value}

        def ms(value: datetime) -> str:
            return str(int(value.timestamp() * 1000))

        common = [
            condition("hs_object_id", "GT", window.cursor or "0"),
            condition(spec.modified, "LTE", ms(window.end)),
            *spec.filters,
        ]
        groups = [[*common, condition(spec.modified, "GTE", ms(window.start))]]
        if window.is_first and spec.activities is not None:
            # An old activity that was edited recently is not recent contact
            groups[0].append(condition("hs_timestamp", "GTE", ms(window.start)))
        if window.is_first and spec.name == "deals":
            # An open deal matters even if nobody edited it for 90 days
            groups.append([*common, condition("hs_is_closed", "EQ", "false")])
        return groups

    async def _events(
        self, spec: mapping.ObjectSpec, records: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        ids = [str(r["id"]) for r in records]
        if spec.name == "deals":
            links = await self._client.associations("deals", "companies", ids)
            owner = {deal: found[0] for deal, found in links.items() if found}
            companies = await self._companies(owner.values())
            return [
                mapping.deal_event(r, owner[str(r["id"])], companies[owner[str(r["id"])]])
                for r in records
                if owner.get(str(r["id"])) in companies
            ]
        if spec.name == "contacts":
            people = await self._people({str(r["id"]): r["properties"] for r in records})
            return [mapping.contact_event(r, people[str(r["id"])]) for r in records]

        links = await self._client.associations(spec.name, "contacts", ids)
        contacts = await self._client.read(
            "contacts",
            [c for found in links.values() for c in found],
            mapping.CONTACT_PROPERTIES,
        )
        people = await self._people(contacts)
        return [
            event
            for r in records
            for event in mapping.engagement_events(
                spec, r, [people[c] for c in links.get(str(r["id"]), []) if c in people]
            )
        ]

    async def _companies(self, ids: Any) -> dict[str, dict[str, Any]]:
        return await self._client.read("companies", ids, mapping.COMPANY_PROPERTIES)

    async def _people(self, contacts: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        companies = await self._companies(
            [
                str(c["associatedcompanyid"])
                for c in contacts.values()
                if c.get("associatedcompanyid")
            ]
        )
        return {
            contact_id: mapping.person_fields(
                contact_id, contact, companies.get(str(contact.get("associatedcompanyid")))
            )
            for contact_id, contact in contacts.items()
        }

    def _remember(self, events: list[dict[str, Any]]) -> None:
        for event in events:
            for value in (event.get("contact_email"), event.get("company_domain")):
                if value:
                    self._domains.add(normalize_domain(value))

    async def _marketing(self, window: _Window) -> int:
        async with self._db.acquire() as conn:
            rows = await conn.fetch("SELECT domain FROM accounts WHERE is_active")
        known = self._domains | {r["domain"] for r in rows}
        total = 0
        while True:
            page, offset = await self._client.email_events(window.start, window.end, window.cursor)
            # A newsletter reaches thousands of companies. Keep only accounts in a sales process
            events = [
                event
                for raw in page
                if (event := mapping.marketing_event(raw)) is not None
                and normalize_domain(event["recipient_email"]) in known
            ]
            await self._publisher.publish("email", events)
            total += len(events)
            if offset is None:
                return total
            window.cursor = offset
            await self._save_cursor(_MARKETING, offset, len(events))

    # ------------------------------------------------------------------
    # Progress
    # ------------------------------------------------------------------

    async def _open_window(self, name: str, now: datetime) -> _Window:
        """Continue an unfinished window, or open the next one."""
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM import_progress WHERE source = $1 AND object_type = $2",
                _SOURCE,
                name,
            )
            if row is not None and row["status"] != "DONE":
                window = _Window(row["window_start"], row["window_end"], row["cursor"], False)
                # The first window is as long as the import period
                window.is_first = window.end - window.start >= IMPORT_WINDOW
                await conn.execute(
                    """
                    UPDATE import_progress SET status = 'RUNNING', error = NULL, updated_at = NOW()
                    WHERE source = $1 AND object_type = $2
                    """,
                    _SOURCE,
                    name,
                )
                return window
            start = row["window_end"] - _OVERLAP if row else now - IMPORT_WINDOW
            await conn.execute(
                """
                INSERT INTO import_progress (source, object_type, window_start, window_end)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (source, object_type) DO UPDATE SET
                    window_start = EXCLUDED.window_start, window_end = EXCLUDED.window_end,
                    cursor = NULL, status = 'RUNNING', error = NULL, updated_at = NOW()
                """,
                _SOURCE,
                name,
                start,
                now,
            )
        return _Window(start, now, None, row is None)

    async def _save_cursor(self, name: str, cursor: str, records: int) -> None:
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE import_progress
                SET cursor = $3, records = records + $4, updated_at = NOW()
                WHERE source = $1 AND object_type = $2
                """,
                _SOURCE,
                name,
                cursor,
                records,
            )

    async def _mark(self, name: str, status: str, error: str | None) -> None:
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE import_progress SET status = $3, error = $4, updated_at = NOW()
                WHERE source = $1 AND object_type = $2
                """,
                _SOURCE,
                name,
                status,
                error,
            )
