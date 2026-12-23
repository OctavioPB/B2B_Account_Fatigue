"""Committee Coverage: who is missing, silent or no longer reachable.

Rules find this exactly, so there is no model, no cost and no invented person.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from agents.evidence import REPLIES, Evidence, Item, role
from agents.proposals import CommitteeContent, Kind, Proposal
from agents.runs import Run
from storage.tenancy import TenantDatabase

WORKFLOW = "COMMITTEE_COVERAGE"
VERSION = "coverage-1"
_SILENT = timedelta(days=60)
_SENIOR = ("C_SUITE", "VP")
#: Departments that usually decide about a purchase. Without one, a late veto is a surprise
_EXPECTED = ("finance", "technology", "procurement")


async def find(
    db: TenantDatabase, account_id: str, now: datetime | None = None
) -> tuple[dict[str, Any], list[Proposal], Evidence]:
    """Return the findings, the proposed changes and their evidence."""
    now = now or datetime.now(UTC)
    async with db.transaction() as conn:
        await conn.execute("SET TRANSACTION READ ONLY")
        rows = await conn.fetch(
            """
            SELECT m.id::text, m.title, m.seniority_level::text AS seniority, m.is_active,
                   m.updated_at, s.sent, r.last_reply, r.reply_ids, b.last_bounce, b.bounce_ids,
                   d.deactivated_at
            FROM committee_members m
            LEFT JOIN LATERAL (
                SELECT COUNT(*) AS sent FROM fct_outreach_touch
                WHERE member_id = m.id AND direction = 'OUTBOUND'
                  AND occurred_at > $2::timestamptz - $3::interval) s ON TRUE
            LEFT JOIN LATERAL (
                SELECT MAX(occurred_at) AS last_reply,
                       (array_agg(id::text ORDER BY occurred_at DESC))[1:5] AS reply_ids
                FROM fct_outreach_touch
                WHERE member_id = m.id AND touch_type = ANY($4::text[])) r ON TRUE
            LEFT JOIN LATERAL (
                SELECT MAX(occurred_at) AS last_bounce,
                       (array_agg(id::text ORDER BY occurred_at DESC))[1:5] AS bounce_ids
                FROM fct_outreach_touch
                WHERE member_id = m.id AND touch_type = 'BOUNCED') b ON TRUE
            LEFT JOIN LATERAL (
                SELECT MAX(a.created_at) AS deactivated_at
                FROM agent_proposals p JOIN agent_approvals a ON a.proposal_id = p.id
                WHERE p.kind = 'COMMITTEE_UPDATE' AND p.state = 'done'
                  AND p.content ->> 'member_id' = m.id::text
                  AND p.content ->> 'change' = 'DEACTIVATE') d ON TRUE
            WHERE m.account_id = $1::uuid ORDER BY m.role_weight DESC, m.id LIMIT 500
            """,
            account_id,
            now,
            _SILENT,
            list(REPLIES),
        )
    items: list[Item] = []
    proposals: list[Proposal] = []
    silent: list[dict[str, Any]] = []
    unreachable: list[dict[str, Any]] = []

    def _add(text: str, at: datetime, source: str, ids: list[str]) -> str:
        items.append(Item(f"E{len(items) + 1}", text, at.date().isoformat(), source, ids))
        return items[-1].id

    known = {role(r["title"], r["seniority"]) for r in rows if r["is_active"]}
    for row in rows:
        who = role(row["title"], row["seniority"])
        # A reply after the bounce shows that the person can be reached
        bounced = row["last_bounce"] and (
            row["last_reply"] is None or row["last_reply"] < row["last_bounce"]
        )
        if row["is_active"] and bounced:
            text = f"Email bounced, {who}, and nothing was received later"
            ref = _add(text, row["last_bounce"], "fct_outreach_touch", row["bounce_ids"])
            unreachable.append({"role": who, "member_id": row["id"], "evidence": [ref]})
            content = CommitteeContent(
                member_id=row["id"],
                role=who,
                change="DEACTIVATE",
                reason="BOUNCED",
                evidence=[ref],
            )
            proposals.append(Proposal(Kind.COMMITTEE_UPDATE, content))
        elif not row["is_active"] and row["deactivated_at"] and row["last_reply"]:
            if row["last_reply"] > row["deactivated_at"]:
                text = f"Reply received from a deactivated person, {who}"
                ref = _add(text, row["last_reply"], "fct_outreach_touch", row["reply_ids"])
                content = CommitteeContent(
                    member_id=row["id"],
                    role=who,
                    change="REACTIVATE",
                    reason="REPLIED",
                    evidence=[ref],
                )
                proposals.append(Proposal(Kind.COMMITTEE_UPDATE, content))
        elif row["is_active"] and row["seniority"] in _SENIOR and row["sent"]:
            last = row["last_reply"]
            if last is None or last < now - _SILENT:
                since = f"last reply on {last.date()}" if last else "no reply was ever recorded"
                text = f"{who.capitalize()}: {row['sent']} contacts in 60 days, {since}"
                ref = _add(text, last or now, "fct_outreach_touch", row["reply_ids"] or [])
                silent.append({"role": who, "member_id": row["id"], "evidence": [ref]})
    output = {
        "status": "ok" if rows else "insufficient_evidence",
        "known": sum(r["is_active"] for r in rows),
        "missing_departments": [d for d in _EXPECTED if not any(d in k for k in known)],
        "has_senior": any(r["is_active"] and r["seniority"] in _SENIOR for r in rows),
        "silent": silent,
        "unreachable": unreachable,
    }
    return output, proposals, Evidence(now.isoformat(), items, [])


async def execute(run: Run, db: TenantDatabase) -> dict[str, Any]:
    """Run the workflow."""

    async def _collect() -> dict[str, Any]:
        output, proposals, evidence = await find(db, run.account_id)
        changes = [p.content.model_dump(mode="json") for p in proposals]
        return {**evidence.to_dict(), "output": output, "changes": changes}

    found = await run.do("collect", _collect)
    run.proposals += [
        Proposal(Kind.COMMITTEE_UPDATE, CommitteeContent.model_validate(c))
        for c in found["changes"]
    ]
    return dict(found["output"])
