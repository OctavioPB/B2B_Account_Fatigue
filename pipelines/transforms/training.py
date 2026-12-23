"""Builds training data for one tenant from its own history. One row per account and week."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from pipelines.transforms.accounts import fetch_active_accounts
from pipelines.transforms.intent import LOOKBACK, fetch_features
from scoring.churn.hazard import hazard_row
from scoring.playbook import load_playbook

WEEK = timedelta(days=7)
#: Both models predict what happens in the next 30 days
HORIZON = timedelta(days=30)
_MAX_WEEKS = 156


@dataclass(frozen=True)
class Table:
    """Features and labels, oldest first."""

    X: np.ndarray
    y: np.ndarray
    day: np.ndarray
    account: np.ndarray
    segment: np.ndarray

    def where(self, mask: np.ndarray) -> Table:
        """Return the rows of a mask."""
        return Table(*(getattr(self, name)[mask] for name in self.__dataclass_fields__))


@dataclass
class _Deal:
    account_id: str
    opened_at: datetime
    closed_at: datetime | None
    result: str


async def _deals(conn: Any, as_of: datetime) -> dict[str, list[_Deal]]:
    rows = await conn.fetch(
        """
        SELECT account_id::text AS account_id, MIN(occurred_at) AS opened_at,
               MIN(occurred_at) FILTER (WHERE result <> 'OPEN') AS closed_at,
               (array_agg(result ORDER BY occurred_at DESC))[1] AS result
        FROM deals WHERE occurred_at <= $1 GROUP BY account_id, crm_source, external_id
        """,
        as_of,
    )
    deals: dict[str, list[_Deal]] = {}
    for r in rows:
        deals.setdefault(r["account_id"], []).append(_Deal(**r))
    return deals


async def fetch_tables(conn: Any, as_of: datetime) -> dict[str, Table]:
    """Return the training rows of ``CHURN``, ``INTENT`` and ``TIME_TO_LOSS``.

    - Churn: accounts with an open deal. Label: a deal was lost in the next 30 days.
    - Intent: all accounts with signals. Label: a meeting took place, a deal was opened or
      won in the next 30 days.
    - Time to loss: accounts with an open deal. Label: it was lost in the next week.

    Features use only events before each week. The committee is the current one, because
    its history is not stored per week.
    """
    accounts = await fetch_active_accounts(conn)
    segments = {a.account_id: a.segment for a in accounts}
    playbook = (await load_playbook(conn)).playbook
    deals = await _deals(conn, as_of)
    meetings: dict[str, list[datetime]] = {}
    for r in await conn.fetch(
        "SELECT account_id::text AS account_id, occurred_at FROM fct_outreach_touch "
        "WHERE touch_type = 'MEETING_HELD' AND occurred_at <= $1",
        as_of,
    ):
        meetings.setdefault(r["account_id"], []).append(r["occurred_at"])
    first = await conn.fetchval("SELECT MIN(occurred_at) FROM v_account_signals")

    rows: dict[str, list[tuple[Any, ...]]] = {"CHURN": [], "INTENT": [], "TIME_TO_LOSS": []}
    start = max(first + LOOKBACK, as_of - _MAX_WEEKS * WEEK) if first else as_of
    week = start
    while accounts and week + WEEK <= as_of:
        day = (week - start).days
        is_known = week + HORIZON <= as_of
        for v in await fetch_features(conn, accounts, week, playbook):
            key, x = v.account_id, v.to_feature_array()
            open_deals = [
                d
                for d in deals.get(key, [])
                if d.opened_at <= week and (d.closed_at is None or d.closed_at > week)
            ]

            def _lost(until: datetime, found: list[_Deal] = open_deals) -> bool:
                return any(
                    d.result == "LOST" and d.closed_at and d.closed_at <= until for d in found
                )

            if open_deals:
                age = (week - min(d.opened_at for d in open_deals)).days / 7
                rows["TIME_TO_LOSS"].append((hazard_row(x, age), _lost(week + WEEK), day, key))
                if is_known:
                    rows["CHURN"].append((x, _lost(week + HORIZON), day, key))
            if is_known and v.total_signals_30d:
                progress = [d.opened_at for d in deals.get(key, [])]
                progress += [
                    d.closed_at for d in deals.get(key, []) if d.result == "WON" and d.closed_at
                ]
                progress += meetings.get(key, [])
                rows["INTENT"].append(
                    (x, any(week < t <= week + HORIZON for t in progress), day, key)
                )
        week += WEEK
    return {name: _table(found, segments) for name, found in rows.items()}


def _table(rows: list[tuple[Any, ...]], segments: dict[str, str]) -> Table:
    return Table(
        X=np.array([r[0] for r in rows], dtype=float),
        y=np.array([r[1] for r in rows], dtype=int),
        day=np.array([r[2] for r in rows], dtype=float),
        account=np.array([r[3] for r in rows], dtype=object),
        segment=np.array([segments[r[3]] for r in rows], dtype=object),
    )
