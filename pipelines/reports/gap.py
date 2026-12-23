"""Coordination Gap Report: patterns in a customer's own contact history.

It needs no trained model and no write access. Every pattern is an association.
Past data cannot prove that contact volume caused a result.

    python -m pipelines.reports.gap --tenant acme --check 20

prints 20 random overlaps with the contacts behind each, for a manual check.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from pipelines.transforms.accounts import SEGMENT_BY_ARR_BAND
from storage.config import get_storage_settings
from storage.tenancy import TenantDatabase, TenantDirectory, create_pool

PERIOD = timedelta(days=90)
FOLLOW_UP = timedelta(days=7)
QUIET_AFTER = timedelta(days=30)
BEFORE_RESULT = timedelta(days=28)
MIN_COMMITTEE = 3
MIN_CONTACTS = 3
#: Smaller groups say more about single deals than about a pattern
MIN_GROUP = 5
_MAX_ROWS = 100

# Who made a contact. Unknown senders are left out: two unknowns may be one person.
# A meeting has several hosts by design, so it is not an overlap.
_SENDER = """
    CASE WHEN sender_ref IS NOT NULL THEN sender_system || ':' || sender_ref
         WHEN sender_type <> 'UNKNOWN' THEN sender_system || ':' || sender_type END
"""

_OVERLAPS_SQL = f"""
    SELECT account_domain AS domain, date_trunc('week', occurred_at, 'UTC') AS week,
           COUNT(DISTINCT sender) AS senders,
           COUNT(DISTINCT sender) FILTER (WHERE sender_type = 'HUMAN') AS people,
           COUNT(*) AS contacts, COUNT(DISTINCT member_id) AS recipients,
           array_agg(DISTINCT channel) AS channels,
           array_agg(event_id ORDER BY occurred_at) AS event_ids
    FROM (SELECT *, {_SENDER} AS sender FROM fct_outreach_touch
          WHERE direction = 'OUTBOUND' AND touch_type <> 'MEETING_HELD'
            AND occurred_at > $1 AND occurred_at <= $2) t
    WHERE sender IS NOT NULL
    GROUP BY 1, 2 HAVING COUNT(DISTINCT sender) >= 2
    ORDER BY senders DESC, contacts DESC, domain, week
"""  # noqa: S608 - built from the constant above

_SINGLE_CONTACT_SQL = """
    SELECT a.domain, c.known, t.contacts, m.title AS contacted_role
    FROM accounts a
    JOIN LATERAL (SELECT COUNT(*) AS known FROM committee_members
                  WHERE account_id = a.id AND is_active) c ON c.known >= $3
    JOIN LATERAL (SELECT COUNT(*) AS contacts, COUNT(DISTINCT member_id) AS members,
                         MIN(member_id::text)::uuid AS member_id
                  FROM fct_outreach_touch
                  WHERE account_id = a.id AND direction = 'OUTBOUND' AND member_id IS NOT NULL
                    AND occurred_at > $1 AND occurred_at <= $2) t
         ON t.members = 1 AND t.contacts >= $4
    LEFT JOIN committee_members m ON m.id = t.member_id
    WHERE a.is_active
    ORDER BY c.known DESC, t.contacts DESC, a.domain
"""

# For each deal with a result in the period: contacts in the 4 weeks before it.
_DEALS_SQL = """
    WITH limits AS (SELECT $2::timestamptz - $3::interval AS quiet_since),
    history AS (
        SELECT crm_source, external_id, account_id, account_domain, stage, result, occurred_at,
               LAG(stage) OVER w AS previous_stage, LAG(result) OVER w AS previous_result
        FROM deals WHERE occurred_at <= $2 AND stage IS NOT NULL
        WINDOW w AS (PARTITION BY crm_source, external_id ORDER BY occurred_at, ingested_at)
    ), latest AS (
        SELECT DISTINCT ON (crm_source, external_id) * FROM history
        ORDER BY crm_source, external_id, occurred_at DESC
    ), moved AS (
        SELECT crm_source, external_id, MAX(occurred_at) AS moved_at FROM history
        WHERE stage <> previous_stage AND result <> 'LOST' GROUP BY 1, 2
    ), classified AS (
        SELECT l.account_id,
               CASE WHEN l.result = 'LOST' AND l.occurred_at > $1 THEN 'LOST_OR_QUIET'
                    WHEN m.moved_at > $1 AND (l.result = 'WON' OR m.moved_at > quiet_since)
                        THEN 'PROGRESSED'
                    WHEN l.result = 'OPEN' AND r.last_response BETWEEN $1 AND quiet_since
                        THEN 'LOST_OR_QUIET' END AS outcome,
               CASE WHEN l.result = 'LOST' THEN l.occurred_at
                    WHEN m.moved_at > $1 AND (l.result = 'WON' OR m.moved_at > quiet_since)
                        THEN m.moved_at
                    -- The weeks after the last response, in which the account went quiet
                    ELSE r.last_response + $4::interval END AS reference
        FROM latest l CROSS JOIN limits
        LEFT JOIN moved m USING (crm_source, external_id)
        LEFT JOIN LATERAL (
            SELECT MAX(occurred_at) AS last_response FROM fct_outreach_touch
            WHERE account_id = l.account_id AND occurred_at <= $2 AND NOT is_probable_machine
              AND (direction = 'INBOUND' OR touch_type = 'MEETING_HELD')
              AND touch_type NOT IN ('BOUNCED', 'UNSUBSCRIBED', 'SPAM_REPORTED')) r ON TRUE
    )
    SELECT c.outcome,
           (SELECT COUNT(*) FROM fct_outreach_touch t
            WHERE t.account_id = c.account_id AND t.direction = 'OUTBOUND'
              AND t.occurred_at > c.reference - $4::interval AND t.occurred_at <= c.reference
           ) AS contacts
    FROM classified c WHERE c.outcome IS NOT NULL
"""

_NO_FOLLOW_UP_SQL = """
    SELECT DISTINCT ON (s.account_domain) s.account_domain AS domain, s.occurred_at AS signal_at,
           s.source_system AS source, m.title AS role
    FROM v_account_signals s
    JOIN accounts a ON a.domain = s.account_domain AND a.is_active
    LEFT JOIN committee_members m ON m.account_id = a.id AND m.email = s.contact_email
    WHERE s.is_high_intent AND s.occurred_at > $1
      AND s.occurred_at <= $2::timestamptz - $3::interval
      AND NOT EXISTS (
          SELECT 1 FROM fct_outreach_touch t
          WHERE t.account_id = a.id AND t.direction = 'OUTBOUND'
            AND t.occurred_at > s.occurred_at AND t.occurred_at <= s.occurred_at + $3::interval)
    ORDER BY s.account_domain, s.occurred_at DESC
"""

_COVERAGE_SQL = f"""
    SELECT COUNT(*) AS contacts, COUNT({_SENDER}) AS with_sender,
           COUNT(member_id) AS with_person, MIN(occurred_at) AS first_contact,
           MAX(occurred_at) AS last_contact, array_agg(DISTINCT sender_system) AS systems,
           array_agg(DISTINCT channel) AS channels, COUNT(DISTINCT account_id) AS accounts_contacted
    FROM fct_outreach_touch
    WHERE direction = 'OUTBOUND' AND occurred_at > $1 AND occurred_at <= $2
"""  # noqa: S608 - built from the constant above


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def _volume(contacts: list[int]) -> dict[str, Any]:
    """Describe a group of deals. The value is withheld for a small group."""
    enough = len(contacts) >= MIN_GROUP
    return {
        "deals": len(contacts),
        "median_contacts_per_week": round(median(contacts) / 4, 1) if enough else None,
    }


async def gap_report(db: TenantDatabase, as_of: datetime | None = None) -> dict[str, Any]:
    """Compute the report for the 90 days before ``as_of``."""
    as_of = as_of or datetime.now(UTC)
    period = (as_of - PERIOD, as_of)
    async with db.acquire() as conn:
        accounts = await conn.fetchval("SELECT COUNT(*) FROM accounts WHERE is_active")
        coverage = dict(await conn.fetchrow(_COVERAGE_SQL, *period))
        overlaps = [dict(r) for r in await conn.fetch(_OVERLAPS_SQL, *period)]
        single = await conn.fetch(_SINGLE_CONTACT_SQL, *period, MIN_COMMITTEE, MIN_CONTACTS)
        deals = await conn.fetch(_DEALS_SQL, *period, QUIET_AFTER, BEFORE_RESULT)
        waiting = await conn.fetch(_NO_FOLLOW_UP_SQL, *period, FOLLOW_UP)
    groups = {
        name: [r["contacts"] for r in deals if r["outcome"] == name]
        for name in ("PROGRESSED", "LOST_OR_QUIET")
    }
    overlapping = {o["domain"] for o in overlaps}
    contacted = coverage["accounts_contacted"]
    waiting_rows = sorted((dict(r) for r in waiting), key=lambda r: r["signal_at"], reverse=True)
    return {
        "period_start": period[0],
        "period_end": as_of,
        "accounts": accounts,
        "coverage": {
            "contacts": coverage["contacts"],
            "accounts_contacted": contacted,
            "sender_known": _share(coverage["with_sender"], coverage["contacts"]),
            "person_known": _share(coverage["with_person"], coverage["contacts"]),
            "first_contact": coverage["first_contact"],
            "last_contact": coverage["last_contact"],
            "systems": sorted(coverage["systems"] or []),
            "channels": sorted(coverage["channels"] or []),
        },
        "overlaps": {
            "accounts": len(overlapping),
            "share_of_contacted": _share(len(overlapping), contacted),
            "weeks": len(overlaps),
            "examples": [
                {k: v for k, v in o.items() if k != "event_ids"} for o in overlaps[:_MAX_ROWS]
            ],
        },
        "single_contact": {
            "accounts": len(single),
            "share_of_contacted": _share(len(single), contacted),
            "examples": [dict(r) for r in single[:_MAX_ROWS]],
        },
        "contact_volume": {
            "progressed": _volume(groups["PROGRESSED"]),
            "lost_or_quiet": _volume(groups["LOST_OR_QUIET"]),
        },
        "no_follow_up": {"accounts": len(waiting_rows), "examples": waiting_rows[:_MAX_ROWS]},
    }


async def benchmark(
    db: TenantDatabase, domain: str, as_of: datetime | None = None
) -> dict[str, Any] | None:
    """Compare an account's last 30 days with the customer's similar accounts.

    Similar means the same size segment. Data of other customers is never used.
    Returns None if there are fewer than five other contacted accounts.
    """
    as_of = as_of or datetime.now(UTC)
    async with db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT a.domain, a.arr_band, COUNT(t.id) AS contacts,
                   COUNT(DISTINCT t.member_id) AS people
            FROM accounts a
            LEFT JOIN fct_outreach_touch t ON t.account_id = a.id AND t.direction = 'OUTBOUND'
                 AND t.occurred_at > $1::timestamptz - INTERVAL '30 days' AND t.occurred_at <= $1
            WHERE a.is_active GROUP BY a.id
            """,
            as_of,
        )
    segments = {r["domain"]: SEGMENT_BY_ARR_BAND.get(r["arr_band"] or "", "DEFAULT") for r in rows}
    own = next((r for r in rows if r["domain"] == domain), None)
    if own is None:
        return None
    # Accounts that nobody contacts would make every other one look busy
    peers = [
        r
        for r in rows
        if r["domain"] != domain and r["contacts"] and segments[r["domain"]] == segments[domain]
    ]
    if len(peers) < MIN_GROUP:
        return None
    return {
        "segment": segments[domain],
        "similar_accounts": len(peers),
        "contacts_30d": own["contacts"],
        "median_contacts_30d": median(r["contacts"] for r in peers),
        "people_contacted_30d": own["people"],
        "median_people_contacted_30d": median(r["people"] for r in peers),
        "busier_than": _share(sum(r["contacts"] < own["contacts"] for r in peers), len(peers)),
    }


async def overlap_sample(
    db: TenantDatabase, size: int, as_of: datetime | None = None, seed: int = 0
) -> list[dict[str, Any]]:
    """Return random overlaps with the contacts behind each one."""
    as_of = as_of or datetime.now(UTC)
    async with db.acquire() as conn:
        overlaps = [dict(r) for r in await conn.fetch(_OVERLAPS_SQL, as_of - PERIOD, as_of)]
        chosen = random.Random(seed).sample(overlaps, min(size, len(overlaps)))  # noqa: S311
        for overlap in chosen:
            rows = await conn.fetch(
                f"""
                SELECT occurred_at, channel, touch_type, {_SENDER} AS sender, m.title AS role,
                       event_id
                FROM fct_outreach_touch t LEFT JOIN committee_members m ON m.id = t.member_id
                WHERE event_id = ANY($1::text[]) ORDER BY occurred_at
                """,  # noqa: S608 - built from the constant above
                overlap.pop("event_ids"),
            )
            overlap["contacts_made"] = [dict(r) for r in rows]
    return chosen


async def _main(slug: str, check: int) -> Any:
    pool = await create_pool(get_storage_settings().database_url, min_size=0, max_size=1)
    try:
        directory = TenantDirectory(pool)
        tenant = await directory.by_slug(slug)
        if tenant is None:
            raise SystemExit(f"Unknown or inactive tenant: {slug}")
        db = directory.database(tenant)
        return await (overlap_sample(db, check) if check else gap_report(db))
    finally:
        await pool.close()


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--check", type=int, default=0, help="Print this many overlaps to check")
    args = parser.parse_args()
    result = asyncio.run(_main(args.tenant, args.check))
    print(json.dumps(result, indent=2, default=str, ensure_ascii=False))


if __name__ == "__main__":
    main()
