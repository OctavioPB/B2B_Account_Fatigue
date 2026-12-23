"""One event through the running containers: API, Kafka, consumer, jobs, API.

Start the stack first: docker compose up -d --build api consumer webhook-worker
"""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest

BASE = os.getenv("E2E_API_URL", "http://localhost:8000")
DOMAIN = "e2e-company.com"


def _wait(check, seconds: float = 90.0):
    """Repeat the check until it returns a value."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if (value := check()) is not None:
            return value
        time.sleep(1)
    raise AssertionError("Timed out")


@pytest.mark.e2e
def test_event_reaches_scores_and_recommendation():
    slug = f"e2e-{uuid.uuid4().hex[:8]}"
    with httpx.Client(base_url=BASE, timeout=30) as client:
        created = client.post(
            "/v1/tenants",
            json={"slug": slug, "display_name": "E2E"},
            headers={"Authorization": f"Bearer {os.environ['HARMONI_ADMIN_TOKEN']}"},
        )
        assert created.status_code == 201, created.text
        token = jwt.encode(
            {
                "sub": created.json()["id"],
                "role": "seller",
                "exp": datetime.now(UTC) + timedelta(hours=1),
            },
            os.environ["API_SECRET_KEY"],
            algorithm="HS256",
        )
        client.headers["Authorization"] = f"Bearer {token}"
        assert client.get(f"/v1/accounts/{DOMAIN}").status_code == 404

        signal = {
            "member_email": f"cfo@{DOMAIN}",
            "signal_type": "email_click",
            "channel": "email",
            "occurred_at": datetime.now(UTC).isoformat(),
        }
        for _ in range(2):  # the second is a duplicate
            sent = client.post(f"/v1/accounts/{DOMAIN}/signals", json=signal)
            assert sent.status_code == 202, sent.text

        def stored():
            response = client.get(f"/v1/accounts/{DOMAIN}/timeline")
            return response.json() if response.status_code == 200 and response.json() else None

        assert len(_wait(stored)) == 1

        subprocess.run(
            ["docker", "compose", "run", "--rm", "--no-deps", "api"]
            + ["python", "-m", "pipelines.jobs", "all", "--tenant", slug],
            check=True,
            timeout=120,
        )
        summary = client.get(f"/v1/accounts/{DOMAIN}").json()
        assert summary["data_as_of"] is not None
        assert summary["signal_coverage"]["sources_connected"] == ["email"]
        for part in ("fatigue", "intent", "churn", "current_nba"):
            assert summary[part] is not None, part
