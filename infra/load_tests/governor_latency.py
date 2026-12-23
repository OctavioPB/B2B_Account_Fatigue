"""Response time of the Governor over HTTP, with its own database and API process.

    python -m infra.load_tests.governor_latency

20 clients send reservations for 200 accounts for 15 seconds. Exit code 1 if the p99
is 100 ms or more, or any request fails.
"""

from __future__ import annotations

import asyncio
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
import pgserver
import psycopg2

from governor.senders import issue_credential
from storage.migrate import create_tenant, migrate_public

_PORT = 8765
_SECRET = "load-test-secret-with-more-than-32-characters"  # noqa: S105 - only for this run
_CLIENTS, _WARM_UP, _DURATION, _LIMIT_MS = 20, 3, 15, 100

_SEED = """
    SET search_path = tenant_load;
    INSERT INTO accounts (domain) SELECT 'account' || i || '.com' FROM generate_series(1, 200) i;
    INSERT INTO fct_outreach_touch (event_id, account_id, account_domain, channel, direction,
                                    touch_type, occurred_at)
    SELECT gen_random_uuid()::text, id, domain, 'EMAIL', 'OUTBOUND', 'EMAIL_SENT',
           NOW() - random() * INTERVAL '60 days'
    FROM accounts, generate_series(1, 250);
    INSERT INTO governor_senders (name, kind, channels, purposes, created_by)
    VALUES ('load', 'AGENT', '{EMAIL}', '{DEAL}', 'load') RETURNING id::text
"""


async def _measure(credential: str) -> tuple[list[float], int]:
    times: list[float] = []
    failed = 0

    async def _client(http: httpx.AsyncClient) -> None:
        nonlocal failed
        started = time.monotonic()
        while (elapsed := time.monotonic() - started) < _WARM_UP + _DURATION:
            body = {
                "account": f"account{random.randint(1, 200)}.com",
                "channel": "EMAIL",
                "purpose": "DEAL",
                "idempotency_key": uuid.uuid4().hex,
            }
            sent = time.perf_counter()
            response = await http.post("/v1/governor/reservations", json=body)
            if elapsed > _WARM_UP:
                times.append((time.perf_counter() - sent) * 1000)
            failed += response.status_code != 200
            await asyncio.sleep(random.uniform(0.1, 0.5))

    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{_PORT}", headers={"Authorization": f"Bearer {credential}"}
    ) as http:
        for _ in range(100):
            try:
                await http.get("/health")
                break
            except httpx.TransportError:
                await asyncio.sleep(0.2)
        await asyncio.gather(*(_client(http) for _ in range(_CLIENTS)))
    return sorted(times), failed


def main() -> int:
    """Command-line entry point."""
    directory = Path(tempfile.mkdtemp(prefix="harmoni-load-"))
    server = pgserver.get_server(directory / "data", cleanup_mode="stop")
    url = server.get_uri()
    migrate_public(url)
    tenant = create_tenant(url, "load", "Load test")
    conn = psycopg2.connect(url)
    with conn, conn.cursor() as cursor:
        cursor.execute(_SEED)
        sender = {"name": "load", "credential_version": 1, "rate_limit_rpm": 6000}
        sender["id"] = cursor.fetchone()[0]
    conn.autocommit = True
    with conn.cursor() as cursor:
        cursor.execute("ANALYZE")
    conn.close()
    environment = {
        **os.environ,
        "DATABASE_URL": url,
        "API_SECRET_KEY": _SECRET,
        "HARMONI_ADMIN_TOKEN": "load",
        "FEATURE_GOVERNOR": "true",
        "RATE_LIMIT_ENABLED": "false",
        "LOG_LEVEL": "WARNING",
    }
    command = [sys.executable, "-m", "uvicorn", "api.main:app", "--port", str(_PORT)]
    api = subprocess.Popen([*command, "--log-level", "warning"], env=environment)  # noqa: S603
    try:
        credential = issue_credential(str(tenant["id"]), sender, _SECRET, "HS256")
        times, failed = asyncio.run(_measure(credential))
    finally:
        api.terminate()
        api.wait()
        server.cleanup()
        shutil.rmtree(directory, ignore_errors=True)
    p50, p95, p99 = (times[int(len(times) * q)] for q in (0.5, 0.95, 0.99))
    print(f"{len(times)} requests, {failed} failed")
    print(f"p50 {p50:.0f} ms, p95 {p95:.0f} ms, p99 {p99:.0f} ms (limit {_LIMIT_MS} ms)")
    return int(failed > 0 or p99 >= _LIMIT_MS)


if __name__ == "__main__":
    raise SystemExit(main())
