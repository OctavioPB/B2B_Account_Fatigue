"""Tenant transactions, migrations and encryption against a real PostgreSQL."""

from __future__ import annotations

import asyncio

import asyncpg
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from storage.crypto import EncryptionError, SecretBox
from storage.migrate import _engine, create_tenant, migrate_all, migrate_tenant
from storage.tenancy import (
    Tenant,
    TenantDatabase,
    TenantDirectory,
    TenantError,
    create_pool,
    schema_for_slug,
    validate_schema_name,
)


def _tables(url: str, schema: str) -> set[str]:
    with _engine(url).connect() as connection:
        rows = connection.execute(
            text("SELECT table_name FROM information_schema.tables WHERE table_schema = :s"),
            {"s": schema},
        )
        return set(rows.scalars())


class TestSchemaNames:
    def test_slug_becomes_schema(self):
        assert schema_for_slug("acme-corp") == "tenant_acme_corp"

    @pytest.mark.parametrize("name", ["public", 'tenant_a"; DROP', "pg_catalog", "tenant_", ""])
    def test_unsafe_names_are_rejected(self, name):
        with pytest.raises(TenantError):
            validate_schema_name(name)


class TestMigrations:
    def test_every_revision_can_be_rolled_back_and_reapplied(self, postgres_url, make_tenant):
        tenant = make_tenant("roll")
        before = _tables(postgres_url, tenant.schema_name)
        with _engine(postgres_url).begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{tenant.schema_name}" CASCADE'))
        migrate_tenant(postgres_url, tenant.schema_name)
        assert _tables(postgres_url, tenant.schema_name) == before

        migrate_tenant(postgres_url, tenant.schema_name, "0001")
        assert "deals" not in _tables(postgres_url, tenant.schema_name)
        migrate_tenant(postgres_url, tenant.schema_name, "base")
        assert _tables(postgres_url, tenant.schema_name) == {"alembic_version"}
        migrate_tenant(postgres_url, tenant.schema_name)
        assert _tables(postgres_url, tenant.schema_name) == before

    def test_create_tenant_is_idempotent(self, postgres_url):
        first = create_tenant(postgres_url, "same-slug", "One")
        assert create_tenant(postgres_url, "same-slug", "Two")["id"] == first["id"]

    def test_migrate_all_is_repeatable(self, postgres_url, make_tenant):
        make_tenant()
        assert migrate_all(postgres_url) == []


class TestTenantDatabase:
    async def test_tenants_have_separate_rows(self, pg_pool, make_tenant):
        a, b = (TenantDatabase(pg_pool, make_tenant()) for _ in range(2))
        async with a.acquire() as conn:
            await conn.execute("INSERT INTO accounts (domain) VALUES ('acme.com')")
        async with b.acquire() as conn:
            assert await conn.fetchval("SELECT COUNT(*) FROM accounts") == 0

    async def test_naming_another_schema_is_refused(self, pg_pool, make_tenant):
        a, b = make_tenant(), make_tenant()
        async with TenantDatabase(pg_pool, a).acquire() as conn:
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with conn.transaction():
                    await conn.fetch(f"SELECT * FROM {b.schema_name}.accounts")  # noqa: S608
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with conn.transaction():
                    await conn.fetch("SELECT * FROM public.tenants")

    async def test_nested_acquire_shares_the_transaction(self, tenant_db):
        with pytest.raises(ValueError, match="stop"):
            async with tenant_db.transaction():
                async with tenant_db.acquire() as conn:
                    await conn.execute("INSERT INTO accounts (domain) VALUES ('undone.com')")
                raise ValueError("stop")
        async with tenant_db.acquire() as conn:
            assert await conn.fetchval("SELECT COUNT(*) FROM accounts") == 0

    async def test_one_connection_never_mixes_tenants(self, postgres_url, make_tenant):
        # One shared connection is the worst case of PgBouncer transaction pooling.
        pool = await create_pool(postgres_url, min_size=1, max_size=1)
        databases = [TenantDatabase(pool, make_tenant()) for _ in range(3)]

        async def write_and_read(db: TenantDatabase, i: int) -> None:
            async with db.acquire() as conn:
                await conn.execute(
                    "INSERT INTO accounts (domain, name) VALUES ($1, $2)",
                    f"a{i}.com",
                    db.tenant.slug,
                )
                names = {r["name"] for r in await conn.fetch("SELECT name FROM accounts")}
                assert names == {db.tenant.slug}

        await asyncio.gather(*(write_and_read(databases[i % 3], i) for i in range(60)))
        assert await pool.fetchval("SHOW search_path") == '"$user", public'
        assert await pool.fetchval("SELECT current_user") == await pool.fetchval(
            "SELECT session_user"
        )
        await pool.close()


async def test_directory_finds_active_tenants_only(pg_pool, make_tenant):
    tenant: Tenant = make_tenant()
    directory = TenantDirectory(pg_pool)
    assert await directory.by_id(tenant.id) == tenant
    assert await directory.by_slug(tenant.slug) == tenant
    assert await directory.by_id("not-a-uuid") is None
    await pg_pool.execute(
        "UPDATE public.tenants SET is_active = FALSE WHERE id = $1::uuid", tenant.id
    )
    assert await directory.by_id(tenant.id) is None
    assert tenant.id not in {t.id for t in await directory.list_active()}


class TestSecretBox:
    def test_round_trip_and_rotation(self):
        old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
        stored = SecretBox(old).encrypt("token")
        assert "token" not in stored
        assert SecretBox(f"{new},{old}").decrypt(stored) == "token"
        with pytest.raises(EncryptionError):
            SecretBox(new).decrypt(stored)

    @pytest.mark.parametrize("key", ["", "short"])
    def test_bad_key(self, key):
        with pytest.raises(EncryptionError):
            SecretBox(key)
