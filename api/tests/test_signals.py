"""Conversion of API signals to events that the consumer accepts."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest

from api.exceptions import KafkaProducerError
from api.signals import SIGNAL_TYPES, KafkaSignalPublisher, to_event
from ingestion.kafka.producer import HarmoniProducer

WHEN = datetime(2026, 7, 1, tzinfo=UTC)
TENANT = str(uuid.uuid4())


@pytest.mark.parametrize("signal_type", sorted(SIGNAL_TYPES))
@pytest.mark.parametrize("email", ["alice@acme.com", "alice@gmail.com"])
def test_every_type_becomes_an_event_of_the_named_account(signal_type, email):
    signal: Any = (MagicMock(), TENANT, "acme.com", email, signal_type, WHEN, {})
    connector, event = to_event(*signal)
    assert event["account_domain"] == "acme.com"
    assert event["contact_email"] == email
    assert event["tenant_id"] == TENANT
    assert connector.topic.name.startswith("harmoni.")
    # Sending it again gives the same id, so it is stored once
    assert to_event(*signal)[1]["event_id"] == event["event_id"]


@pytest.mark.parametrize("undelivered", [0, 1])
async def test_publisher_confirms_only_what_kafka_accepted(monkeypatch, undelivered):
    producer = MagicMock()
    producer.flush.return_value = undelivered
    monkeypatch.setattr(HarmoniProducer, "from_env", lambda: producer)
    signal: Any = (TENANT, "acme.com", "a@acme.com", "email_open", WHEN, {})
    if undelivered:
        with pytest.raises(KafkaProducerError):
            await KafkaSignalPublisher().publish(*signal)
    else:
        assert uuid.UUID(await KafkaSignalPublisher().publish(*signal))
