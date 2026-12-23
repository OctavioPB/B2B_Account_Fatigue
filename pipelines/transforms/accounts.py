"""Reads the accounts that a job must score."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# arr_band as stored by the enrichment step → weight set in the fatigue engine
SEGMENT_BY_ARR_BAND = {
    "STARTUP": "SMB",
    "SMB": "SMB",
    "MID_MARKET": "MID_MARKET",
    "ENTERPRISE": "ENTERPRISE",
    "LARGE_ENTERPRISE": "ENTERPRISE",
}


class CoverageError(RuntimeError):
    """A job finished without a result for every active account."""


@dataclass(frozen=True)
class AccountRow:
    """An active account and the size of its known committee."""

    account_id: str
    domain: str
    segment: str
    committee_size: int
    seniorities: frozenset[str] = frozenset()


async def fetch_active_accounts(conn: Any) -> list[AccountRow]:
    """Return every active account, ordered by domain."""
    rows = await conn.fetch(
        """
        SELECT a.id::text AS account_id, a.domain, a.arr_band,
               COUNT(m.id) FILTER (WHERE m.is_active) AS committee_size,
               array_agg(DISTINCT m.seniority_level::text) FILTER (WHERE m.is_active)
                   AS seniorities
        FROM accounts a
        LEFT JOIN committee_members m ON m.account_id = a.id
        WHERE a.is_active
        GROUP BY a.id
        ORDER BY a.domain
        """
    )
    return [
        AccountRow(
            account_id=r["account_id"],
            domain=r["domain"],
            segment=SEGMENT_BY_ARR_BAND.get(r["arr_band"] or "", "DEFAULT"),
            committee_size=r["committee_size"],
            seniorities=frozenset(r["seniorities"] or ()),
        )
        for r in rows
    ]
