"""Transactions limited to one tenant (ADR 0008).

PgBouncer uses transaction pooling, so a session-level setting could reach
another tenant's request. Every setting here is ``SET LOCAL`` and ends with the
transaction.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import asyncpg

_SCHEMA_RE = re.compile(r"^tenant_[a-z0-9_]{1,56}$")

# The open transaction of the current task: (database, connection).
_current: ContextVar[tuple[TenantDatabase, Any] | None] = ContextVar(
    "tenant_connection", default=None
)


class TenantError(RuntimeError):
    """The tenant is unknown, inactive or has an invalid schema name."""


@dataclass(frozen=True, slots=True)
class Tenant:
    """A tenant record from the shared ``tenants`` table."""

    id: str
    slug: str
    schema_name: str
    plan: str = "starter"
    rate_limit_rpm: int = 60


def schema_for_slug(slug: str) -> str:
    """Return the PostgreSQL schema name for a tenant slug."""
    return validate_schema_name(f"tenant_{slug.replace('-', '_')}")


def validate_schema_name(schema: str) -> str:
    """Return the name if it is a safe tenant schema.

    Raises:
        TenantError: If it is not, including shared schemas such as ``public``.
    """
    if not _SCHEMA_RE.match(schema):
        raise TenantError(f"Invalid tenant schema: {schema!r}")
    return schema


class TenantDatabase:
    """Connections whose transactions can only see one tenant's schema.

    Has the same ``acquire()`` as asyncpg.Pool, so repositories written for a
    pool work unchanged. Inside ``transaction()``, every ``acquire()`` of the
    same task returns the same connection, so several repositories commit or
    roll back together.
    """

    def __init__(self, pool: asyncpg.Pool, tenant: Tenant) -> None:
        self._pool = pool
        self.tenant = tenant
        self._schema = validate_schema_name(tenant.schema_name)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        """Open one tenant transaction, or a savepoint if one is already open."""
        current = _current.get()
        if current is not None and current[0] is self:
            async with current[1].transaction():
                yield current[1]
            return

        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute(f'SET LOCAL ROLE "{self._schema}"')
            await conn.execute(f'SET LOCAL search_path TO "{self._schema}"')
            token = _current.set((self, conn))
            try:
                yield conn
            finally:
                _current.reset(token)

    def acquire(self) -> Any:  # noqa: ANN401 - async context manager, as in asyncpg.Pool
        """Return a context manager for a tenant connection."""
        return self.transaction()


class TenantDirectory:
    """Reads tenant records from the shared schema."""

    _COLUMNS = "id::text, slug, schema_name, plan, rate_limit_rpm"

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def list_active(self) -> list[Tenant]:
        """Return every active tenant, ordered by slug."""
        rows = await self._pool.fetch(
            f"SELECT {self._COLUMNS} FROM public.tenants WHERE is_active ORDER BY slug"  # noqa: S608
        )
        return [Tenant(**dict(row)) for row in rows]

    async def by_id(self, tenant_id: str) -> Tenant | None:
        """Return an active tenant by id."""
        row = await self._pool.fetchrow(
            f"SELECT {self._COLUMNS} FROM public.tenants "  # noqa: S608
            "WHERE id::text = $1 AND is_active",
            tenant_id,
        )
        return Tenant(**dict(row)) if row else None

    async def by_slug(self, slug: str) -> Tenant | None:
        """Return an active tenant by slug."""
        row = await self._pool.fetchrow(
            f"SELECT {self._COLUMNS} FROM public.tenants WHERE slug = $1 AND is_active",  # noqa: S608
            slug,
        )
        return Tenant(**dict(row)) if row else None

    def database(self, tenant: Tenant) -> TenantDatabase:
        """Return the tenant-limited database for a tenant."""
        return TenantDatabase(self._pool, tenant)


async def create_pool(dsn: str, min_size: int = 1, max_size: int = 10) -> asyncpg.Pool:
    """Create a connection pool that works through PgBouncer.

    Prepared statements are not cached because transaction pooling can move the
    next statement to another server connection.
    """
    return await asyncpg.create_pool(
        dsn, min_size=min_size, max_size=max_size, statement_cache_size=0
    )
