"""Client for senders written in Python. It shows how to behave when harmoni is down.

    governor = GovernorClient("https://api.harmoni.io", credential)
    answer = governor.reserve("acme.com", "EMAIL", "DEAL", recipient="cfo@acme.com", key="msg-81")
    if answer["decision"] == "ALLOW":
        send()
        governor.confirm(answer["id"])

A sender must wait whenever the answer is not ALLOW. That includes no answer:
the client then returns DELAY with the rule ``governor_unavailable``.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_RETRY = timedelta(minutes=5)


class GovernorClient:
    """Calls the Governor's REST API.

    Args:
        base_url: Address of the API, without ``/v1``.
        token: A sender's credential, or a person's token for overrides.
        pending_file: Where overrides wait while the service is down.
        http: Replaces the HTTP client in tests.
        timeout: Seconds before the service counts as unavailable.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        pending_file: Path | None = None,
        http: httpx.Client | None = None,
        timeout: float = 2.0,
    ) -> None:
        self._http = http or httpx.Client(timeout=timeout)
        self._url = f"{base_url.rstrip('/')}/v1/governor"
        self._headers = {"Authorization": f"Bearer {token}"}
        self._pending = pending_file

    def check(self, account: str, channel: str, purpose: str, **person: str) -> dict[str, Any]:
        """Ask without holding budget. ``person`` is ``recipient`` or ``role``."""
        body = {"account": account, "channel": channel, "purpose": purpose, **person}
        return self._ask("/check", body)

    def reserve(
        self, account: str, channel: str, purpose: str, key: str, **person: str
    ) -> dict[str, Any]:
        """Ask and hold budget. Use the same ``key`` when repeating a request."""
        body = {
            "account": account,
            "channel": channel,
            "purpose": purpose,
            "idempotency_key": key,
            **person,
        }
        return self._ask("/reservations", body)

    def confirm(self, reservation_id: str) -> bool:
        """Say that the contact happened. Returns False if the service did not answer.

        Nothing is lost then: the contact is found in the CRM later.
        """
        return self._close(reservation_id, "confirm")

    def release(self, reservation_id: str) -> bool:
        """Say that the contact will not happen. Without it, the reservation ends by itself."""
        return self._close(reservation_id, "release")

    def override(
        self, account: str, channel: str, purpose: str, reason: str, **person: str
    ) -> dict[str, Any]:
        """Contact against a limit, as a person. Recorded later if the service is down."""
        body = {
            "account": account,
            "channel": channel,
            "purpose": purpose,
            "reason": reason,
            "idempotency_key": str(uuid.uuid4()),
            **person,
        }
        response = self._send("/overrides", body)
        if response is not None:
            response.raise_for_status()
            answer: dict[str, Any] = response.json()
            return answer
        if self._pending is None:
            raise RuntimeError("The Governor is unavailable and no pending_file is set")
        body["contacted_at"] = datetime.now(UTC).isoformat()
        with self._pending.open("a", encoding="utf-8") as file:
            file.write(json.dumps(body) + "\n")
        return {"id": None, "decision": "ALLOW", "rule_id": "governor_unavailable"}

    def record_pending(self) -> int:
        """Send the overrides that were made while the service was down. Returns how many."""
        if self._pending is None or not self._pending.exists():
            return 0
        waiting = self._pending.read_text(encoding="utf-8").splitlines()
        sent = 0
        for line in waiting:
            response = self._send("/overrides", json.loads(line))
            if response is None:
                break
            if response.is_error:
                # Repeating it would fail again, and it must not block the others
                logger.error("Override not recorded: %s %s", response.status_code, line)
            sent += 1
        self._pending.write_text("".join(f"{line}\n" for line in waiting[sent:]), encoding="utf-8")
        return sent

    def _ask(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        response = self._send(path, body)
        if response is None:
            return {
                "id": None,
                "decision": "DELAY",
                "rule_id": "governor_unavailable",
                "reason": "The Governor did not answer. Automated senders must wait",
                "retry_at": (datetime.now(UTC) + _RETRY).isoformat(),
            }
        response.raise_for_status()
        answer: dict[str, Any] = response.json()
        return answer

    def _close(self, reservation_id: str, action: str) -> bool:
        response = self._send(f"/reservations/{reservation_id}/{action}", None)
        if response is None:
            return False
        response.raise_for_status()
        return True

    def _send(self, path: str, body: dict[str, Any] | None) -> httpx.Response | None:
        """Return the response, or None if the service is unavailable or overloaded."""
        try:
            response = self._http.post(self._url + path, json=body, headers=self._headers)
        except httpx.TransportError as exc:
            logger.warning("Governor unavailable: %s", type(exc).__name__)
            return None
        return None if response.status_code >= 500 or response.status_code == 429 else response
