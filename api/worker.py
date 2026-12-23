"""Webhook worker: python -m api.worker."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

import httpx

from api.config import get_settings
from api.webhooks.outbox import deliver_due, enqueue_events
from storage.crypto import SecretBox
from storage.tenancy import TenantDirectory, create_pool

logger = logging.getLogger(__name__)

_ENQUEUE_SECONDS = 30.0
_IDLE_SECONDS = 2.0


async def run(stop: asyncio.Event) -> None:
    """Queue and deliver webhook events until asked to stop."""
    settings = get_settings()
    secrets = SecretBox(settings.encryption_key)
    pool = await create_pool(settings.database_url, min_size=0, max_size=settings.database_pool_max)
    directory = TenantDirectory(pool)
    next_enqueue = 0.0
    loop = asyncio.get_running_loop()
    # Redirects are not followed: the new address would skip the address check
    async with httpx.AsyncClient(follow_redirects=False) as client:
        while not stop.is_set():
            busy = False
            try:
                if loop.time() >= next_enqueue:
                    next_enqueue = loop.time() + _ENQUEUE_SECONDS
                    for tenant in await directory.list_active():
                        try:
                            await enqueue_events(pool, directory.database(tenant))
                        except Exception:  # one tenant must not stop the others
                            logger.exception("Could not queue events: tenant=%s", tenant.slug)
                busy = sum((await deliver_due(pool, secrets, client)).values()) > 0
            except Exception:  # keep running through a database outage
                logger.exception("Webhook run failed")
            if not busy:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), _IDLE_SECONDS)
    await pool.close()


async def _main() -> None:
    stop = asyncio.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(name, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(name, lambda *_: stop.set())
    await run(stop)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_main())
