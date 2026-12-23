"""Runs another playbook on past decisions and compares the results.

    python -m pipelines.replay --tenant acme --playbook 3
    python -m pipelines.replay --tenant acme --file proposed.json --days 180

It shows which decisions would differ. It cannot show what would have happened
after a different decision (ADR 0012).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from orchestrator.rules.engine import NBAOrchestrator
from scoring.models import (
    AccountFatigueScore,
    ChurnPrediction,
    CooldownEntry,
    FatigueSeverity,
    IntentScore,
)
from scoring.playbook import Playbook, PlaybookVersion, playbook_history
from storage.config import get_storage_settings
from storage.tenancy import TenantDatabase, TenantDirectory, create_pool


def replay_decision(
    row: dict[str, Any], version: PlaybookVersion, rules: NBAOrchestrator | None = None
) -> str:
    """Return the action that a playbook gives for the inputs of a past decision."""
    inputs, playbook = row["inputs"], version.playbook
    domain, account = row["account_domain"], str(row["account_id"])
    fatigue = intent = churn = pause = None
    if f := inputs["fatigue"]:
        weights = playbook.weights_for(f.get("segment") or "DEFAULT")
        parts = f.get("components") or {}
        # Without components, the weights cannot be applied again
        score = (
            sum(parts[name] * weight for name, weight in weights.items())
            if set(parts) == set(weights)
            else f["score"]
        )
        score = round(max(0.0, min(100.0, score)), 2)
        fatigue = AccountFatigueScore(account, domain, score, playbook.severity(score))
    if i := inputs["intent"]:
        intent = IntentScore(account, domain, i["score"], i["confidence"])
    if c := inputs["churn"]:
        level = playbook.churn_risk(c["probability"])
        churn = ChurnPrediction(account, domain, c["probability"], level)
    # A pause that came from this very score depends on the playbook, so it is not repeated
    if (p := inputs["pause"]) and row["rule_id"] != "fatigue_limit":
        pause = CooldownEntry("account", account, FatigueSeverity(p["severity"]), p["seconds_left"])
    decided = (rules or NBAOrchestrator(version)).decide(
        account, domain, fatigue, intent, churn, as_of=row["decided_at"], cooldown=pause
    )
    return decided.action_type.value


async def replay(db: TenantDatabase, version: PlaybookVersion, since: datetime) -> dict[str, Any]:
    """Compare past decisions with those of a playbook.

    Returns:
        Number of ``decisions``, how many ``changed``, the ``changes`` as
        "from → to" counts, and 30-day ``outcomes`` of the changed and unchanged ones.
    """
    async with db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT d.account_id, d.account_domain, d.decided_at,
                   d.eligible_actions[1] AS rule_choice,
                   d.rule_id, d.inputs::text AS inputs,
                   o.replied OR o.met AS responded, o.opted_out, o.lost
            FROM nba_decisions d
            LEFT JOIN account_outcomes o ON o.action_id = d.action_id AND o.horizon_days = 30
            WHERE d.decided_at >= $1 ORDER BY d.decided_at
            """,
            since,
        )
    rules = NBAOrchestrator(version)
    changes: Counter[str] = Counter()
    groups: dict[str, Counter[str]] = {"changed": Counter(), "unchanged": Counter()}
    for row in rows:
        data = {**dict(row), "inputs": json.loads(row["inputs"])}
        action = replay_decision(data, version, rules)
        is_changed = action != row["rule_choice"]
        if is_changed:
            changes[f"{row['rule_choice']} → {action}"] += 1
        if row["responded"] is not None:
            group = groups["changed" if is_changed else "unchanged"]
            group["with_outcome"] += 1
            for name in ("responded", "opted_out", "lost"):
                group[name] += bool(row[name])
    return {
        "decisions": len(rows),
        "changed": sum(changes.values()),
        "changes": dict(changes.most_common()),
        "outcomes": {name: dict(counts) for name, counts in groups.items()},
    }


async def _main(args: argparse.Namespace) -> dict[str, Any]:
    pool = await create_pool(get_storage_settings().database_url, min_size=0, max_size=1)
    try:
        directory = TenantDirectory(pool)
        tenant = await directory.by_slug(args.tenant)
        if tenant is None:
            raise SystemExit(f"Unknown or inactive tenant: {args.tenant}")
        db = directory.database(tenant)
        if args.file:
            settings = Playbook.model_validate_json(args.file.read_text(encoding="utf-8"))
            version = PlaybookVersion(0, settings)
        else:
            async with db.acquire() as conn:
                versions = {v.version: v for v in await playbook_history(conn, 1000)}
            if args.playbook not in versions:
                raise SystemExit(f"Unknown playbook version: {args.playbook}")
            version = versions[args.playbook]
        return await replay(db, version, datetime.now(UTC) - timedelta(days=args.days))
    finally:
        await pool.close()


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--playbook", type=int, help="Stored version. 0 is the built-in default")
    source.add_argument("--file", type=Path, help="Playbook settings as JSON")
    parser.add_argument("--days", type=int, default=90)
    print(json.dumps(asyncio.run(_main(parser.parse_args())), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
