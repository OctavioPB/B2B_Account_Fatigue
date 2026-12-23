"""Consumer service: Kafka events to PostgreSQL.

Run with ``python -m ingestion.service``.

Delivery is at least once and storage is idempotent. An offset is committed only
after the event is stored, or after an event that can never be stored is in the
dead-letter topic.
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import time
from typing import Any, Protocol

import asyncpg
from confluent_kafka import Message

from identity.pipeline import ResolutionPipeline
from identity.quarantine import QuarantineQueue
from identity.repository import (
    AccountRepository,
    CommitteeMemberRepository,
    QuarantineRepository,
)
from identity.resolver import AsyncAccountResolver
from ingestion import writers
from ingestion.kafka import topics
from ingestion.kafka.consumer import ConsumedMessage, HarmoniConsumer
from ingestion.kafka.producer import HarmoniProducer
from ingestion.writers import InvalidEventError
from storage.config import StorageSettings, get_storage_settings
from storage.tenancy import Tenant, TenantDatabase, TenantDirectory, create_pool

logger = logging.getLogger(__name__)

GROUP_ID = "harmoni.ingestion.store"
SOURCE_TOPICS = [t for t in topics.ALL_TOPICS if t is not topics.DLQ]
_TENANT_CACHE_SECONDS = 60.0

# Errors caused by the event itself. Everything else is retried.
_INVALID_EVENT_ERRORS = (InvalidEventError, KeyError, TypeError, ValueError, asyncpg.DataError)


class EventProcessor:
    """Resolves and stores one event in its tenant's schema."""

    def __init__(self, directory: TenantDirectory, default_tenant_slug: str = "") -> None:
        self._directory = directory
        self._default_slug = default_tenant_slug
        self._databases: dict[str, tuple[float, TenantDatabase]] = {}

    async def process(self, topic: str, event: dict[str, Any]) -> str:
        """Store an event and everything derived from it in one transaction.

        Returns:
            ``stored``, ``duplicate`` or ``quarantined``.

        Raises:
            InvalidEventError: If the event can never be stored.
        """
        if not event.get("event_id"):
            raise InvalidEventError("Event has no event_id")
        db = await self._database(event.get("tenant_id"))
        async with db.transaction() as conn:
            if await writers.is_stored(conn, topic, event["event_id"]):
                return "duplicate"

            accounts = AccountRepository(db)
            pipeline = ResolutionPipeline(
                resolver=AsyncAccountResolver(accounts),
                account_repo=accounts,
                member_repo=CommitteeMemberRepository(db),
                quarantine=QuarantineQueue(QuarantineRepository(db)),
            )
            resolved = await pipeline.process(
                writers.resolution_input(topic, event),
                json.loads(json.dumps(event, default=str)),
                enrich_new_accounts=False,
            )
            if resolved.needs_quarantine:
                if resolved.quarantine_id is None:
                    raise RuntimeError("The event could not be quarantined")
                return "quarantined"
            if resolved.account_id is None:
                raise RuntimeError("The account could not be created")

            if not await writers.insert_raw(conn, topic, event, resolved.domain):
                return "duplicate"
            await writers.insert_touch(conn, topic, event, resolved)
            if topic == topics.CRM_CONTACT_ACTIVITY.name:
                await writers.insert_deal(conn, event, resolved)
                if event.get("crm_company_id") and resolved.domain:
                    await accounts.upsert_crm_xref(
                        resolved.domain,
                        event["crm_source"],
                        event["crm_company_id"],
                        event.get("company_name"),
                    )
        return "stored"

    async def _database(self, tenant_id: str | None) -> TenantDatabase:
        key = tenant_id or ""
        cached = self._databases.get(key)
        if cached is not None and cached[0] > time.monotonic():
            return cached[1]
        tenant: Tenant | None = None
        if tenant_id:
            tenant = await self._directory.by_id(tenant_id)
        elif self._default_slug:
            tenant = await self._directory.by_slug(self._default_slug)
        if tenant is None:
            raise InvalidEventError("Event has no active tenant")
        database = self._directory.database(tenant)
        self._databases[key] = (time.monotonic() + _TENANT_CACHE_SECONDS, database)
        return database


class Consumer(Protocol):
    """The part of HarmoniConsumer used by the service."""

    def batch_poll(self, max_messages: int = 100, timeout: float = 1.0) -> list[ConsumedMessage]:
        """Return the next messages."""

    def commit_batch(self, messages: list[ConsumedMessage]) -> None:
        """Commit processed messages."""


class DeadLetters(Protocol):
    """The part of HarmoniProducer used by the service."""

    def send_to_dlq(
        self,
        source_topic: str,
        original_key: bytes | None,
        original_value: bytes | None,
        error: Exception,
        failure_stage: str = "SERIALIZATION",
        source_partition: int = -1,
        source_offset: int = -1,
    ) -> bool:
        """Queue a message for the dead-letter topic."""

    def flush(self, timeout: float = 30.0) -> int:
        """Wait for delivery. Returns the number of undelivered messages."""


class IngestionService:
    """Runs the consume, store and commit loop."""

    def __init__(
        self,
        consumer: Consumer,
        processor: EventProcessor,
        dead_letters: DeadLetters,
        max_attempts: int = 5,
        retry_delay: float = 1.0,
    ) -> None:
        self._consumer = consumer
        self._processor = processor
        self._dead_letters = dead_letters
        self._max_attempts = max_attempts
        self._retry_delay = retry_delay
        self._stopping = asyncio.Event()

    def stop(self) -> None:
        """Finish the current event, commit it and leave the loop."""
        self._stopping.set()

    async def run(self) -> None:
        """Process events until stop() is called.

        Raises:
            Exception: If an event still fails after every attempt. Its offset is
                not committed, so it is delivered again after a restart.
        """
        while not self._stopping.is_set():
            batch = await asyncio.to_thread(self._consumer.batch_poll, 100, 1.0)
            if batch:
                await self.handle_batch(batch)

    async def handle_batch(self, batch: list[ConsumedMessage]) -> None:
        """Store a batch and commit what was stored, even if a later event fails."""
        done: list[ConsumedMessage] = []
        try:
            for message in batch:
                if self._stopping.is_set():
                    break
                await self._handle(message)
                done.append(message)
        finally:
            if done:
                await asyncio.to_thread(self._consumer.commit_batch, done)

    async def _handle(self, message: ConsumedMessage) -> None:
        for attempt in range(1, self._max_attempts + 1):
            try:
                outcome = await self._processor.process(message.topic, message.value)
                logger.debug("%s offset=%d: %s", message.topic, message.offset, outcome)
                return
            except _INVALID_EVENT_ERRORS as exc:
                await asyncio.to_thread(self._send_to_dlq, message, exc)
                return
            except Exception as exc:
                if attempt == self._max_attempts:
                    raise
                delay = min(self._retry_delay * 2 ** (attempt - 1), 30.0)
                logger.warning(
                    "Attempt %d for %s offset=%d failed (%s). Retrying in %.1fs",
                    attempt,
                    message.topic,
                    message.offset,
                    type(exc).__name__,
                    delay,
                )
                await asyncio.sleep(delay)

    def _send_to_dlq(self, message: ConsumedMessage, error: Exception) -> None:
        queued = self._dead_letters.send_to_dlq(
            source_topic=message.topic,
            original_key=(message.key or "").encode(),
            original_value=json.dumps(message.value, default=str).encode(),
            error=error,
            failure_stage="PROCESSING",
            source_partition=message.partition,
            source_offset=message.offset,
        )
        if not queued or self._dead_letters.flush():
            raise RuntimeError("The event could not be sent to the dead-letter topic")


def undecodable_to_dlq(dead_letters: DeadLetters) -> Any:
    """Return a handler that keeps messages that are not valid Avro."""

    def _handle(message: Message, error: Exception) -> None:
        if not isinstance(error, ValueError | EOFError | IndexError | KeyError):
            raise error  # for example, the Schema Registry is down: do not skip the message
        key = message.key()
        queued = dead_letters.send_to_dlq(
            source_topic=message.topic() or "",
            original_key=key.encode() if isinstance(key, str) else key,
            original_value=message.value(),
            error=error,
            failure_stage="CONSUME",
            source_partition=message.partition() or 0,
            source_offset=message.offset() or 0,
        )
        if not queued or dead_letters.flush():
            raise RuntimeError("The message could not be sent to the dead-letter topic")

    return _handle


async def main(settings: StorageSettings | None = None) -> None:
    """Connect to Kafka and PostgreSQL and run until the process is stopped."""
    from ingestion.kafka.admin import ensure_topics_exist
    from ingestion.kafka.config import KafkaConfig
    from ingestion.kafka.schema_registry import SchemaRegistryManager

    cfg = settings or get_storage_settings()
    kafka = KafkaConfig()
    ensure_topics_exist(kafka.bootstrap_servers)
    pool = await create_pool(cfg.database_url, cfg.database_pool_min, cfg.database_pool_max)
    producer = HarmoniProducer.from_env()
    consumer = HarmoniConsumer(
        kafka,
        SchemaRegistryManager(kafka.schema_registry_url),
        GROUP_ID,
        SOURCE_TOPICS,
        on_undecodable=undecodable_to_dlq(producer),
    )
    service = IngestionService(
        consumer, EventProcessor(TenantDirectory(pool), cfg.default_tenant_slug), producer
    )
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        try:
            loop.add_signal_handler(getattr(signal, name), service.stop)
        except NotImplementedError:  # Windows
            signal.signal(getattr(signal, name), lambda *_: service.stop())
    try:
        await service.run()
    finally:
        consumer.close()
        producer.flush()
        await pool.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
