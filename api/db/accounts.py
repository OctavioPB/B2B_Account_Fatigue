"""Reads accounts, scores and actions for the API."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from storage.tenancy import TenantDatabase

# Where each kind of evidence comes from
_SOURCES = {
    "email": "raw_email_engagements",
    "crm": "raw_crm_contact_activities",
    "web": "raw_web_pageviews",
    "webinar": "raw_webinar_attendances",
}
_COVERAGE_WINDOW = timedelta(days=90)

_PROFILE_SQL = """
    SELECT a.id, a.domain, a.name AS display_name, a.industry, a.arr_band, a.employee_count,
           a.is_active, a.created_at, a.updated_at,
           (SELECT COUNT(*) FROM committee_members m
            WHERE m.account_id = a.id AND m.is_active) AS committee_size
    FROM accounts a
"""


def _decode(row: Any, *json_columns: str) -> dict[str, Any]:
    result = dict(row)
    for column in json_columns:
        if result[column] is not None:
            result[column] = json.loads(result[column])
    return result


class AccountReader:
    """Read-only queries. Nothing here returns a contact's name or email."""

    def __init__(self, db: TenantDatabase) -> None:
        self._db = db

    async def list_accounts(self, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
        """Return a page of accounts, most fatigued first, and the total."""
        async with self._db.acquire() as conn:
            total = await conn.fetchval("SELECT COUNT(*) FROM accounts WHERE is_active")
            rows = await conn.fetch(
                f"""
                WITH profile AS ({_PROFILE_SQL})
                SELECT p.*, f.score AS fatigue_score, f.severity::text AS fatigue_severity,
                       i.score AS intent_score, c.score AS churn_probability,
                       c.risk_level::text AS churn_risk_level,
                       n.action_type::text AS action_type, n.priority AS action_priority,
                       r.event_type AS action_response
                FROM profile p
                LEFT JOIN LATERAL (
                    SELECT score, severity FROM account_fatigue_scores
                    WHERE account_id = p.id ORDER BY computed_at DESC LIMIT 1) f ON TRUE
                LEFT JOIN LATERAL (
                    SELECT score FROM account_scores
                    WHERE account_id = p.id AND score_type = 'INTENT'
                    ORDER BY computed_at DESC LIMIT 1) i ON TRUE
                LEFT JOIN LATERAL (
                    SELECT score, risk_level FROM account_scores
                    WHERE account_id = p.id AND score_type = 'CHURN'
                    ORDER BY computed_at DESC LIMIT 1) c ON TRUE
                LEFT JOIN LATERAL (
                    SELECT id, action_type, priority FROM next_best_actions
                    WHERE account_id = p.id AND is_active AND expires_at > NOW()
                    ORDER BY created_at DESC LIMIT 1) n ON TRUE
                LEFT JOIN LATERAL (
                    SELECT event_type FROM nba_events
                    WHERE action_id = n.id AND event_type NOT IN ('SHOWN', 'EXPIRED')
                    ORDER BY created_at DESC LIMIT 1) r ON TRUE
                WHERE p.is_active
                ORDER BY f.score DESC NULLS LAST, p.domain
                LIMIT $1 OFFSET $2
                """,  # noqa: S608 - built from the constant above
                limit,
                offset,
            )
        return [dict(r) for r in rows], total

    async def profile(self, domain: str) -> dict[str, Any] | None:
        """Return one account. An alias such as a former domain also finds it."""
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                f"""
                {_PROFILE_SQL}
                WHERE a.domain = $1 OR a.domain = (
                    SELECT canonical_domain FROM domain_aliases
                    WHERE alias_domain = $1 AND effective_from <= NOW()
                      AND (effective_to IS NULL OR effective_to > NOW())
                    ORDER BY effective_from DESC LIMIT 1)
                ORDER BY (a.domain = $1) DESC LIMIT 1
                """,  # noqa: S608 - built from the constant above
                domain,
            )
        return dict(row) if row else None

    async def fatigue(self, account_id: Any) -> dict[str, Any] | None:
        """Return the latest fatigue score."""
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT account_domain, score, severity::text AS severity, components::text,
                       severity IN ('HIGH', 'CRITICAL') AS is_over_threshold, computed_at
                FROM account_fatigue_scores WHERE account_id = $1
                ORDER BY computed_at DESC LIMIT 1
                """,
                account_id,
            )
        return _decode(row, "components") if row else None

    async def intent(self, account_id: Any) -> dict[str, Any] | None:
        """Return the latest intent score."""
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT account_domain, score AS intent_score, COALESCE(confidence, 0) AS confidence,
                       signal_breakdown::text, computed_at
                FROM account_scores WHERE account_id = $1 AND score_type = 'INTENT'
                ORDER BY computed_at DESC LIMIT 1
                """,
                account_id,
            )
        return _score(row) if row else None

    async def churn(self, account_id: Any) -> dict[str, Any] | None:
        """Return the latest churn prediction."""
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT account_domain, score AS churn_probability, risk_level::text AS risk_level,
                       risk_level IN ('HIGH', 'CRITICAL') AS is_high_risk,
                       signal_breakdown::text, computed_at
                FROM account_scores WHERE account_id = $1 AND score_type = 'CHURN'
                ORDER BY computed_at DESC LIMIT 1
                """,
                account_id,
            )
        return _score(row) if row else None

    async def current_action(self, account_id: Any) -> dict[str, Any] | None:
        """Return the active Next Best Action."""
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, account_domain, action_type::text AS action_type, priority, rationale,
                       fatigue_score, intent_score, churn_probability, is_active, expires_at,
                       n.created_at, (
                           SELECT to_json(e)::text FROM (
                               SELECT event_type, reason, changed_to, actor, created_at
                               FROM nba_events
                               WHERE action_id = n.id AND event_type NOT IN ('SHOWN', 'EXPIRED')
                               ORDER BY created_at DESC LIMIT 1) e) AS response
                FROM next_best_actions n
                WHERE account_id = $1 AND is_active AND expires_at > NOW()
                ORDER BY n.created_at DESC LIMIT 1
                """,
                account_id,
            )
        return _decode(row, "response") if row else None

    async def evidence(self, account_id: Any, domain: str) -> dict[str, Any]:
        """Return how recent and how complete the data behind the scores is.

        A source counts as connected if it sent any event for the tenant in the
        last 90 days. A score based on one source looks the same as one based on
        four, so callers need to see the difference.
        """
        since = datetime.now(UTC) - _COVERAGE_WINDOW
        async with self._db.acquire() as conn:
            connected = [
                source
                for source, table in _SOURCES.items()
                if await conn.fetchval(
                    f"SELECT EXISTS (SELECT 1 FROM {table} WHERE occurred_at >= $1)",  # noqa: S608
                    since,
                )
            ]
            row = await conn.fetchrow(
                """
                SELECT (SELECT MAX(ingested_at) FROM (
                            SELECT ingested_at FROM v_account_signals WHERE account_domain = $2
                            UNION ALL
                            SELECT ingested_at FROM fct_outreach_touch WHERE account_id = $1) e
                       ) AS data_as_of,
                       COUNT(*) FILTER (WHERE is_active) AS members,
                       COUNT(*) FILTER (WHERE is_active AND last_signal_at >= $3) AS active_members
                FROM committee_members WHERE account_id = $1
                """,
                account_id,
                domain,
                since,
            )
        return {
            "data_as_of": row["data_as_of"],
            "signal_coverage": {
                "sources_connected": connected,
                "sources_missing": [s for s in _SOURCES if s not in connected],
                "members_known": row["members"],
                "members_with_activity": row["active_members"],
            },
        }

    async def timeline(self, account_id: Any, domain: str, limit: int) -> list[dict[str, Any]]:
        """Return recent contacts and responses, described by role."""
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT event_id AS id, touch_type AS event_type, channel, direction, sender_type,
                       is_probable_machine, occurred_at,
                       m.title AS member_title, m.seniority_level::text AS member_seniority
                FROM fct_outreach_touch t
                LEFT JOIN committee_members m ON m.id = t.member_id
                WHERE t.account_id = $1
                UNION ALL
                SELECT w.event_id, 'PAGE_VIEW_' || w.page_category, 'WEB', 'INBOUND', 'UNKNOWN',
                       FALSE, w.occurred_at, m.title, m.seniority_level::text
                FROM raw_web_pageviews w
                LEFT JOIN committee_members m
                       ON m.account_id = $1 AND m.email = w.contact_email
                WHERE w.account_domain = $2
                ORDER BY occurred_at DESC LIMIT $3
                """,
                account_id,
                domain,
                limit,
            )
        return [dict(r) for r in rows]

    async def committee(self, account_id: Any, domain: str) -> list[dict[str, Any]]:
        """Return engagement per committee role over the last 30 days."""
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT m.id AS member_id, m.title, m.seniority_level::text AS seniority,
                       m.role_weight,
                       COUNT(*) FILTER (WHERE s.source_system = 'EMAIL') AS email,
                       COUNT(*) FILTER (WHERE s.source_system = 'WEB') AS web,
                       COUNT(*) FILTER (WHERE s.source_system = 'WEBINAR') AS webinar,
                       COUNT(*) FILTER (WHERE s.source_system = 'CRM') AS crm
                FROM committee_members m
                LEFT JOIN v_account_signals s
                       ON s.account_domain = $2 AND s.contact_email = m.email
                      AND s.occurred_at >= NOW() - INTERVAL '30 days'
                WHERE m.account_id = $1 AND m.is_active
                GROUP BY m.id ORDER BY m.role_weight DESC, m.title NULLS LAST, m.id
                """,
                account_id,
                domain,
            )
        return [dict(r) for r in rows]


def _score(row: Any) -> dict[str, Any]:
    """Move what describes the certainty of a score out of the breakdown.

    Scores from before migration 0009 do not have it.
    """
    score = _decode(row, "signal_breakdown")
    breakdown = score["signal_breakdown"] or {}
    for key in ("evidence", "trained_on", "time_to_loss"):
        score[key] = breakdown.pop(key, None)
    return score
