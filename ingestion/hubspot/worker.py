"""Syncs every connected HubSpot account: python -m ingestion.hubspot.worker."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

import httpx

from ingestion.hubspot.client import HubSpotClient, HubSpotOAuth
from ingestion.hubspot.connections import ConnectionStore, ReconnectRequiredError
from ingestion.hubspot.sync import HubSpotSync, KafkaPublisher
from ingestion.kafka.producer import HarmoniProducer
from storage.config import get_storage_settings
from storage.crypto import SecretBox
from storage.tenancy import TenantDirectory, create_pool

logger = logging.getLogger(__name__)

_IDLE_SECONDS = 10.0


async def sync_one(
    store: ConnectionStore,
    directory: TenantDirectory,
    oauth: HubSpotOAuth,
    http: httpx.AsyncClient,
    producer: HarmoniProducer,
) -> bool:
    """Sync one connection that is due. Returns False if there is none."""
    claimed = await store.claim_due()
    if claimed is None:
        return False
    connection_id, tenant_id = claimed["id"], claimed["tenant_id"]
    error: str | None = None
    try:
        tenant = await directory.by_id(tenant_id)
        if tenant is None:
            error = "The workspace is not active"
        else:

            async def token(renew: bool) -> str:
                return await store.access_token(connection_id, oauth, renew)

            counts = await HubSpotSync(
                directory.database(tenant),
                HubSpotClient(http, token),
                KafkaPublisher(producer, tenant_id),
            ).run()
            logger.info("HubSpot sync finished: tenant=%s %s", tenant.slug, counts)
    except ReconnectRequiredError as exc:
        error = str(exc)
    except Exception as exc:  # one connection must not stop the others
        logger.exception("HubSpot sync failed: tenant=%s", tenant_id)
        error = str(exc)[:500]
    await store.finish(connection_id, error)
    return True


async def main() -> None:
    """Sync until the process is stopped."""
    settings = get_storage_settings()
    stop = asyncio.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(name, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(name, lambda *_: stop.set())
    pool = await create_pool(settings.database_url, min_size=0, max_size=4)
    store = ConnectionStore(pool, SecretBox(settings.encryption_key))
    producer = HarmoniProducer.from_env()
    async with httpx.AsyncClient() as http:
        oauth = HubSpotOAuth(
            http,
            settings.hubspot_client_id,
            settings.hubspot_client_secret,
            settings.hubspot_redirect_uri,
        )
        while not stop.is_set():
            busy = False
            try:
                busy = await sync_one(store, TenantDirectory(pool), oauth, http, producer)
            except Exception:  # keep running through a database outage
                logger.exception("Could not look for due connections")
            if not busy:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), _IDLE_SECONDS)
    producer.flush()
    await pool.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
