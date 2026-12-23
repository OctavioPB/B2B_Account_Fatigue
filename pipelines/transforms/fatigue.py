"""Fatigue job: contact history to scores and pauses."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from ingestion.writers import MEANINGFUL_TYPES
from pipelines.transforms.accounts import CoverageError, fetch_active_accounts
from pipelines.transforms.pauses import record_pause, restore_pauses
from pipelines.transforms.recovery import pause_seconds, run_recovery
from scoring.fatigue.cooldown import ActionCooldownEngine
from scoring.fatigue.engine import FatigueScoreEngine
from scoring.models import AccountFatigueScore, OutreachDaySummary
from scoring.playbook import load_playbook
from storage.tenancy import TenantDatabase

logger = logging.getLogger(__name__)

# The decay baseline is up to 30 days before the last send, which can itself be 30 days old.
LOOKBACK = timedelta(days=60)

_OUTREACH_SQL = """
    SELECT
        account_id::text AS account_id,
        COALESCE(member_id::text, 'unknown') AS member_id,
        channel,
        date_trunc('day', occurred_at, 'UTC') AS sent_date,
        COUNT(*) FILTER (WHERE direction = 'OUTBOUND') AS sent,
        COUNT(*) FILTER (WHERE touch_type = 'EMAIL_OPENED' AND NOT is_probable_machine) AS opened,
        COUNT(*) FILTER (WHERE touch_type IN ('EMAIL_CLICKED', 'WEBINAR_REGISTERED',
                                              'WEBINAR_ATTENDED')
                               AND NOT is_probable_machine) AS clicked,
        COUNT(*) FILTER (WHERE touch_type = ANY($3::text[])) AS replied,
        COUNT(*) FILTER (WHERE touch_type = 'BOUNCED') AS bounced,
        COUNT(*) FILTER (WHERE touch_type = 'UNSUBSCRIBED') AS unsubscribed,
        COUNT(*) FILTER (WHERE touch_type = 'SPAM_REPORTED') AS spam_reported
    FROM fct_outreach_touch
    WHERE occurred_at >= $1 AND occurred_at <= $2
    GROUP BY 1, 2, 3, 4
"""


async def fetch_outreach(conn: Any, as_of: datetime) -> dict[str, list[OutreachDaySummary]]:
    """Return the daily contact summary of each account on every channel."""
    rows = await conn.fetch(_OUTREACH_SQL, as_of - LOOKBACK, as_of, list(MEANINGFUL_TYPES))
    by_account: dict[str, list[OutreachDaySummary]] = {}
    for r in rows:
        by_account.setdefault(r["account_id"], []).append(
            OutreachDaySummary(
                sent_date=r["sent_date"],
                member_id=r["member_id"],
                channel=r["channel"],
                sent_count=r["sent"],
                opened_count=r["opened"],
                clicked_count=r["clicked"],
                replied_count=r["replied"],
                meaningful_reply_count=r["replied"],
                bounced_count=r["bounced"],
                unsubscribed_count=r["unsubscribed"],
                spam_reported_count=r["spam_reported"],
            )
        )
    return by_account


async def run_fatigue(
    db: TenantDatabase,
    redis_client: Any,
    as_of: datetime | None = None,
    with_recovery: bool = False,
) -> dict[str, int]:
    """Score every active account and start the pauses that the scores require.

    Args:
        db: The tenant's database.
        redis_client: Synchronous Redis client for the pause locks.
        as_of: Time of the run. Repeating a run with the same time adds nothing.
        with_recovery: Also compute the contact load (FEATURE_RECOVERY_MODEL). It changes
            the length of pauses only if a tenant has an active, accepted model.

    Returns:
        Number of accounts scored and pauses started.
    """
    as_of = as_of or datetime.now(UTC)
    async with db.transaction() as conn:
        current = await load_playbook(conn)
        engine = FatigueScoreEngine(playbook=current.playbook)
        cooldowns = ActionCooldownEngine(
            redis_client, db.tenant.schema_name, current.playbook.pause_seconds
        )
        accounts = await fetch_active_accounts(conn)
        await restore_pauses(conn, cooldowns, as_of)
        outreach = await fetch_outreach(conn, as_of)
        scores = [
            engine.compute(
                account_id=a.account_id,
                account_domain=a.domain,
                outreach_rows=outreach.get(a.account_id, []),
                account_segment=a.segment,
                as_of=as_of,
                committee_size=a.committee_size,
            )
            for a in accounts
        ]
        await _persist(conn, scores, outreach, as_of, current.version)
        stored = await conn.fetchval(
            "SELECT COUNT(*) FROM account_fatigue_scores WHERE computed_at = $1", as_of
        )
        if stored < len(accounts):
            raise CoverageError(f"{len(accounts) - stored} active accounts have no fatigue score")
        forecasts = (
            await run_recovery(conn, accounts, current.playbook, as_of) if with_recovery else {}
        )

    started = 0
    async with db.transaction() as conn:
        for score in scores:
            ttl = None
            if score.is_over_threshold and (forecast := forecasts.get(score.account_id)):
                ttl = pause_seconds(forecast, score.severity, as_of)
            result = cooldowns.apply_fatigue_score(score.account_id, score, ttl)
            started += result["action"] == "set"
            if result["severity"] is not None:
                # Also for a lock that already existed, in case an earlier run stopped here
                await record_pause(conn, score, result["severity"], result["ttl"], as_of)
    logger.info(
        "tenant=%s fatigue: %d scored, %d pauses started", db.tenant.slug, len(scores), started
    )
    return {"scored": len(scores), "pauses_started": started}


async def _persist(
    conn: Any,
    scores: list[AccountFatigueScore],
    outreach: dict[str, list[OutreachDaySummary]],
    as_of: datetime,
    playbook_version: int,
) -> None:
    def _count(account_id: str, days: int, *fields: str) -> int:
        since = as_of - timedelta(days=days)
        return sum(
            getattr(row, field)
            for row in outreach.get(account_id, [])
            if row.sent_date >= since
            for field in fields
        )

    rows = []
    for s in scores:
        recency = s.component_by_name("recency")
        since_reply = recency.breakdown.get("days_since_meaningful_reply") if recency else None
        negatives = ("unsubscribed_count", "spam_reported_count", "bounced_count")
        rows.append(
            (
                s.account_id,
                s.account_domain,
                s.score,
                s.severity.value,
                s.account_segment,
                json.dumps(s.to_dict()["components"]),
                _count(s.account_id, 7, "sent_count"),
                _count(s.account_id, 30, "sent_count"),
                _count(s.account_id, 30, *negatives),
                since_reply,
                as_of,
                playbook_version,
            )
        )
    await conn.executemany(
        """
        INSERT INTO account_fatigue_scores (
            account_id, account_domain, score, severity, account_segment, components,
            outreach_7d, outreach_30d, negative_signals_30d, days_since_meaningful_reply,
            computed_at, playbook_version
        ) VALUES ($1::uuid, $2, $3::float8::numeric, $4::fatigue_severity, $5, $6::jsonb,
                  $7, $8, $9, $10::float8::numeric, $11, $12)
        ON CONFLICT (account_id, computed_at) DO NOTHING
        """,
        rows,
    )
