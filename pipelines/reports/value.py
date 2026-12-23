"""Value Ledger: what happened in a month, and how much of it can be credited to harmoni.

Three kinds of evidence are never mixed:
  activity     what was recorded. It says nothing about effect
  association  results next to decisions. Other causes are possible
  comparison   random groups of accounts. The only one that supports a claim about cause

A figure is the number of rows that its query returns, so every figure can be opened.
"""

from __future__ import annotations

from datetime import UTC, datetime
from math import sqrt
from typing import Any

from storage.tenancy import TenantDatabase

MIN_ACCOUNTS_PER_ARM = 20
_HORIZON = 30
_Z = 1.96

_EVENT = """
    SELECT 'nba_events' AS source, e.id::text, n.account_domain, e.created_at AS at,
           n.action_type::text || COALESCE(' / ' || e.reason, ' / ' || e.changed_to, '') AS detail
    FROM nba_events e JOIN next_best_actions n ON n.id = e.action_id
    WHERE e.event_type IN ({types}) AND e.created_at >= $1 AND e.created_at < $2
"""
_REQUEST = """
    SELECT 'governor_decisions' AS source, id::text, account_domain, created_at AS at,
           channel || ' / ' || rule_id AS detail
    FROM governor_decisions WHERE {condition} AND created_at >= $1 AND created_at < $2
"""
_OUTCOME = f"""
    SELECT 'account_outcomes' AS source, o.action_id::text AS id, d.account_domain,
           d.decided_at AS at, d.chosen_action AS detail
    FROM account_outcomes o JOIN nba_decisions d ON d.action_id = o.action_id
    LEFT JOIN LATERAL (
        SELECT event_type FROM nba_events e
        WHERE e.action_id = o.action_id AND e.event_type IN ('ACCEPTED', 'CHANGED', 'REJECTED')
        ORDER BY created_at DESC LIMIT 1) r ON TRUE
    WHERE o.horizon_days = {_HORIZON} AND o.computed_at >= $1 AND o.computed_at < $2
      AND {{condition}}
"""  # noqa: S608 - built from a constant
_FOLLOWED = "r.event_type = 'ACCEPTED'"
_NOT_FOLLOWED = "r.event_type IS DISTINCT FROM 'ACCEPTED'"

#: Every figure and the rows behind it. $1 and $2 are the start and end of the period
FIGURES: dict[str, str] = {
    "contacts": """
        SELECT 'fct_outreach_touch' AS source, event_id AS id, account_domain, occurred_at AS at,
               touch_type AS detail
        FROM fct_outreach_touch
        WHERE direction = 'OUTBOUND' AND occurred_at >= $1 AND occurred_at < $2
    """,
    "recommendations": """
        SELECT 'nba_decisions' AS source, action_id::text AS id, account_domain,
               decided_at AS at, chosen_action AS detail
        FROM nba_decisions WHERE decided_at >= $1 AND decided_at < $2
    """,
    "accepted": _EVENT.format(types="'ACCEPTED', 'CHANGED'"),
    "rejected": _EVENT.format(types="'REJECTED'"),
    "pauses": """
        SELECT 'account_cooldowns' AS source, id::text, account_domain, created_at AS at,
               severity::text AS detail
        FROM account_cooldowns
        WHERE entity_type = 'account' AND created_at >= $1 AND created_at < $2
    """,
    "held_back": _REQUEST.format(condition="operation = 'RESERVE' AND decision <> 'ALLOW'"),
    "over_limit_allowed": _REQUEST.format(
        condition="operation = 'RESERVE' AND decision = 'ALLOW' AND evaluated <> 'ALLOW'"
    ),
    "overrides": _REQUEST.format(condition="operation = 'OVERRIDE'"),
    "opt_outs": """
        SELECT 'fct_outreach_touch' AS source, event_id AS id, account_domain, occurred_at AS at,
               touch_type AS detail
        FROM fct_outreach_touch
        WHERE touch_type IN ('UNSUBSCRIBED', 'SPAM_REPORTED')
          AND occurred_at >= $1 AND occurred_at < $2
    """,
    "followed": _OUTCOME.format(condition=_FOLLOWED),
    "followed_replied": _OUTCOME.format(condition=f"{_FOLLOWED} AND o.replied"),
    "not_followed": _OUTCOME.format(condition=_NOT_FOLLOWED),
    "not_followed_replied": _OUTCOME.format(condition=f"{_NOT_FOLLOWED} AND o.replied"),
}
ACTIVITY = (
    "contacts",
    "recommendations",
    "accepted",
    "rejected",
    "pauses",
    "held_back",
    "over_limit_allowed",
    "overrides",
    "opt_outs",
)

# Counted from the moment the limits were enforced, or the account joined
_COMPARISON_SQL = """
    SELECT 'experiment_assignments' AS source, a.account_id::text AS id, c.domain AS account_domain,
           a.assigned_at AS at, a.arm, COALESCE(t.replied, FALSE) AS replied,
           COALESCE(t.met, FALSE) AS met, COALESCE(t.opted_out, FALSE) AS opted_out,
           COALESCE(t.contacts, 0) AS contacts,
           GREATEST(EXTRACT(EPOCH FROM $3 - GREATEST(a.assigned_at, $2::timestamptz)), 0)::float8
               / 604800 AS weeks
    FROM experiment_assignments a JOIN accounts c ON c.id = a.account_id
    CROSS JOIN LATERAL (
        SELECT BOOL_OR(touch_type IN ('EMAIL_REPLIED', 'SOCIAL_REPLIED', 'CALL_RECEIVED'))
                   AS replied,
               BOOL_OR(touch_type = 'MEETING_HELD') AS met,
               BOOL_OR(touch_type IN ('UNSUBSCRIBED', 'SPAM_REPORTED')) AS opted_out,
               COUNT(*) FILTER (WHERE direction = 'OUTBOUND') AS contacts
        FROM fct_outreach_touch
        WHERE account_id = a.account_id AND occurred_at > GREATEST(a.assigned_at, $2)
          AND occurred_at < $3
    ) t
    WHERE a.experiment_id = $1::uuid AND a.assigned_at < $3
    ORDER BY a.arm, c.domain
"""


def month_period(month: str) -> tuple[datetime, datetime]:
    """Return the start and end of a month written as ``2026-11``, in UTC.

    Raises:
        ValueError: If the text is not a month.
    """
    start = datetime.strptime(month, "%Y-%m").replace(tzinfo=UTC)
    end = start.replace(year=start.year + start.month // 12, month=start.month % 12 + 1)
    return start, end


async def count_figures(
    conn: Any, names: tuple[str, ...], start: datetime, end: datetime
) -> dict[str, int]:
    """Return the number of rows behind each figure."""
    counts = ", ".join(
        f"(SELECT COUNT(*) FROM ({FIGURES[n]}) q) AS {n}"  # noqa: S608 - constants
        for n in names
    )
    return dict(await conn.fetchrow(f"SELECT {counts}", start, end))  # noqa: S608 - constants


async def value_report(
    db: TenantDatabase, start: datetime, end: datetime, now: datetime | None = None
) -> dict[str, Any]:
    """Return the month's ledger."""
    now = now or datetime.now(UTC)
    async with db.acquire() as conn:
        counts = await count_figures(conn, tuple(FIGURES), start, end)
        comparison = await _comparison(conn, start, min(end, now))
    return {
        "period_start": start,
        "period_end": end,
        "is_complete": end <= now,
        "activity": {name: counts[name] for name in ACTIVITY},
        "association": {
            "horizon_days": _HORIZON,
            **{
                group: {
                    "recommendations": counts[group],
                    "replied": counts[f"{group}_replied"],
                    "share": _share(counts[f"{group}_replied"], counts[group]),
                }
                for group in ("followed", "not_followed")
            },
        },
        "comparison": comparison,
    }


async def records(
    db: TenantDatabase, figure: str, start: datetime, end: datetime, limit: int = 100
) -> list[dict[str, Any]]:
    """Return the newest rows behind a figure.

    Raises:
        KeyError: If there is no such figure.
    """
    async with db.acquire() as conn:
        if figure in ("treatment", "control"):
            experiment = await _experiment(conn, start, end)
            if experiment is None or experiment["enforced_at"] is None:
                return []
            rows = await conn.fetch(
                _COMPARISON_SQL, experiment["id"], experiment["enforced_at"], end
            )
            return [
                {
                    **{k: r[k] for k in ("source", "id", "account_domain", "at")},
                    "detail": ", ".join(
                        [f"{r['contacts']} contacts"]
                        + [k.replace("_", " ") for k in ("replied", "met", "opted_out") if r[k]]
                    ),
                }
                for r in rows
                if r["arm"] == figure.upper()
            ][:limit]
        query = f"SELECT * FROM ({FIGURES[figure]}) q ORDER BY at DESC, id LIMIT $3"  # noqa: S608
        return [dict(r) for r in await conn.fetch(query, start, end, limit)]


async def _experiment(conn: Any, start: datetime, end: datetime) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        """
        SELECT e.id::text, e.name, e.started_at, e.ended_at,
               (SELECT MIN(created_at) FROM governor_mode_changes
                WHERE mode = 'enforce' AND created_at >= e.started_at
                  AND created_at < COALESCE(e.ended_at, 'infinity')) AS enforced_at
        FROM experiments e
        WHERE e.kind = 'GOVERNOR' AND e.started_at < $2
          AND (e.ended_at IS NULL OR e.ended_at > $1)
        ORDER BY e.started_at DESC LIMIT 1
        """,
        start,
        end,
    )
    return dict(row) if row else None


async def _comparison(conn: Any, start: datetime, end: datetime) -> dict[str, Any] | None:
    """Compare the random groups since enforcement began, not only this month."""
    experiment = await _experiment(conn, start, end)
    if experiment is None:
        return None
    until = min(end, experiment["ended_at"] or end)
    enforced_at = experiment["enforced_at"]
    result = {
        "name": experiment["name"],
        "started_at": experiment["started_at"],
        "enforced_at": enforced_at,
        "until": until,
        "min_accounts": MIN_ACCOUNTS_PER_ARM,
        "treatment": 0,
        "control": 0,
        "metrics": [],
        "contacts_per_week": None,
    }
    if enforced_at is None or enforced_at >= until:
        return result
    rows = await conn.fetch(_COMPARISON_SQL, experiment["id"], enforced_at, until)
    arms = {arm: [r for r in rows if r["arm"] == arm.upper()] for arm in ("treatment", "control")}
    result |= {arm: len(members) for arm, members in arms.items()}
    if min(len(members) for members in arms.values()) < MIN_ACCOUNTS_PER_ARM:
        return result
    result["contacts_per_week"] = {
        arm: round(sum(r["contacts"] for r in m) / max(sum(r["weeks"] for r in m), 1e-9), 2)
        for arm, m in arms.items()
    }
    for metric in ("replied", "met", "opted_out"):
        a = sum(r[metric] for r in arms["treatment"])
        b = sum(r[metric] for r in arms["control"])
        n, m = len(arms["treatment"]), len(arms["control"])
        low, high = difference_interval(a, n, b, m)
        result["metrics"].append(
            {
                "metric": metric,
                # Chosen before the data exists. The others are only for safety and context
                "is_primary": metric == "replied",
                "treatment": round(a / n, 4),
                "control": round(b / m, 4),
                "difference": round(a / n - b / m, 4),
                "low": round(low, 4),
                "high": round(high, 4),
                "is_conclusive": low > 0 or high < 0,
            }
        )
    return result


def _wilson(successes: int, total: int) -> tuple[float, float]:
    p, z2 = successes / total, _Z**2
    centre = (p + z2 / (2 * total)) / (1 + z2 / total)
    half = _Z * sqrt(p * (1 - p) / total + z2 / (4 * total**2)) / (1 + z2 / total)
    return centre - half, centre + half


def difference_interval(a: int, n: int, b: int, m: int) -> tuple[float, float]:
    """Return the 95% interval of a/n - b/m, by Newcombe's method for small groups."""
    p, q = a / n, b / m
    (p_low, p_high), (q_low, q_high) = _wilson(a, n), _wilson(b, m)
    low = p - q - sqrt((p - p_low) ** 2 + (q_high - q) ** 2)
    high = p - q + sqrt((p_high - p) ** 2 + (q - q_low) ** 2)
    return low, high


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None
