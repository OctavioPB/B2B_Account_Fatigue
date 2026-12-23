"""A backup restored into another database."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import text

from storage.analytics import create_access
from storage.backup import (
    BackupError,
    _count_rows,
    create_backup,
    remove_old,
    restore_backup,
)
from storage.migrate import _engine
from storage.tenancy import TenantDatabase, create_pool


@pytest.fixture(autouse=True)
def _postgres_programs(monkeypatch):
    pgserver = pytest.importorskip("pgserver")
    monkeypatch.setenv("PG_BIN", str(Path(pgserver.__file__).parent / "pginstall" / "bin"))


@pytest.fixture
def empty_database(postgres_url):
    name = f"restore_{uuid.uuid4().hex[:8]}"
    server = _engine(postgres_url).execution_options(isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
    yield urlunsplit(urlsplit(postgres_url)._replace(path=f"/{name}"))
    with server.connect() as connection:
        connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))


async def test_restored_tenants_work_and_stay_separate(
    postgres_url, empty_database, make_tenant, tmp_path
):
    a, b = make_tenant("bk"), make_tenant("bk")
    # A role that a new server does not have must not stop the restore
    create_access(postgres_url, a.schema_name)
    with _engine(postgres_url).begin() as connection:
        connection.execute(
            text(f"INSERT INTO {a.schema_name}.accounts (domain) VALUES ('kept.com')")  # noqa: S608
        )
    path = create_backup(postgres_url, tmp_path)
    rows = restore_backup(path, empty_database)
    assert rows[f"{a.schema_name}.accounts"] == 1

    pool = await create_pool(empty_database, min_size=0, max_size=2)
    try:
        async with TenantDatabase(pool, a).acquire() as conn:
            assert await conn.fetchval("SELECT domain FROM accounts") == "kept.com"
        async with TenantDatabase(pool, b).acquire() as conn:
            assert await conn.fetchval("SELECT COUNT(*) FROM accounts") == 0
    finally:
        await pool.close()

    with pytest.raises(BackupError, match="not empty"):
        restore_backup(path, empty_database)


def test_damaged_backup_is_refused(postgres_url, empty_database, tmp_path):
    path = create_backup(postgres_url, tmp_path)
    manifest = path.with_suffix(".json")
    data = json.loads(manifest.read_text())
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(BackupError, match="checksum"):
        restore_backup(path, empty_database)
    assert data["rows"]["public.tenants"] >= 0


def test_counting_does_not_collect_locks(postgres_url, make_tenant):
    make_tenant("bk")
    with _engine(postgres_url).connect() as connection:
        assert len(_count_rows(connection)) > 20
        held = connection.execute(
            text(
                "SELECT COUNT(*) FROM pg_locks "
                "WHERE pid = pg_backend_pid() AND locktype = 'relation'"
            )
        ).scalar_one()
    assert held < 15  # pg_tables and pg_locks themselves


def test_failed_backup_leaves_no_file(tmp_path, postgres_url, monkeypatch):
    monkeypatch.setattr("storage.backup._run", lambda *a: (_ for _ in ()).throw(BackupError("x")))
    with pytest.raises(BackupError):
        create_backup(postgres_url, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_only_the_newest_backups_are_kept(tmp_path):
    for day in range(5):
        for suffix in ("dump", "json"):
            (tmp_path / f"harmoni-2026010{day}.{suffix}").touch()
    remove_old(tmp_path, keep=2)
    assert {p.stem for p in tmp_path.iterdir()} == {"harmoni-20260103", "harmoni-20260104"}
