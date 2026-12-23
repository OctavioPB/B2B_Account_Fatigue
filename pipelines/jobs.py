"""Runs one job for one tenant. Airflow and the command line both use it.

python -m pipelines.jobs fatigue                 # every tenant
python -m pipelines.jobs nba --tenant acme-corp  # one tenant
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import redis

from governor.experiment import assign_new_accounts
from governor.reconcile import match_contacts
from orchestrator.decision_log import record_outcomes
from orchestrator.experiments.trial import stop_if_harmful
from pipelines.transforms.analyst import run_analyst
from pipelines.transforms.effects import run_effects
from pipelines.transforms.fatigue import run_fatigue
from pipelines.transforms.intent import run_intent
from pipelines.transforms.learning import run_learning
from pipelines.transforms.nba import run_nba
from storage.config import get_storage_settings
from storage.tenancy import Tenant, TenantDatabase, TenantDirectory, TenantError, create_pool

logger = logging.getLogger(__name__)

_DBT_PROJECT = Path(__file__).resolve().parent / "dbt"


class DbtError(RuntimeError):
    """A dbt command failed."""


async def _with_tenants(action: Callable[[TenantDirectory], Awaitable[Any]]) -> Any:
    settings = get_storage_settings()
    pool = await create_pool(settings.database_url, min_size=0, max_size=4)
    try:
        return await action(TenantDirectory(pool))
    finally:
        await pool.close()


def list_tenants() -> list[str]:
    """Return the slugs of the active tenants."""

    async def _list(directory: TenantDirectory) -> list[str]:
        return [tenant.slug for tenant in await directory.list_active()]

    return list(asyncio.run(_with_tenants(_list)))


async def _tenant(directory: TenantDirectory, slug: str) -> Tenant:
    tenant = await directory.by_slug(slug)
    if tenant is None:
        raise TenantError(f"Unknown or inactive tenant: {slug!r}")
    return tenant


def run_dbt(tenant: Tenant, *args: str) -> None:
    """Run a dbt command on one tenant's schemas.

    Raises:
        DbtError: If dbt reports a failure.
    """
    url = urlsplit(get_storage_settings().database_url)
    # A local socket is written as ...?host=/directory
    socket_directory = parse_qs(url.query).get("host", [""])[0]
    # Tenants can run at the same time, so each needs its own output directory
    output = Path(tempfile.gettempdir()) / "harmoni-dbt" / tenant.schema_name
    command = [
        os.getenv("DBT_EXECUTABLE", "dbt"),
        *args,
        "--project-dir",
        str(_DBT_PROJECT),
        "--profiles-dir",
        os.getenv("DBT_PROFILES_DIR", str(_DBT_PROJECT)),
        "--target",
        os.getenv("DBT_TARGET", "dev"),
        "--target-path",
        str(output / "target"),
        "--log-path",
        str(output / "logs"),
        "--no-use-colors",
        "--vars",
        json.dumps({"tenant_schema": tenant.schema_name}),
    ]
    result = subprocess.run(  # noqa: S603 - no shell, and the schema name is validated
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={
            **os.environ,
            "DBT_PG_HOST": url.hostname or socket_directory or "localhost",
            "DBT_PG_PORT": str(url.port or 5432),
            "DBT_PG_USER": unquote(url.username or ""),
            "DBT_PG_PASSWORD": unquote(url.password or ""),
            "DBT_PG_DBNAME": url.path.lstrip("/"),
        },
        check=False,
    )
    logger.info("dbt output: %s", result.stdout[-4000:])
    if result.returncode != 0:
        raise DbtError(f"dbt {args[0]} failed for {tenant.slug}: {result.stdout[-3000:]}")


async def _fatigue(db: TenantDatabase, cache: Any, as_of: datetime) -> dict[str, int]:
    is_enabled = get_storage_settings().feature_recovery_model
    return await run_fatigue(db, cache, as_of, with_recovery=is_enabled)


async def _scores(db: TenantDatabase, cache: Any, as_of: datetime) -> dict[str, int]:
    return await run_intent(db, as_of)


async def _nba(db: TenantDatabase, cache: Any, as_of: datetime) -> dict[str, int]:
    is_enabled = get_storage_settings().feature_exploration
    decided = len(await run_nba(db, cache, as_of, with_variation=is_enabled))
    async with db.transaction() as conn:
        return {
            "decided": decided,
            "outcomes": await record_outcomes(conn, as_of),
            "tests_stopped": int(await stop_if_harmful(conn, as_of)),
            "reservations_matched": await match_contacts(conn, as_of),
            "accounts_assigned": await assign_new_accounts(conn),
        }


async def _learn(db: TenantDatabase, cache: Any, as_of: datetime) -> dict[str, int]:
    return {**await run_learning(db, as_of), "effects": await run_effects(db, as_of)}


async def _analyze(db: TenantDatabase, cache: Any, as_of: datetime) -> dict[str, int]:
    return await run_analyst(db, as_of)


async def _dbt(db: TenantDatabase, cache: Any, as_of: datetime) -> dict[str, int]:
    await asyncio.to_thread(run_dbt, db.tenant, "build")
    return {"built": 1}


# In dependency order, which is the order of "all"
JOBS: dict[str, Callable[[TenantDatabase, Any, datetime], Awaitable[dict[str, int]]]] = {
    "fatigue": _fatigue,
    "intent": _scores,
    "nba": _nba,
    "dbt": _dbt,
    "learn": _learn,
    "analyze": _analyze,
}


#: Not part of "all"
_SEPARATE = ("dbt", "learn", "analyze")


def run_job(name: str, tenant_slug: str, as_of: datetime | None = None) -> dict[str, int]:
    """Run a job for one tenant and return its counts.

    Args:
        name: A key of ``JOBS``.
        tenant_slug: The tenant.
        as_of: The time the results are for. The same time gives the same rows,
            so a retry does not add duplicates.
    """
    when = as_of or datetime.now(UTC)
    cache = redis.Redis.from_url(get_storage_settings().redis_url, decode_responses=True)

    async def _run(directory: TenantDirectory) -> dict[str, int]:
        tenant = await _tenant(directory, tenant_slug)
        return await JOBS[name](directory.database(tenant), cache, when)

    try:
        counts: dict[str, int] = asyncio.run(_with_tenants(_run))
    finally:
        cache.close()
    logger.info("Job finished: job=%s tenant=%s %s", name, tenant_slug, counts)
    return counts


def main() -> int:
    """Command-line entry point. Returns 1 if any tenant failed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=[*JOBS, "all"])
    parser.add_argument("--tenant", help="Tenant slug. Default: every active tenant")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)

    failed = False
    as_of = datetime.now(UTC)
    # dbt needs its own installation, and the last two are weekly and monthly
    names = [n for n in JOBS if n not in _SEPARATE] if args.job == "all" else [args.job]
    for tenant in [args.tenant] if args.tenant else list_tenants():
        try:
            for name in names:
                run_job(name, tenant, as_of)
        except Exception:  # one tenant must not stop the others
            logger.exception("Job failed: job=%s tenant=%s", args.job, tenant)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
