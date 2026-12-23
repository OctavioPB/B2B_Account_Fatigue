"""Keeps the pause locks in Redis and their record in PostgreSQL consistent.

PostgreSQL is the record. Redis holds the fast lock and can be rebuilt from it.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from scoring.fatigue.cooldown import ActionCooldownEngine
from scoring.models import AccountFatigueScore, FatigueSeverity

logger = logging.getLogger(__name__)


async def restore_pauses(conn: Any, cooldowns: ActionCooldownEngine, as_of: datetime) -> int:
    """Set the locks that Redis lost. Returns how many were restored."""
    rows = await conn.fetch(
        """
        SELECT DISTINCT ON (entity_id) entity_id::text AS account_id, severity::text AS severity,
               expires_at
        FROM account_cooldowns
        WHERE entity_type = 'account' AND cleared_at IS NULL
          AND created_at <= $1 AND expires_at > $1
        ORDER BY entity_id, expires_at DESC
        """,
        as_of,
    )
    restored = 0
    for r in rows:
        if cooldowns.read_account_cooldown(r["account_id"]) is None:
            seconds = max(1, int((r["expires_at"] - as_of).total_seconds()))
            cooldowns.set_account_cooldown(
                r["account_id"], FatigueSeverity(r["severity"]), ttl_seconds=seconds
            )
            restored += 1
    if restored:
        logger.warning("Restored %d pauses that were missing in Redis", restored)
    return restored


async def record_pause(
    conn: Any, score: AccountFatigueScore, severity: str, ttl: int, as_of: datetime
) -> None:
    """Record an active lock if it is not recorded yet, and close the weaker one it replaced."""
    await conn.execute(
        """
        UPDATE account_cooldowns SET cleared_at = $2
        WHERE entity_type = 'account' AND entity_id = $1::uuid
          AND cleared_at IS NULL AND expires_at > $2 AND severity <> $3::fatigue_severity
        """,
        score.account_id,
        as_of,
        severity,
    )
    await conn.execute(
        """
        INSERT INTO account_cooldowns (
            entity_type, entity_id, account_domain, severity, trigger_score, expires_at, created_at
        )
        SELECT 'account', $1::uuid, $2, $3::fatigue_severity, $4::float8::numeric, $5, $6
        WHERE NOT EXISTS (
            SELECT 1 FROM account_cooldowns
            WHERE entity_type = 'account' AND entity_id = $1::uuid
              AND cleared_at IS NULL AND expires_at > $6
        )
        """,
        score.account_id,
        score.account_domain,
        severity,
        score.score,
        as_of + timedelta(seconds=ttl),
        as_of,
    )
