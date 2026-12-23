"""Shows what a playbook change would do before it is saved."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from orchestrator.rules.engine import NBAOrchestrator
from pipelines.transforms.accounts import fetch_active_accounts
from pipelines.transforms.fatigue import fetch_outreach
from pipelines.transforms.nba import latest_scores
from scoring.fatigue.engine import FatigueScoreEngine
from scoring.models import ChurnPrediction, CooldownEntry, FatigueSeverity
from scoring.playbook import Playbook, PlaybookVersion
from storage.tenancy import TenantDatabase

_MAX_EXAMPLES = 50


@dataclass(frozen=True)
class Outcome:
    """What a playbook gives for one account."""

    fatigue_score: float
    fatigue_severity: str
    churn_risk_level: str | None
    action_type: str


async def preview_playbook(
    db: TenantDatabase, current: PlaybookVersion, proposed: Playbook, as_of: datetime | None = None
) -> dict[str, Any]:
    """Compare the current and the proposed settings on today's data. Stores nothing.

    Fatigue, risk levels and actions are computed again with both. Intent and churn
    model scores are the stored ones, so the effect of role weights is not included.

    Returns:
        ``accounts`` compared, number ``affected``, the most relevant ``examples``
        and whether ``role_weights_changed``.
    """
    as_of = as_of or datetime.now(UTC)
    async with db.transaction() as conn:
        accounts = await fetch_active_accounts(conn)
        outreach = await fetch_outreach(conn, as_of)
        _, intent, churn = await latest_scores(conn, accounts, as_of)
        pauses = {
            r["account_id"]: CooldownEntry(
                "account",
                r["account_id"],
                FatigueSeverity(r["severity"]),
                int((r["expires_at"] - as_of).total_seconds()),
            )
            for r in await conn.fetch(
                """
                SELECT DISTINCT ON (entity_id) entity_id::text AS account_id,
                       severity::text AS severity, expires_at
                FROM account_cooldowns
                WHERE entity_type = 'account' AND cleared_at IS NULL AND expires_at > $1
                ORDER BY entity_id, expires_at DESC
                """,
                as_of,
            )
        }

    def _outcomes(version: PlaybookVersion) -> dict[str, Outcome]:
        playbook = version.playbook
        engine, rules = FatigueScoreEngine(playbook=playbook), NBAOrchestrator(version)
        results = {}
        for a in accounts:
            fatigue = engine.compute(
                a.account_id,
                a.domain,
                outreach.get(a.account_id, []),
                account_segment=a.segment,
                as_of=as_of,
                committee_size=a.committee_size,
            )
            risk = churn.get(a.account_id)
            if risk is not None:
                risk = ChurnPrediction(
                    a.account_id,
                    a.domain,
                    risk.churn_probability,
                    playbook.churn_risk(risk.churn_probability),
                )
            action = rules.decide(
                a.account_id,
                a.domain,
                fatigue,
                intent.get(a.account_id),
                risk,
                as_of=as_of,
                cooldown=pauses.get(a.account_id),
            )
            results[a.domain] = Outcome(
                fatigue.score,
                fatigue.severity.value,
                risk.risk_level.value if risk else None,
                action.action_type.value,
            )
        return results

    def _compare() -> dict[str, Any]:
        before = _outcomes(current)
        after = _outcomes(PlaybookVersion(current.version + 1, proposed))
        changed = [
            domain
            for domain, old in before.items()
            if (old.fatigue_severity, old.churn_risk_level, old.action_type)
            != (
                after[domain].fatigue_severity,
                after[domain].churn_risk_level,
                after[domain].action_type,
            )
        ]
        # A different action matters more than a different label
        changed.sort(key=lambda d: before[d].action_type == after[d].action_type)
        return {
            "accounts": len(accounts),
            "affected": len(changed),
            "role_weights_changed": proposed.role_weights != current.playbook.role_weights,
            "examples": [
                {"domain": d, "before": asdict(before[d]), "after": asdict(after[d])}
                for d in changed[:_MAX_EXAMPLES]
            ],
        }

    # Pure computation, so it must not hold up other requests
    return await asyncio.to_thread(_compare)
