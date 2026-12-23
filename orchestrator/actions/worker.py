"""Sends messages to Slack, HubSpot and email: python -m orchestrator.actions.worker."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from datetime import UTC, datetime
from functools import partial
from typing import Any

import httpx

from agents.records import load_settings as load_agent_settings
from ingestion.hubspot.client import HubSpotClient, HubSpotError, HubSpotOAuth
from ingestion.hubspot.connections import ConnectionStore, ReconnectRequiredError
from orchestrator import approvals
from orchestrator.actions import deliveries
from orchestrator.actions.hubspot import create_agent_task, create_task, protected, publish_states
from orchestrator.actions.settings import IntegrationSettings, load_settings
from orchestrator.actions.slack import SlackClient, SlackConnections, SlackError, alert, escape
from pipelines.reports.summary import as_text, send_email, weekly_summary
from storage.config import StorageSettings, get_storage_settings
from storage.crypto import SecretBox
from storage.tenancy import Tenant, TenantDatabase, TenantDirectory, create_pool

logger = logging.getLogger(__name__)

_INTERVAL = 30.0


class _NotPossibleError(RuntimeError):
    """The message cannot be sent, and trying again will not help."""


class Sender:
    """Sends one tenant's messages."""

    def __init__(self, pool: Any, http: httpx.AsyncClient, settings: StorageSettings) -> None:
        secrets = SecretBox(settings.encryption_key)
        self._pool = pool
        self._http = http
        self._settings = settings
        self._slack = SlackConnections(pool, secrets)
        self._hubspot = ConnectionStore(pool, secrets)
        self._oauth = HubSpotOAuth(
            http,
            settings.hubspot_client_id,
            settings.hubspot_client_secret,
            settings.hubspot_redirect_uri,
        )

    async def run(self, db: TenantDatabase, now: datetime | None = None) -> None:
        """Queue what is new, send what is due and update HubSpot company status."""
        now = now or datetime.now(UTC)
        async with db.transaction() as conn:
            choices = await load_settings(conn)
            await approvals.approve_automatic(conn, (await load_agent_settings(conn))["levels"])
            await deliveries.enqueue(conn, choices, now)
            due = await deliveries.claim(conn, now)
        for delivery in due:
            external_id, error, is_final = None, None, False
            try:
                external_id = await self._send(db, choices, delivery)
            except (_NotPossibleError, approvals.ApprovalError) as exc:
                error, is_final = str(exc), True
            except HubSpotError as exc:
                # 404: there is no such company. It may be created later, so try again
                error, is_final = str(exc), exc.status in (400, 403)
            except Exception as exc:  # noqa: BLE001 - stored, and tried again
                error = str(exc) or type(exc).__name__
                logger.warning("Delivery failed: %s %s", delivery["destination"], error)
            async with db.transaction() as conn:
                state = await deliveries.finish(conn, delivery, now, external_id, error, is_final)
                if delivery["destination"] == "HUBSPOT_AGENT_TASK" and state != "PENDING":
                    await approvals.finish_task(conn, delivery["key"], external_id, error)
        await self._publish(db, choices)

    async def _publish(self, db: TenantDatabase, choices: IntegrationSettings) -> None:
        is_on = choices.hubspot_state_since is not None
        if not is_on:
            async with db.acquire() as conn:
                if not await conn.fetchval("SELECT EXISTS (SELECT 1 FROM hubspot_company_state)"):
                    return
        client = await self._hubspot_client(db.tenant)
        if client is None:
            return
        try:
            count = await protected(lambda: publish_states(db, client, is_on))
        except (HubSpotError, ReconnectRequiredError) as exc:
            logger.warning("HubSpot status not updated: tenant=%s %s", db.tenant.slug, exc)
            return
        if count:
            logger.info("HubSpot status updated: tenant=%s companies=%d", db.tenant.slug, count)

    async def _hubspot_client(self, tenant: Tenant) -> HubSpotClient | None:
        connection = await self._hubspot.active(tenant.id)
        if connection is None:
            return None

        async def token(renew: bool) -> str:
            return await self._hubspot.access_token(connection["id"], self._oauth, renew)

        return HubSpotClient(self._http, token)

    async def _slack_client(self, tenant: Tenant, choices: IntegrationSettings) -> SlackClient:
        client = await self._slack.client(self._http, tenant.id)
        if client is None or not choices.slack_channel:
            raise _NotPossibleError("Slack is not connected")
        return client

    async def _send(
        self, db: TenantDatabase, choices: IntegrationSettings, delivery: dict[str, Any]
    ) -> str | None:
        kind, key = delivery["destination"], delivery["key"]
        if kind in ("HUBSPOT_TASK", "HUBSPOT_AGENT_TASK"):
            hubspot = await self._hubspot_client(db.tenant)
            if hubspot is None:
                raise _NotPossibleError("HubSpot is not connected")
            is_retry = delivery["attempts"] > 1
            url = self._settings.dashboard_url
            if kind == "HUBSPOT_AGENT_TASK":
                async with db.transaction() as conn:
                    proposal = await approvals.approved_task(conn, key)
                call = partial(create_agent_task, db, hubspot, proposal, is_retry, url)
            else:
                call = partial(create_task, db, hubspot, key, is_retry, url)
            task: str = await protected(call)
            return task
        if kind == "EMAIL_SUMMARY":
            await self._email(db, *key.split(":"))
            return None

        slack = await self._slack_client(db.tenant, choices)
        if kind == "SLACK_ALERT":
            async with db.acquire() as conn:
                action = await conn.fetchrow(
                    """
                    SELECT id, account_domain, action_type::text AS action_type, rationale
                    FROM next_best_actions
                    WHERE id = $1::uuid AND is_active AND expires_at > NOW()
                    """,
                    key,
                )
            if action is None:
                raise _NotPossibleError("The action is no longer current")
            text, blocks = alert(action, self._settings.dashboard_url)
        else:
            text = escape(await self._summary(db, key))
            blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
        try:
            return await slack.post(str(choices.slack_channel), text, blocks)
        except SlackError as exc:
            if exc.needs_reconnect:
                await self._slack.set_status(db.tenant.id, "NEEDS_RECONNECT")
            raise

    async def _summary(self, db: TenantDatabase, week: str) -> str:
        start = datetime.fromisoformat(week).replace(tzinfo=UTC)
        return as_text(await weekly_summary(db, start), self._settings.dashboard_url)

    async def _email(self, db: TenantDatabase, week: str, user_id: str) -> None:
        if not self._settings.smtp_host:
            raise _NotPossibleError("Email is not configured")
        address = await self._pool.fetchval(
            "SELECT email FROM public.users WHERE id = $1::uuid AND tenant_id = $2::uuid "
            "AND is_active",
            user_id,
            db.tenant.id,
        )
        if address is None:
            raise _NotPossibleError("The person no longer has access")
        await send_email(
            self._settings, address, "harmoni weekly summary", await self._summary(db, week)
        )


async def main() -> None:
    """Send until the process is stopped."""
    settings = get_storage_settings()
    stop = asyncio.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(name, stop.set)
        except NotImplementedError:  # Windows
            signal.signal(name, lambda *_: stop.set())
    pool = await create_pool(settings.database_url, min_size=0, max_size=4)
    directory = TenantDirectory(pool)
    async with httpx.AsyncClient() as http:
        sender = Sender(pool, http, settings)
        while not stop.is_set():
            try:
                for tenant in await directory.list_active():
                    try:
                        await sender.run(directory.database(tenant))
                    except Exception:  # one tenant must not stop the others
                        logger.exception("Could not send messages: tenant=%s", tenant.slug)
            except Exception:  # keep running through a database outage
                logger.exception("Could not read the tenants")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), _INTERVAL)
    await pool.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
