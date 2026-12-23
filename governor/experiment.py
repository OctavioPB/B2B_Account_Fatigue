"""Controlled comparison for a pilot: which accounts the Governor limits (ADR 0013).

Accounts, not people or contacts, are assigned at random, because one contact affects
the whole committee. The groups are stored before enforcement begins.
"""

from __future__ import annotations

import hashlib
import secrets
from itertools import groupby
from typing import Any

from governor.rules import Mode
from governor.service import GovernorError, current_mode

KIND = "GOVERNOR"


def _position(seed: str, account_id: str) -> float:
    """Return a fixed number from 0 to 1 for an account."""
    digest = hashlib.sha256(f"{seed}|{account_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def assign(accounts: list[tuple[str, str]], share: float, seed: str) -> dict[str, str]:
    """Divide accounts of each size at random, so both groups have a similar mix.

    Args:
        accounts: Pairs of account id and size.
        share: Part of the accounts in the control group.
        seed: Makes the result repeatable.
    """
    arms: dict[str, str] = {}
    ordered = sorted(accounts, key=lambda a: (a[1], _position(seed, a[0])))
    for size, members in groupby(ordered, key=lambda a: a[1]):
        ids = [account_id for account_id, _ in members]
        exact = share * len(ids)
        # Chance decides the last account. Rounding would never add a control in small groups
        controls = int(exact) + (_position(seed, size) < exact % 1)
        arms |= {a: "CONTROL" if i < controls else "TREATMENT" for i, a in enumerate(ids)}
    return arms


async def running(conn: Any) -> dict[str, Any] | None:
    """Return the current comparison with the size of its groups."""
    row = await conn.fetchrow(
        """
        SELECT e.id::text, e.name, e.control_share::float8 AS control_share, e.seed, e.created_by,
               e.started_at, COUNT(*) FILTER (WHERE a.arm = 'TREATMENT') AS treatment,
               COUNT(*) FILTER (WHERE a.arm = 'CONTROL') AS control
        FROM experiments e LEFT JOIN experiment_assignments a ON a.experiment_id = e.id
        WHERE e.kind = $1 AND e.ended_at IS NULL GROUP BY e.id
        """,
        KIND,
    )
    return dict(row) if row else None


async def start(conn: Any, name: str, share: float, created_by: str) -> None:
    """Assign every active account to a group.

    Raises:
        GovernorError: If a comparison is running or limits are already enforced.
    """
    if await running(conn):
        raise GovernorError("A comparison is already running")
    if await current_mode(conn) == Mode.ENFORCE:
        raise GovernorError("Start the comparison before enforcing limits, not after")
    seed = secrets.token_hex(16)
    experiment_id = await conn.fetchval(
        """
        INSERT INTO experiments (name, kind, control_share, seed, created_by)
        VALUES ($1, $2, $3::float8::numeric, $4, $5) RETURNING id
        """,
        name,
        KIND,
        share,
        seed,
        created_by,
    )
    rows = await conn.fetch(
        "SELECT id::text, COALESCE(arr_band, 'UNKNOWN') AS size FROM accounts WHERE is_active"
    )
    sizes = {r["id"]: r["size"] for r in rows}
    arms = assign(list(sizes.items()), share, seed)
    await _store(conn, experiment_id, arms, sizes)


async def assign_new_accounts(conn: Any) -> int:
    """Assign the accounts that appeared after the start. Returns how many."""
    current = await running(conn)
    if current is None:
        return 0
    rows = await conn.fetch(
        """
        SELECT id::text, COALESCE(arr_band, 'UNKNOWN') AS size FROM accounts a
        WHERE is_active AND NOT EXISTS (SELECT 1 FROM experiment_assignments x
                                        WHERE x.experiment_id = $1::uuid AND x.account_id = a.id)
        """,
        current["id"],
    )
    arms = {
        r["id"]: "CONTROL"
        if _position(current["seed"], r["id"]) < current["control_share"]
        else "TREATMENT"
        for r in rows
    }
    await _store(conn, current["id"], arms, {r["id"]: r["size"] for r in rows})
    return len(arms)


async def _store(
    conn: Any, experiment_id: Any, arms: dict[str, str], sizes: dict[str, str]
) -> None:
    await conn.executemany(
        """
        INSERT INTO experiment_assignments (experiment_id, account_id, arm, stratum)
        VALUES ($1::uuid, $2::uuid, $3, $4) ON CONFLICT DO NOTHING
        """,
        [(experiment_id, account_id, arm, sizes[account_id]) for account_id, arm in arms.items()],
    )


async def end(conn: Any) -> bool:
    """End the comparison. Every account is then treated the same."""
    return bool(
        await conn.fetchval(
            "UPDATE experiments SET ended_at = NOW() WHERE kind = $1 AND ended_at IS NULL "
            "RETURNING TRUE",
            KIND,
        )
    )
