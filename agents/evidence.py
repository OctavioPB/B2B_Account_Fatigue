"""Reads one account's evidence for a model. Read-only, and limited to one tenant.

Text that outsiders can write, such as job titles, company names, deal stages and page
titles, never leaves this module. Code turns it into values from a fixed list, so an
instruction hidden in a CRM field cannot reach a model.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from storage.tenancy import TenantDatabase

PERIOD = timedelta(days=30)
_LATEST_EVENTS = 40

_SENIORITY = {
    "C_SUITE": "executive",
    "VP": "vice president",
    "DIRECTOR": "director",
    "MANAGER": "manager",
    "IC": "contributor",
}
_DEPARTMENTS = [
    (re.compile(pattern), name)
    for pattern, name in (
        (r"\b(cfo|financ\w*|accounting|controller)\b", "finance"),
        (r"\b(cto|cio|ciso|it|engineer\w*|technology|security|software|data)\b", "technology"),
        (r"\b(procurement|purchasing|sourcing)\b", "procurement"),
        (r"\b(legal|counsel|compliance)\b", "legal"),
        (r"\b(cmo|marketing|brand)\b", "marketing"),
        (r"\b(cro|sales|revenue|revops)\b", "sales"),
        (r"\b(coo|operations|supply)\b", "operations"),
        (r"\b(chro|hr|people|talent|human resources)\b", "people"),
        (r"\bproduct\b", "product"),
    )
]
_EVENTS = {
    "EMAIL_SENT": "email sent",
    "EMAIL_OPENED": "email opened",
    "EMAIL_CLICKED": "email link clicked",
    "EMAIL_REPLIED": "email reply received",
    "BOUNCED": "email bounced",
    "UNSUBSCRIBED": "unsubscribed",
    "SPAM_REPORTED": "reported spam",
    "CALL": "call",
    "MEETING_BOOKED": "meeting booked",
    "MEETING_HELD": "meeting held",
    "SOCIAL_SENT": "social message sent",
    "SOCIAL_REPLIED": "social message answered",
    "WEBINAR_INVITED": "webinar invitation sent",
    "WEBINAR_REGISTERED": "webinar registration",
    "WEBINAR_ATTENDED": "webinar attended",
}
_SENDERS = {"HUMAN": " by a person", "AUTOMATION": " by an automation", "AGENT": " by an agent"}
#: Opens are not here, because mail programs open messages by themselves
REPLIES = ("EMAIL_REPLIED", "SOCIAL_REPLIED", "MEETING_BOOKED", "MEETING_HELD")
_RESPONSES = {
    "ACCEPTED": "accepted",
    "CHANGED": "changed to another action",
    "REJECTED": "rejected",
}
_SOURCES = {
    "email": "raw_email_engagements",
    "web": "raw_web_pageviews",
    "webinar": "raw_webinar_attendances",
}


@dataclass(frozen=True, slots=True)
class Item:
    """One fact that a claim can cite."""

    id: str
    text: str
    at: str
    source: str
    source_ids: list[str]


@dataclass(frozen=True, slots=True)
class Evidence:
    """What is known about an account at one moment."""

    as_of: str
    items: list[Item]
    missing: list[str]

    def to_dict(self) -> dict[str, Any]:
        """Return a form that can be stored as JSON."""
        return asdict(self)

    @staticmethod
    def from_dict(data: dict[str, Any]) -> Evidence:
        """Read the stored form."""
        return Evidence(data["as_of"], [Item(**i) for i in data["items"]], data["missing"])

    @property
    def is_enough(self) -> bool:
        """Whether there is anything to say about the last 60 days."""
        return any(i.source == "fct_outreach_touch" for i in self.items)


def department(title: str | None) -> str | None:
    """Return the department in a job title, or None."""
    lower = (title or "").lower()
    return next((name for pattern, name in _DEPARTMENTS if pattern.search(lower)), None)


def role(title: str | None, seniority: str | None) -> str:
    """Describe a person by fixed words, never by the title itself."""
    level = _SENIORITY.get(seniority or "", "person")
    group = department(title)
    return f"{group} {level}" if group else level


def _label(code: str) -> str:
    return code.replace("_", " ").lower()


class _Collector:
    def __init__(self) -> None:
        self.items: list[Item] = []
        self.missing: list[str] = []

    def add(self, text: str, at: datetime, source: str, ids: list[str]) -> None:
        self.items.append(Item(f"E{len(self.items) + 1}", text, at.date().isoformat(), source, ids))


async def collect(db: TenantDatabase, account_id: str, now: datetime | None = None) -> Evidence:
    """Read scores, pauses, recommendations, deals, the committee and recent contacts."""
    now = now or datetime.now(UTC)
    found = _Collector()
    async with db.transaction() as conn:
        await conn.execute("SET TRANSACTION READ ONLY")
        await _scores(conn, found, account_id, now)
        await _actions(conn, found, account_id, now)
        await _deals(conn, found, account_id, now)
        await _committee(conn, found, account_id, now)
        await _contacts(conn, found, account_id, now)
        for name, table in _SOURCES.items():
            if not await conn.fetchval(f"SELECT EXISTS (SELECT 1 FROM {table})"):  # noqa: S608
                found.missing.append(f"No {name} source is connected")
    return Evidence(now.isoformat(), found.items, found.missing)


async def _scores(conn: Any, found: _Collector, account_id: str, now: datetime) -> None:
    rows = await conn.fetch(
        """
        SELECT * FROM (
            SELECT DISTINCT ON (kind, period) * FROM (
                SELECT 'fatigue' AS kind, id::text, score::float8 AS score,
                       severity::text AS level, computed_at,
                       computed_at <= $2::timestamptz - INTERVAL '14 days' AS period
                FROM account_fatigue_scores WHERE account_id = $1::uuid AND computed_at <= $2
                UNION ALL
                SELECT lower(score_type::text), id::text, score::float8, risk_level::text,
                       computed_at, computed_at <= $2::timestamptz - INTERVAL '14 days'
                FROM account_scores WHERE account_id = $1::uuid AND computed_at <= $2) s
            ORDER BY kind, period, computed_at DESC) latest
        ORDER BY kind, computed_at DESC
        """,
        account_id,
        now,
    )
    names = {
        "fatigue": "Fatigue score",
        "intent": "Intent score",
        "churn": "Estimated probability of losing the account",
    }
    current = {row["kind"] for row in rows if not row["period"]}
    for row in rows:
        if row["kind"] not in names:
            continue
        value = f"{row['score']:.0%}" if row["kind"] == "churn" else f"{row['score']:.0f} of 100"
        level = f" ({_label(row['level'])})" if row["level"] else ""
        when = "Earlier: " if row["period"] else ""
        source = "account_fatigue_scores" if row["kind"] == "fatigue" else "account_scores"
        found.add(
            f"{when}{names[row['kind']]} {value}{level}", row["computed_at"], source, [row["id"]]
        )
    found.missing += [f"{name} is not computed" for k, name in names.items() if k not in current]

    pause = await conn.fetchrow(
        """
        SELECT id::text, created_at, expires_at FROM account_cooldowns
        WHERE entity_type = 'account' AND entity_id = $1::uuid AND cleared_at IS NULL
          AND expires_at > $2 ORDER BY expires_at DESC LIMIT 1
        """,
        account_id,
        now,
    )
    if pause:
        found.add(
            f"Outreach is paused until {pause['expires_at'].date()}",
            pause["created_at"],
            "account_cooldowns",
            [pause["id"]],
        )


async def _actions(conn: Any, found: _Collector, account_id: str, now: datetime) -> None:
    rows = await conn.fetch(
        """
        SELECT n.id::text, n.action_type::text AS action_type, n.created_at,
               n.is_active AND n.expires_at > $2 AS is_current, e.event_type, e.reason,
               o.replied
        FROM next_best_actions n
        LEFT JOIN LATERAL (SELECT event_type, reason FROM nba_events
                           WHERE action_id = n.id
                             AND event_type IN ('ACCEPTED', 'CHANGED', 'REJECTED')
                           ORDER BY created_at DESC LIMIT 1) e ON TRUE
        LEFT JOIN account_outcomes o ON o.action_id = n.id AND o.horizon_days = 30
        WHERE n.account_id = $1::uuid AND n.created_at <= $2
        ORDER BY n.created_at DESC LIMIT 5
        """,
        account_id,
        now,
    )
    for row in rows:
        when = "Current" if row["is_current"] else "Past"
        answer = _RESPONSES.get(row["event_type"], "not answered yet")
        reason = f" ({_label(row['reason'])})" if row["reason"] else ""
        text = f"{when} recommendation: {_label(row['action_type'])}, {answer}{reason}"
        if row["replied"] is not None:
            text += ". The account replied" if row["replied"] else ". No reply"
            text += " within 30 days"
        found.add(text, row["created_at"], "next_best_actions", [row["id"]])


async def _deals(conn: Any, found: _Collector, account_id: str, now: datetime) -> None:
    rows = await conn.fetch(
        """
        SELECT c.*, h.ids, h.stages, h.stage_since
        FROM v_current_deals c
        CROSS JOIN LATERAL (
            SELECT array_agg(d.id::text) AS ids, COUNT(DISTINCT d.stage) AS stages,
                   MIN(d.occurred_at) FILTER (WHERE d.stage = c.stage) AS stage_since
            FROM deals d
            WHERE d.crm_source = c.crm_source AND d.external_id = c.external_id) h
        WHERE c.account_id = $1::uuid ORDER BY c.occurred_at DESC LIMIT 5
        """,
        account_id,
    )
    if not rows:
        found.missing.append("No deal is known")
    for row in rows:
        parts = [f"Deal {row['result'].lower()}"]
        if row["amount_usd"] is not None:
            parts.append(f"amount {row['amount_usd']:,.0f} USD")
        if row["close_date"] is not None:
            late = row["result"] == "OPEN" and row["close_date"] < now.date()
            parts.append(f"close date {row['close_date']}" + (", which has passed" if late else ""))
        if row["result"] == "OPEN" and row["stage_since"] is not None:
            parts.append(f"in its current stage since {row['stage_since'].date()}")
        found.add(", ".join(parts), row["occurred_at"], "deals", row["ids"])


async def _committee(conn: Any, found: _Collector, account_id: str, now: datetime) -> None:
    rows = await conn.fetch(
        """
        SELECT m.id::text, m.title, m.seniority_level::text AS seniority,
               MAX(t.occurred_at) FILTER (WHERE t.touch_type = ANY($3)) AS last_response
        FROM committee_members m
        LEFT JOIN fct_outreach_touch t ON t.member_id = m.id AND t.occurred_at <= $2
        WHERE m.account_id = $1::uuid AND m.is_active
        GROUP BY m.id ORDER BY m.role_weight DESC, m.id LIMIT 200
        """,
        account_id,
        now,
        list(REPLIES),
    )
    if not rows:
        found.missing.append("No committee member is known")
    people: dict[str, list[Any]] = {}
    for row in rows:
        people.setdefault(role(row["title"], row["seniority"]), []).append(row)
    for name, members in people.items():
        active = sum(
            bool(m["last_response"] and m["last_response"] > now - PERIOD) for m in members
        )
        found.add(
            f"Committee, {name}: {len(members)} known, {active} replied or met in the last 30 days",
            now,
            "committee_members",
            [m["id"] for m in members],
        )


async def _contacts(conn: Any, found: _Collector, account_id: str, now: datetime) -> None:
    rows = await conn.fetch(
        """
        SELECT t.id::text, t.touch_type, t.direction, t.sender_type, t.occurred_at,
               m.title, m.seniority_level::text AS seniority
        FROM fct_outreach_touch t LEFT JOIN committee_members m ON m.id = t.member_id
        WHERE t.account_id = $1::uuid AND NOT t.is_probable_machine
          AND t.occurred_at > $2::timestamptz - INTERVAL '60 days' AND t.occurred_at <= $2
        ORDER BY t.occurred_at DESC LIMIT 5000
        """,
        account_id,
        now,
    )
    if not rows:
        found.missing.append("No contact in the last 60 days")
        return
    sent = {r["touch_type"] for r in rows if r["direction"] == "OUTBOUND"}
    for kinds_counted, name in ((sent, "Contacts sent"), (REPLIES, "Replies and meetings")):
        for label, start, end in (
            ("in the last 30 days", now - PERIOD, now),
            ("in the 30 days before", now - 2 * PERIOD, now - PERIOD),
        ):
            ids = [
                r["id"]
                for r in rows
                if r["touch_type"] in kinds_counted and start < r["occurred_at"] <= end
            ]
            found.add(f"{name} {label}: {len(ids)}", end, "fct_outreach_touch", ids[:200])

    # One line per day, kind and role
    groups: dict[tuple[Any, ...], list[str]] = {}
    moments: dict[tuple[Any, ...], datetime] = {}
    for row in rows:
        what = _EVENTS.get(row["touch_type"], "other activity")
        by = _SENDERS.get(row["sender_type"], "")
        key = (row["occurred_at"].date(), what + by, role(row["title"], row["seniority"]))
        groups.setdefault(key, []).append(row["id"])
        moments.setdefault(key, row["occurred_at"])
    kinds: Counter[str] = Counter()
    for key, ids in groups.items():
        _, what, who = key
        # Responses are rarer than sent emails, so each kind has its own share of the list
        if kinds[what] >= 8 or sum(kinds.values()) >= _LATEST_EVENTS:
            continue
        kinds[what] += 1
        count = f" ({len(ids)} times)" if len(ids) > 1 else ""
        found.add(f"{what.capitalize()}, {who}{count}", moments[key], "fct_outreach_touch", ids)
