"""What senders do while the Governor is unavailable."""

from __future__ import annotations

import json

import httpx
import pytest

from governor.client import GovernorClient


class Service:
    """A Governor that can be switched off."""

    def __init__(self) -> None:
        self.failure: Exception | int | None = None
        self.received: list[tuple[str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if isinstance(self.failure, Exception):
            raise self.failure
        if self.failure:
            return httpx.Response(self.failure)
        body = json.loads(request.content) if request.content else {}
        self.received.append((request.url.path, body))
        if request.url.path.endswith(("confirm", "release")):
            return httpx.Response(204)
        return httpx.Response(200, json={"id": "r1", "decision": "ALLOW", "rule_id": "x"})


@pytest.fixture
def service():
    return Service()


@pytest.fixture
def client(service, tmp_path):
    http = httpx.Client(transport=httpx.MockTransport(service))
    return GovernorClient("https://api.test", "t", tmp_path / "pending.jsonl", http)


def test_normal_use(client, service):
    answer = client.reserve("acme.com", "EMAIL", "DEAL", key="m1", recipient="a@acme.com")
    assert client.confirm(answer["id"])
    assert [path for path, _ in service.received] == [
        "/v1/governor/reservations",
        "/v1/governor/reservations/r1/confirm",
    ]


@pytest.mark.parametrize("failure", [httpx.ConnectError("x"), httpx.ReadTimeout("x"), 503, 429])
def test_automated_senders_wait(client, service, failure):
    service.failure = failure
    for answer in (
        client.check("acme.com", "EMAIL", "DEAL"),
        client.reserve("acme.com", "EMAIL", "DEAL", key="m1"),
    ):
        assert (answer["decision"], answer["rule_id"]) == ("DELAY", "governor_unavailable")
    assert not client.confirm("r1")


def test_overrides_are_recorded_when_the_service_returns(client, service):
    service.failure = httpx.ConnectError("x")
    for account in ("a.com", "b.com"):
        answer = client.override(account, "PHONE", "DEAL", "SERVICE_UNAVAILABLE")
        assert answer["decision"] == "ALLOW"
    assert client.record_pending() == 0
    service.failure = None
    assert client.record_pending() == 2
    assert client.record_pending() == 0
    assert [body["account"] for _, body in service.received] == ["a.com", "b.com"]
    assert all(body["contacted_at"] and body["idempotency_key"] for _, body in service.received)


def test_rejected_request_is_an_error_not_a_wait(client, service):
    service.failure = 401
    with pytest.raises(httpx.HTTPStatusError):
        client.check("acme.com", "EMAIL", "DEAL")
