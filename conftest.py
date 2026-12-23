"""Fixtures shared by every test suite."""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import pytest

from storage.tenancy import Tenant, TenantDatabase, create_pool


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    """A migrated, empty database: DATABASE_TEST_URL if set, otherwise an embedded server."""
    from storage.migrate import migrate_public

    configured = os.getenv("DATABASE_TEST_URL")
    if configured:
        migrate_public(configured)
        yield configured
        return

    pgserver = pytest.importorskip("pgserver")
    directory = Path(tempfile.mkdtemp(prefix="harmoni-pg-"))
    server = pgserver.get_server(directory / "data", cleanup_mode="stop")
    url = server.get_uri()
    migrate_public(url)
    yield url
    server.cleanup()
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture(scope="session")
def make_tenant(postgres_url: str) -> Callable[..., Tenant]:
    """Create a tenant with its own migrated schema."""
    from storage.migrate import create_tenant

    def _make(prefix: str = "t") -> Tenant:
        row = create_tenant(postgres_url, f"{prefix}-{uuid.uuid4().hex[:8]}", "Test tenant")
        return Tenant(str(row["id"]), row["slug"], row["schema_name"])

    return _make


@pytest.fixture
async def pg_pool(postgres_url: str) -> AsyncIterator[object]:
    """A connection pool on the test database."""
    pool = await create_pool(postgres_url, min_size=0, max_size=20)
    yield pool
    await pool.close()


@pytest.fixture
async def tenant_db(pg_pool, make_tenant) -> TenantDatabase:  # noqa: ANN001
    """A new tenant's database."""
    return TenantDatabase(pg_pool, make_tenant())
