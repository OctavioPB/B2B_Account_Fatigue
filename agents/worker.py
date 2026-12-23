"""Runs queued agent workflows: python -m agents.worker."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
from datetime import UTC, datetime

from agents.config import AgentSettings
from agents.providers import ModelProvider, create_provider
from agents.runs import (
    MAX_ATTEMPTS,
    RUN_SECONDS,
    LostRunError,
    Run,
    RunError,
    claim,
    remove_old_traces,
)
from agents.workflows import WORKFLOWS, start_automatic
from storage.tenancy import TenantDatabase, TenantDirectory, create_pool

logger = logging.getLogger(__name__)

_INTERVAL = 3.0


async def run_next(
    db: TenantDatabase, provider: ModelProvider, now: datetime | None = None
) -> bool:
    """Do one waiting run of a tenant. Returns False if there was none."""
    row = await claim(db, now or datetime.now(UTC))
    if row is None:
        return False
    run = Run(
        db,
        provider,
        row["id"],
        row["account_id"],
        row["attempts"],
        row["locked_by"],
        json.loads(row["input"]),
    )
    try:
        if run.attempts > MAX_ATTEMPTS:
            raise RunError("INTERNAL", "The run stopped several times")
        async with asyncio.timeout(RUN_SECONDS):
            output = await WORKFLOWS[row["workflow"]].execute(run, db)
        await run.complete(output)
        logger.info("Agent run completed: tenant=%s run=%s", db.tenant.slug, run.id)
    except LostRunError:
        logger.warning("Another worker took the run: tenant=%s run=%s", db.tenant.slug, run.id)
    except RunError as exc:
        await _fail(run, exc)
    except TimeoutError:
        await _fail(run, RunError("LIMIT", f"The run took longer than {RUN_SECONDS} seconds"))
    except Exception as exc:  # noqa: BLE001 - stored, and tried again
        logger.exception("Agent run failed: tenant=%s run=%s", db.tenant.slug, run.id)
        await _fail(run, RunError("INTERNAL", type(exc).__name__, is_temporary=True))
    return True


async def _fail(run: Run, error: RunError) -> None:
    logger.warning("Agent run: run=%s code=%s %s", run.id, error.code, error)
    with contextlib.suppress(LostRunError):
        await run.fail(error)


async def main() -> int:
    """Work until the process is stopped. Returns 1 if the feature is off."""
    settings = AgentSettings()
    if not settings.feature_agent_workflows:
        logger.error("Set FEATURE_AGENT_WORKFLOWS to true to start the worker")
        return 1
    provider = create_provider(settings)
    stop = asyncio.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(name, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(name, lambda *_: stop.set())
    pool = await create_pool(settings.database_url, min_size=0, max_size=4)
    directory = TenantDirectory(pool)
    while not stop.is_set():
        try:
            for tenant in await directory.list_active():
                db = directory.database(tenant)
                # One run per tenant and round, so a busy tenant does not delay the others
                if not await run_next(db, provider):
                    async with db.transaction() as conn:
                        await remove_old_traces(conn, datetime.now(UTC))
                        await start_automatic(conn, datetime.now(UTC))
                if stop.is_set():
                    break
        except Exception:  # keep running through a database outage
            logger.exception("Could not run agents")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), _INTERVAL)
    await pool.close()
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(asyncio.run(main()))
