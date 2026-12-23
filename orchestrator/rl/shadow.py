"""Runs the bandit beside the rules. Nobody sees or follows what it chooses.

    FEATURE_RL_ORCHESTRATOR=true python -m orchestrator.rl.shadow run --tenant acme
    FEATURE_RL_ORCHESTRATOR=true python -m orchestrator.rl.shadow report --tenant acme

A separate process, because the decision job refuses to start with this flag. The report
checks the criteria of ADR 0004. It never promotes a policy.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from orchestrator.experiments.evaluation import compare_with_rules
from orchestrator.experiments.log import Logged, fetch_decisions
from orchestrator.rl.bandit import VERSION, Bandit, reward
from storage.config import get_storage_settings
from storage.tenancy import TenantDatabase, TenantDirectory, create_pool

_HISTORY = timedelta(days=730)
MIN_COVERAGE = 0.9


def _week(at: datetime) -> datetime:
    start = at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return start - timedelta(days=start.weekday())


def choose(
    decisions: list[Logged], done: set[str]
) -> list[tuple[Logged, dict[str, float], datetime]]:
    """Return what the bandit would have chosen, week by week.

    For each week it learns only from outcomes that were known when the week began.
    """
    result = []
    open_ones = [d for d in decisions if len(d.eligible) > 1 and d.action_id not in done]
    for week in sorted({_week(d.decided_at) for d in open_ones}):
        past = [d for d in decisions if d.known_at is not None and d.known_at <= week]
        try:
            bandit = Bandit(past)
        except ValueError:  # too little history. The coverage shows it
            continue
        result += [
            (d, bandit.probabilities(d), week) for d in open_ones if _week(d.decided_at) == week
        ]
    return result


async def run(db: TenantDatabase, now: datetime) -> dict[str, int]:
    """Store the bandit's choices for new decisions."""
    async with db.transaction() as conn:
        decisions = await fetch_decisions(conn, now - _HISTORY, now)
        done = {
            r["id"]
            for r in await conn.fetch(
                "SELECT action_id::text AS id FROM policy_shadow WHERE policy = $1", VERSION
            )
        }
        chosen = choose(decisions, done)
        await conn.executemany(
            "INSERT INTO policy_shadow (action_id, policy, probabilities, learned_until) "
            "VALUES ($1::uuid, $2, $3::jsonb, $4) ON CONFLICT DO NOTHING",
            [(d.action_id, VERSION, json.dumps(p), until) for d, p, until in chosen],
        )
    return {"decisions": len(decisions), "chosen": len(chosen)}


async def report(db: TenantDatabase, now: datetime) -> dict[str, Any]:
    """Compare the bandit with the rules and check the promotion criteria."""
    async with db.transaction() as conn:
        rows = await conn.fetch(
            "SELECT action_id::text AS id, probabilities::text AS p, learned_until "
            "FROM policy_shadow WHERE policy = $1",
            VERSION,
        )
        decisions = await fetch_decisions(conn, now - _HISTORY, now)
    policy = {r["id"]: json.loads(r["p"]) for r in rows}
    # The period starts with the first week in which there was enough to learn from
    start = min((r["learned_until"] for r in rows), default=now)
    decisions = [d for d in decisions if d.decided_at >= start]
    found = compare_with_rules(decisions, policy, reward)
    violations = sum(
        d.is_limited and any(p > 0 and a != "COOLDOWN" for a, p in policy[d.action_id].items())
        for d in decisions
        if d.action_id in policy
    )
    low = found.difference.low
    criteria = {
        "no_worse_than_rules": low is not None and low >= 0,
        "covers_90_percent": found.coverage >= MIN_COVERAGE,
        "no_fatigue_violation": violations == 0,
    }
    return {
        "policy": VERSION,
        "since": start.isoformat(),
        "open_decisions": found.open_decisions,
        "coverage": round(found.coverage, 3),
        "difference": asdict(found.difference),
        "violations": violations,
        "criteria": criteria,
        "next_step": "A controlled test by account, and a new ADR"
        if all(criteria.values())
        else "Stay with the rules",
    }


async def _main(args: argparse.Namespace) -> Any:
    pool = await create_pool(get_storage_settings().database_url, min_size=0, max_size=1)
    try:
        directory = TenantDirectory(pool)
        tenant = await directory.by_slug(args.tenant)
        if tenant is None:
            raise SystemExit(f"Unknown or inactive tenant: {args.tenant}")
        action = run if args.command == "run" else report
        return await action(directory.database(tenant), datetime.now(UTC))
    finally:
        await pool.close()


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["run", "report"])
    parser.add_argument("--tenant", required=True)
    print(json.dumps(asyncio.run(_main(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
