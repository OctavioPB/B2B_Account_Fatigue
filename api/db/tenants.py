"""Resolves access tokens to tenant records."""

from __future__ import annotations

import time

import asyncpg

from storage.tenancy import Tenant, TenantDatabase, TenantDirectory


class TenantCache:
    """Looks up tenants by id and remembers them for a short time.

    The schema always comes from the tenant record, never from the token, so a
    token cannot name another tenant's schema. A deactivated tenant loses access
    when its entry expires.
    """

    def __init__(self, pool: asyncpg.Pool, ttl_seconds: float = 30.0) -> None:
        self._pool = pool
        self._directory = TenantDirectory(pool)
        self._ttl = ttl_seconds
        self._entries: dict[str, tuple[float, Tenant | None]] = {}

    async def get(self, tenant_id: str) -> Tenant | None:
        """Return the active tenant, or None."""
        entry = self._entries.get(tenant_id)
        if entry is not None and entry[0] > time.monotonic():
            return entry[1]
        tenant = await self._directory.by_id(tenant_id)
        if len(self._entries) > 10_000:
            self._entries.clear()
        self._entries[tenant_id] = (time.monotonic() + self._ttl, tenant)
        return tenant

    def database(self, tenant: Tenant) -> TenantDatabase:
        """Return the tenant-limited database."""
        return self._directory.database(tenant)
