"""Re-engagement Draft: one short email that a person edits, approves and sends.

The model sees only what the recipient already knows: meetings, replies and webinars.
Scores, opens, contact counts and deal data stay inside, so they cannot leak into a draft.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agents.brief import build_prompt, correction
from agents.citations import addresses, numbers_missing
from agents.evidence import REPLIES, Evidence, Item, role
from agents.proposals import Kind, MessageContent, Proposal
from agents.providers import ModelRequest
from agents.runs import Run, RunError
from storage.tenancy import TenantDatabase

WORKFLOW = "RE_ENGAGEMENT"
VERSION = "re-engagement-1"
MAX_WORDS = 130
NAME = "{first_name}"
_SHARED = {
    "MEETING_HELD": "Meeting held",
    "MEETING_BOOKED": "Meeting booked",
    "EMAIL_REPLIED": "Answered one of our emails",
    "SOCIAL_REPLIED": "Answered one of our messages",
    "WEBINAR_ATTENDED": "Attended our webinar",
}
#: What an email to a customer may not contain, whatever the evidence says
_NOT_ALLOWED = [
    (re.compile(pattern, re.IGNORECASE), problem)
    for pattern, problem in (
        (
            r"\b(fatigue|churn|score[ds]?|probability|algorithm|automated|harmoni|crm)\b"
            r"|\b(we|i) (noticed|saw|see) (that )?you\b|\byou (opened|clicked|visited)\b"
            r"|\btrack(ed|ing)?\b",
            "contains internal information or suggests that the person is watched",
        ),
        (
            r"\b(urgent|last chance|act now|final (reminder|notice)|limited time|asap"
            r"|before it('s| is) too late)\b",
            "puts pressure on the person",
        ),
        (
            r"\b(discount|guarantee[ds]?|free of charge|refund|special (offer|price))\b|[$€£%]",
            "makes a commercial promise",
        ),
        (r"\bas an? (ai|language model|assistant)\b", "speaks as a machine"),
    )
]

SYSTEM = f"""\
You draft one short email to a business contact who has not answered for a while. A \
salesperson will edit it and decide if it is sent.

You receive facts that the recipient already knows. Return:
- status: "ok", or "insufficient_evidence" if there is no fact to refer to.
- subject: at most 8 words, specific and calm.
- body: at most {MAX_WORDS} words. Begin with "Hello {NAME}," and end without a \
signature, because the salesperson adds it.
- evidence: ids of the facts that the email mentions.

Rules:
- Mention one or two facts, and nothing that is not in the facts. Do not invent topics, \
products, results or agreements.
- Ask one easy question. Offer the recipient a simple way to say "not now".
- Do not mention silence, missed answers, opens or clicks. No pressure, promises, prices \
or links.
- Plain and friendly, without marketing language.
"""

_REVIEW = """\
You check an email before a salesperson sees it. You receive the facts that may be used \
and the draft. Report a problem for each of these:
- a statement about the past, a product or an agreement that is not in the facts
- blame, pressure or guilt
- wording that suggests that the recipient is watched
- more than one question, or no question
Return an empty list if there is none. Do not report style preferences.
"""


class Draft(BaseModel):
    """What the model writes."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "insufficient_evidence"]
    subject: str
    body: str
    evidence: list[str] = Field(description="Ids of the facts that the email mentions")


class Problems(BaseModel):
    """What the second step found."""

    model_config = ConfigDict(extra="forbid")

    problems: list[str]


async def shared_history(
    db: TenantDatabase, account_id: str, member_id: str | None, now: datetime | None = None
) -> tuple[dict[str, str] | None, Evidence]:
    """Choose who to write to, and return what this person already knows.

    A person who opted out or whose address bounced is never chosen.
    """
    now = now or datetime.now(UTC)
    async with db.transaction() as conn:
        await conn.execute("SET TRANSACTION READ ONLY")
        person = await conn.fetchrow(
            """
            SELECT m.id::text, m.title, m.seniority_level::text AS seniority
            FROM committee_members m
            LEFT JOIN LATERAL (
                SELECT MAX(occurred_at) FILTER (WHERE touch_type = ANY($3::text[])) AS replied,
                       MAX(occurred_at) FILTER (WHERE touch_type = 'BOUNCED') AS bounced,
                       BOOL_OR(touch_type IN ('UNSUBSCRIBED', 'SPAM_REPORTED')) AS opted_out
                FROM fct_outreach_touch WHERE member_id = m.id) t ON TRUE
            WHERE m.account_id = $1::uuid AND m.is_active AND ($2::uuid IS NULL OR m.id = $2::uuid)
              AND NOT COALESCE(t.opted_out, FALSE)
              AND (t.bounced IS NULL OR t.replied > t.bounced)
            ORDER BY t.replied IS NULL, m.role_weight DESC, t.replied DESC, m.id LIMIT 1
            """,
            account_id,
            member_id,
            list(REPLIES),
        )
        if person is None:
            return None, Evidence(now.isoformat(), [], [])
        rows = await conn.fetch(
            """
            SELECT t.id::text, t.touch_type, t.occurred_at, t.member_id::text AS member_id,
                   m.title, m.seniority_level::text AS seniority
            FROM fct_outreach_touch t LEFT JOIN committee_members m ON m.id = t.member_id
            WHERE t.account_id = $1::uuid AND t.touch_type = ANY($2::text[])
              AND NOT t.is_probable_machine AND t.occurred_at <= $4
              AND t.occurred_at > $4::timestamptz - INTERVAL '1 year'
            ORDER BY t.member_id IS DISTINCT FROM $3::uuid, t.occurred_at DESC LIMIT 12
            """,
            account_id,
            list(_SHARED),
            person["id"],
            now,
        )
    items = []
    for number, row in enumerate(rows, 1):
        is_same = row["member_id"] == person["id"]
        who = (
            "the recipient" if is_same else f"a colleague ({role(row['title'], row['seniority'])})"
        )
        items.append(
            Item(
                f"E{number}",
                f"{_SHARED[row['touch_type']]}, {who}",
                row["occurred_at"].date().isoformat(),
                "fct_outreach_touch",
                [row["id"]],
            )
        )
    chosen = {"member_id": person["id"], "role": role(person["title"], person["seniority"])}
    return chosen, Evidence(now.isoformat(), items, [])


def check(draft: Draft, evidence: Evidence) -> list[str]:
    """Return what code can find wrong with a draft."""
    text = f"{draft.subject}\n{draft.body}"
    known = {i.id: i for i in evidence.items}
    problems = [f"The email {problem}" for pattern, problem in _NOT_ALLOWED if pattern.search(text)]
    if not draft.evidence or any(ref not in known for ref in draft.evidence):
        problems.append("The email must mention at least one of the facts, and cite only these")
    cited = [known[ref] for ref in draft.evidence if ref in known]
    if extra := numbers_missing(text, cited):
        problems.append(f"The email has numbers that are not in the facts: {', '.join(extra)}")
    if addresses(text):
        problems.append("The email contains an address or a link")
    if not draft.body.startswith(f"Hello {NAME},") or "{" in draft.body.replace(NAME, ""):
        problems.append(f'The email must begin with "Hello {NAME}," and have no other placeholder')
    if len(draft.body.split()) > MAX_WORDS or len(draft.subject) > 150:
        problems.append(f"The email is longer than {MAX_WORDS} words, or its subject is too long")
    return problems


async def write(run: Run, evidence: Evidence) -> dict[str, Any]:
    """Draft, check with code and with a second model step, and correct once.

    Raises:
        RunError: If the corrected draft still has a problem.
    """
    nothing = {"status": "insufficient_evidence", "subject": "", "body": "", "evidence": []}
    if not evidence.items:
        return nothing
    prompt = build_prompt(evidence)
    draft = Draft.model_validate(await run.ask("write", ModelRequest(SYSTEM, prompt), Draft))
    if draft.status != "ok":
        return nothing
    if problems := await _problems(run, "review", draft, evidence):
        again = ModelRequest(SYSTEM, correction(prompt, draft, problems))
        draft = Draft.model_validate(await run.ask("correct", again, Draft))
        if draft.status != "ok":
            return nothing
        if problems := await _problems(run, "review-again", draft, evidence):
            raise RunError("UNSUPPORTED", "The draft was refused: " + "; ".join(problems))
    return draft.model_dump(mode="json")


async def _problems(run: Run, step: str, draft: Draft, evidence: Evidence) -> list[str]:
    if problems := check(draft, evidence):
        return problems  # already certain, so the second step is not needed
    text = f"{build_prompt(evidence)}\n\nDraft:\n{draft.subject}\n\n{draft.body}"
    return list((await run.ask(step, ModelRequest(_REVIEW, text), Problems))["problems"])


async def execute(run: Run, db: TenantDatabase) -> dict[str, Any]:
    """Run the workflow. The result is a proposal, never a sent message."""

    async def _collect() -> dict[str, Any]:
        person, evidence = await shared_history(db, run.account_id, run.input.get("member_id"))
        return {**evidence.to_dict(), "person": person}

    found = await run.do("collect", _collect)
    if found["person"] is None:
        return {"status": "nobody_reachable"}
    output = await write(run, Evidence.from_dict(found))
    if output["status"] == "ok":
        content = MessageContent(**found["person"], subject=output["subject"], body=output["body"])
        run.proposals.append(Proposal(Kind.MESSAGE_DRAFT, content))
    # The text itself is only in the proposal, where edits and approvals are tracked
    return {
        "status": output["status"],
        "role": found["person"]["role"],
        "evidence": output["evidence"],
    }
