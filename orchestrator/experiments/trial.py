"""Tests one action against the choice of the rules, by account.

The measure, the smallest effect of interest and the number of accounts are fixed before
the start. An account belongs to one group for the whole test and counts once.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime
from typing import Any

import numpy as np

from orchestrator.experiments.selection import ActionTest, acceptable, is_treated
from orchestrator.experiments.sequential import accounts_needed, difference
from orchestrator.models import ActionType
from scoring.models import AccountFatigueScore, FatigueSeverity

KIND = "ACTION"
MEASURES = {"RESPONDED": "o.replied OR o.met", "MET": "o.met"}
HORIZONS = (7, 30)
_USUAL_RATE = 0.2
_RESTED = AccountFatigueScore("", "", 0.0, FatigueSeverity.LOW)


class TrialError(RuntimeError):
    """The test cannot be started. The message is shown to the person."""


async def running(conn: Any) -> dict[str, Any] | None:
    """Return the test that runs now, with its settings."""
    return await _fetch(conn, "ended_at IS NULL")


async def latest(conn: Any) -> dict[str, Any] | None:
    """Return the test that runs now, or the last one."""
    return await _fetch(conn, "TRUE")


async def _fetch(conn: Any, condition: str) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        f"SELECT id::text, name, seed, created_by, started_at, ended_at, settings::text, "  # noqa: S608
        f"result::text FROM experiments WHERE kind = $1 AND {condition} "
        "ORDER BY started_at DESC LIMIT 1",
        KIND,
    )
    if row is None:
        return None
    return {
        **dict(row),
        **json.loads(row["settings"]),
        "result": json.loads(row["result"]) if row["result"] else None,
    }


async def current_test(conn: Any) -> ActionTest | None:
    """Return the running test in the form that the selection needs."""
    test = await running(conn)
    if test is None:
        return None
    return ActionTest(
        test["id"],
        test["seed"],
        ActionType(test["rule_action"]),
        ActionType(test["alternative"]),
    )


async def usual_rate(conn: Any, action: ActionType, measure: str, horizon: int) -> float | None:
    """Return the share of past decisions with the outcome, or None if there are few."""
    row = await conn.fetchrow(
        f"SELECT COUNT(*) AS n, AVG(({MEASURES[measure]})::int)::float8 AS rate "  # noqa: S608
        "FROM account_outcomes o JOIN nba_decisions d ON d.action_id = o.action_id "
        "WHERE d.chosen_action = $1 AND o.horizon_days = $2::int",
        action.value,
        horizon,
    )
    return row["rate"] if row["n"] >= 100 else None


async def start(
    conn: Any,
    name: str,
    rule_action: ActionType,
    alternative: ActionType,
    measure: str,
    effect: float,
    created_by: str,
    horizon: int = 30,
) -> None:
    """Start a test. What counts as a result is fixed here.

    Raises:
        TrialError: If a test is running or the rules do not accept the alternative.
    """
    if await running(conn):
        raise TrialError("A test is already running")
    if alternative not in acceptable(rule_action, _RESTED)[1:]:
        raise TrialError("The rules do not accept this alternative")
    rate = await usual_rate(conn, rule_action, measure, horizon)
    settings = {
        "rule_action": rule_action.value,
        "alternative": alternative.value,
        "measure": measure,
        "horizon": horizon,
        "effect": effect,
        "usual_rate": rate,
        "accounts_needed": accounts_needed(_USUAL_RATE if rate is None else rate, effect),
    }
    await conn.execute(
        "INSERT INTO experiments (name, kind, control_share, seed, created_by, settings) "
        "VALUES ($1, $2, 0.5, $3, $4, $5::jsonb)",
        name,
        KIND,
        secrets.token_hex(16),
        created_by,
        json.dumps(settings),
    )


async def record_groups(conn: Any, test: ActionTest, account_ids: list[str]) -> None:
    """Store the group of the accounts that got their first decision in the test."""
    await conn.executemany(
        "INSERT INTO experiment_assignments (experiment_id, account_id, arm, stratum) "
        "VALUES ($1::uuid, $2::uuid, $3, 'ALL') ON CONFLICT DO NOTHING",
        [(test.id, a, "TREATMENT" if is_treated(test.seed, a) else "CONTROL") for a in account_ids],
    )


async def results(conn: Any, test: dict[str, Any]) -> dict[str, Any]:
    """Return the state of a test. It can be read at any time without spoiling the test."""
    rows = await conn.fetch(
        f"""
        SELECT DISTINCT ON (d.account_id) d.chosen_action = $2 AS treated,
               ({MEASURES[test["measure"]]}) AS outcome, o.opted_out
        FROM nba_decisions d
        LEFT JOIN account_outcomes o ON o.action_id = d.action_id AND o.horizon_days = $3::int
        WHERE d.policy = 'test:' || $1
        ORDER BY d.account_id, d.decided_at
        """,  # noqa: S608 - from a fixed list
        test["id"],
        test["alternative"],
        test["horizon"],
    )
    known = [r for r in rows if r["outcome"] is not None]
    treated = np.array([r["treated"] for r in known], dtype=bool)
    planned = test["accounts_needed"]
    found: dict[str, Any] = {}
    for name in ("outcome", "opted_out"):
        y = np.array([r[name] for r in known], dtype=float)
        interval = difference(treated, y, planned)
        found[name] = {
            "alternative": float(y[treated].mean()) if treated.any() else None,
            "rules": float(y[~treated].mean()) if (~treated).any() else None,
            "difference": interval.estimate if interval else None,
            "low": interval.low if interval else None,
            "high": interval.high if interval else None,
        }
    return {
        "accounts": len(rows),
        "accounts_with_result": len(known),
        "status": _status(found, len(known), planned),
        "outcome": found["outcome"],
        "opted_out": found["opted_out"],
    }


def _status(found: dict[str, Any], known: int, planned: int) -> str:
    result, harm = found["outcome"], found["opted_out"]
    if result["low"] is None:
        return "TOO_EARLY"
    if harm["low"] > 0:
        return "MORE_OPT_OUTS"
    if result["high"] < 0:
        return "WORSE"
    if result["low"] > 0:
        return "BETTER"
    return "NO_CLEAR_DIFFERENCE" if known >= planned else "RUNNING"


async def end(conn: Any, reason: str) -> bool:
    """End the test and keep its result. Returns False if none was running."""
    test = await running(conn)
    if test is None:
        return False
    result = {**await results(conn, test), "ended_because": reason}
    await conn.execute(
        "UPDATE experiments SET ended_at = NOW(), result = $2::jsonb WHERE id = $1::uuid",
        test["id"],
        json.dumps(result),
    )
    return True


async def stop_if_harmful(conn: Any, as_of: datetime) -> bool:
    """End a test whose alternative is clearly worse. Nobody has to notice it first."""
    test = await running(conn)
    if test is None or test["started_at"] > as_of:
        return False
    status = (await results(conn, test))["status"]
    return status in ("MORE_OPT_OUTS", "WORSE") and await end(conn, status)
