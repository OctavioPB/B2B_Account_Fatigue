"""Backs up the database, restores it and checks the result.

    python -m storage.backup create /backups          # one backup
    python -m storage.backup schedule /backups        # one per day, keeps the last 14
    python -m storage.backup restore FILE.dump --into postgresql://.../empty_database

A backup is a pg_dump archive and a JSON file with its checksum and the number of
rows in every table. Restore compares both. ENCRYPTION_KEY is not in the backup:
without it, stored tokens and webhook secrets cannot be read. Keep it separately.
The analytics layer is not in it either: dbt rebuilds it from the other tables.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Connection, text

from storage.config import get_storage_settings
from storage.migrate import _engine, migrate_all
from storage.tenancy import validate_schema_name

logger = logging.getLogger(__name__)

_DAY = 86_400
_TENANT_SCHEMA = re.compile(r" SCHEMA - (tenant_\w+) ")


class BackupError(RuntimeError):
    """A backup or restore did not finish or does not match."""


def _run(program: str, *args: str) -> str:
    executable = str(Path(os.getenv("PG_BIN", "")) / program)
    result = subprocess.run(  # noqa: S603 - no shell
        [executable, *args], capture_output=True, text=True, errors="replace", check=False
    )
    if result.returncode != 0:
        # The arguments can contain the password, so they are not in the message
        raise BackupError(f"{program} failed: {result.stderr.strip()[-2000:]}")
    return result.stdout


def _count_rows(connection: Connection) -> dict[str, int]:
    tables = connection.execute(
        text(
            r"""
            SELECT schemaname, tablename FROM pg_tables
            WHERE schemaname = 'public' OR schemaname LIKE 'tenant\_%' ORDER BY 1, 2
            """
        )
    ).all()
    rows = {}
    for schema, table in tables:
        # Rolling back releases the locks, which would otherwise add up over all tenants
        savepoint = connection.begin_nested()
        rows[f"{schema}.{table}"] = connection.execute(
            text(f'SELECT COUNT(*) FROM "{schema}"."{table}"')  # noqa: S608 - from the catalog
        ).scalar_one()
        savepoint.rollback()
    return rows


def _checksum(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def create_backup(dsn: str, directory: Path) -> Path:
    """Write a backup and return the archive's path."""
    directory.mkdir(parents=True, exist_ok=True)
    created_at = datetime.now(UTC)
    path = directory / f"harmoni-{created_at:%Y%m%dT%H%M%S%fZ}.dump"
    unfinished = path.with_suffix(".partial")
    try:
        # The dump and the counts read the same snapshot, so they always agree
        with (
            _engine(dsn)
            .connect()
            .execution_options(isolation_level="REPEATABLE READ") as connection
        ):
            snapshot = connection.execute(text("SELECT pg_export_snapshot()")).scalar_one()
            _run(
                "pg_dump", "--format=custom", "--no-owner", f"--snapshot={snapshot}",
                # Its grants name roles that another server does not have (ADR 0017)
                "--exclude-schema=dbt_*_analytics",
                f"--file={unfinished}", f"--dbname={dsn}",
            )  # fmt: skip
            rows = _count_rows(connection)
        manifest = {
            "created_at": created_at.isoformat(),
            "sha256": _checksum(unfinished),
            "rows": rows,
        }
        path.with_suffix(".json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        unfinished.replace(path)
    finally:
        unfinished.unlink(missing_ok=True)
    logger.info("Backup written: %s (%d tables)", path.name, len(rows))
    return path


def restore_backup(path: Path, dsn: str) -> dict[str, int]:
    """Restore a backup into an empty database and check it.

    Returns:
        Rows per table.

    Raises:
        BackupError: If the file changed, the database is not empty or the rows differ.
    """
    manifest = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    if _checksum(path) != manifest["sha256"]:
        raise BackupError(f"{path.name} does not match its checksum")
    schemas = _TENANT_SCHEMA.findall(_run("pg_restore", "--list", str(path)))
    with _engine(dsn).begin() as connection:
        if _count_rows(connection):
            raise BackupError("The target database is not empty")
        for schema in map(validate_schema_name, schemas):
            # Roles belong to the server, so the archive refers to them but has none
            exists = connection.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": schema}
            ).scalar()
            if not exists:
                connection.execute(text(f'CREATE ROLE "{schema}" NOLOGIN'))
    _run("pg_restore", "--no-owner", "--exit-on-error", f"--dbname={dsn}", str(path))
    with _engine(dsn).connect() as connection:
        rows = _count_rows(connection)
    if rows != manifest["rows"]:
        expected = manifest["rows"]
        differs = sorted(t for t in {*rows, *expected} if rows.get(t) != expected.get(t))
        raise BackupError(f"Row counts differ in {', '.join(differs[:20])}")
    # Renews the grants, and upgrades a backup of an older version
    if failed := migrate_all(dsn):
        raise BackupError(f"Migration failed for {', '.join(failed)}")
    return rows


def remove_old(directory: Path, keep: int) -> None:
    """Delete all but the newest backups."""
    for path in sorted(directory.glob("harmoni-*.dump"))[:-keep]:
        path.unlink()
        path.with_suffix(".json").unlink(missing_ok=True)
        logger.info("Old backup deleted: %s", path.name)


def run_schedule(dsn: str, directory: Path, keep: int) -> None:
    """Back up once per day until stopped."""
    while True:
        started = time.monotonic()
        try:
            create_backup(dsn, directory)
            # Only after a new backup exists
            remove_old(directory, keep)
        except Exception:  # the next day must still run
            logger.exception("Backup failed")
        time.sleep(max(0.0, _DAY - (time.monotonic() - started)))


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create").add_argument("directory", type=Path)
    schedule = commands.add_parser("schedule")
    schedule.add_argument("directory", type=Path)
    schedule.add_argument("--keep", type=int, default=14, choices=range(1, 366), metavar="1-365")
    restore = commands.add_parser("restore")
    restore.add_argument("file", type=Path)
    restore.add_argument("--into", required=True, help="DSN of an empty database")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)

    if args.command == "restore":
        rows = restore_backup(args.file, args.into)
        logger.info("Restored and checked: %d tables, %d rows", len(rows), sum(rows.values()))
        return
    dsn = get_storage_settings().database_url
    if args.command == "create":
        create_backup(dsn, args.directory)
    else:
        run_schedule(dsn, args.directory, args.keep)


if __name__ == "__main__":
    main()
