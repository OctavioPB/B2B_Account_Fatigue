"""Many tenants through one small PgBouncer pool, with TLS."""

from __future__ import annotations

import asyncio
import os
import random
import shutil
import socket
import subprocess
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from storage.tenancy import TenantDatabase, create_pool

# CI sets this, so that the test cannot be skipped there
_REQUIRED = os.getenv("REQUIRE_PGBOUNCER") == "1"

pytestmark = pytest.mark.skipif(
    not _REQUIRED and shutil.which("pgbouncer") is None, reason="pgbouncer is not installed"
)


@pytest.fixture
def pgbouncer_url(postgres_url, tmp_path):
    url = urlsplit(postgres_url)
    host = url.hostname or parse_qs(url.query)["host"][0]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    cert, key = tmp_path / "server.crt", tmp_path / "server.key"
    subprocess.run(  # noqa: S603
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1"]
        + ["-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"]
        + ["-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
    )
    (tmp_path / "users.txt").write_text(f'"{url.username}" ""\n')
    config = tmp_path / "pgbouncer.ini"
    config.write_text(
        f"""
[databases]
harmoni = host={host} port={url.port or 5432} dbname={url.path.lstrip("/")} user={url.username}
[pgbouncer]
listen_addr = 127.0.0.1
listen_port = {port}
unix_socket_dir =
auth_type = trust
auth_file = {tmp_path / "users.txt"}
pool_mode = transaction
default_pool_size = 3
max_client_conn = 200
client_tls_sslmode = require
client_tls_cert_file = {cert}
client_tls_key_file = {key}
ignore_startup_parameters = extra_float_digits,options
"""
    )
    process = subprocess.Popen(["pgbouncer", str(config)])  # noqa: S603, S607
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    yield (
        f"postgresql://{url.username}@localhost:{port}/harmoni"
        f"?sslmode=verify-full&sslrootcert={cert}"
    )
    process.terminate()
    process.wait(10)


async def test_tenants_never_mix(pgbouncer_url, make_tenant):
    pool = await create_pool(pgbouncer_url, min_size=0, max_size=40)
    databases = [TenantDatabase(pool, make_tenant("pgb")) for _ in range(4)]

    async def work(i: int) -> None:
        db = databases[i % len(databases)]
        slug = db.tenant.slug
        try:
            async with db.transaction() as conn:
                await conn.execute(
                    "INSERT INTO accounts (domain, name) VALUES ($1, $2)",
                    f"a{i}.com",
                    slug,
                )
                await asyncio.sleep(random.random() / 200)
                names = {r["name"] for r in await conn.fetch("SELECT name FROM accounts")}
                assert names == {db.tenant.slug}
                assert await conn.fetchval("SELECT current_user") == db.tenant.schema_name
                if i % 7 == 0:
                    raise ConnectionAbortedError  # a rollback must reset the settings too
        except ConnectionAbortedError:
            pass

    await asyncio.gather(*(work(i) for i in range(800)))
    for _ in range(20):
        assert await pool.fetchval("SHOW search_path") == '"$user", public'
        assert await pool.fetchval("SELECT current_user = session_user")
    await pool.close()


async def test_connection_without_tls_is_refused(pgbouncer_url):
    with pytest.raises(Exception, match="(?i)tls|ssl"):
        pool = await create_pool(pgbouncer_url.split("?")[0] + "?sslmode=disable", 0, 1)
        await pool.fetchval("SELECT 1")
