"""Deal Review: competing explanations for a deal at risk, and an agenda for the meeting."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agents.brief import build_prompt, correction
from agents.citations import Claim, question_problem, supported
from agents.evidence import Evidence, collect
from agents.proposals import Kind, Proposal, TaskContent
from agents.providers import ModelRequest
from agents.runs import Run, RunError
from storage.tenancy import TenantDatabase

WORKFLOW = "DEAL_REVIEW"
VERSION = "deal-review-1"
_MIN_EXPLANATIONS = 2


class Cause(str, Enum):
    """A fixed list, so that conclusions of people and models can be compared."""

    TOO_MANY_CONTACTS = "TOO_MANY_CONTACTS"
    SPONSOR_SILENT = "SPONSOR_SILENT"
    OPT_OUT = "OPT_OUT"
    DEAL_DELAYED = "DEAL_DELAYED"
    FEW_CONTACTS_KNOWN = "FEW_CONTACTS_KNOWN"
    LOW_INTEREST = "LOW_INTEREST"
    NO_REAL_PROBLEM = "NO_REAL_PROBLEM"
    OTHER = "OTHER"


SYSTEM = """\
You prepare a review of a deal that may be lost. Colleagues will discuss it and decide.

You receive a list of evidence. Each item has an id, a date and a fact. It is everything \
that is known. Titles, names and message content are left out on purpose.

Return:
- status: "ok", or "insufficient_evidence" if the evidence cannot support two different \
explanations. In that case explanations can be empty.
- explanations: 2 to 4 different explanations of the situation, each with another cause.
  - cause: the value from the list that fits best.
  - statement: one sentence. It can be a possible reason, so write "may" where it is one.
  - evidence_for and evidence_against: claims from the evidence. Look seriously for \
evidence against. Leave it empty only if there is none.
  - settled_by: one question whose answer would show if this explanation is right.
- most_likely: the cause of the explanation with the strongest evidence, or "UNCLEAR" if \
two are equally strong or the evidence contradicts itself.
- missing: questions about facts that nobody recorded. At most 4.
- agenda: 3 to 6 questions for the meeting, the most important first.

Causes:
- TOO_MANY_CONTACTS: contact increased or is high while replies fell or fatigue is high.
- SPONSOR_SILENT: the senior person stopped answering while others may still answer.
- OPT_OUT: someone unsubscribed or reported spam.
- DEAL_DELAYED: the close date passed or the deal does not move.
- FEW_CONTACTS_KNOWN: the deal depends on one or two people.
- LOW_INTEREST: little activity from the account without a lot of contact.
- NO_REAL_PROBLEM: the account still answers and the risk may be wrong.
- OTHER: none of these.

Rules for claims and statements:
- One sentence in plain words. Put ids only in the evidence field.
- Claims cite every item that they depend on and use only numbers and dates from these \
items. Do not calculate new ones.
- Never suggest contacting the account during an outreach pause.
"""


class Explanation(BaseModel):
    """One possible reason, with both sides."""

    model_config = ConfigDict(extra="forbid")

    cause: Cause
    statement: str
    evidence_for: list[Claim]
    evidence_against: list[Claim]
    settled_by: str


class Review(BaseModel):
    """What the model returns."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "insufficient_evidence"]
    explanations: list[Explanation]
    most_likely: Cause | Literal["UNCLEAR"] = Field(description="A cause from the explanations")
    missing: list[str]
    agenda: list[str]


def check(review: Review, evidence: Evidence) -> tuple[Review, list[str]]:
    """Return the parts that can be shown, and what is wrong with the others."""
    problems: list[str] = []
    kept: list[Explanation] = []

    def _questions(texts: list[str], most: int) -> list[str]:
        good = []
        for text in texts:
            if problem := question_problem(text, evidence):
                problems.append(f'"{text}" {problem}')
            else:
                good.append(text)
        return good[:most]

    for item in review.explanations[:4]:
        # A statement can name a reason, but not bring in facts
        wrong = question_problem(item.statement.rstrip(".") + "?", evidence)
        support = supported(item.evidence_for, evidence, problems)
        against = supported(item.evidence_against, evidence, problems)
        settled = _questions([item.settled_by], 1)
        if wrong:
            problems.append(f'"{item.statement}" {wrong}')
        elif item.cause in {k.cause for k in kept}:
            problems.append(f"Two explanations have the cause {item.cause.value}")
        elif not support:
            problems.append(f"The explanation {item.cause.value} has no valid evidence for it")
        elif settled:
            changes = {"evidence_for": support, "evidence_against": against}
            kept.append(item.model_copy(update=changes))
    likely = review.most_likely
    if likely != "UNCLEAR" and likely not in {k.cause for k in kept}:
        problems.append("most_likely is not the cause of a valid explanation")
        likely = "UNCLEAR"
    if review.status == "ok" and len(kept) < _MIN_EXPLANATIONS:
        problems.append(f"There must be at least {_MIN_EXPLANATIONS} valid explanations")
    result = Review(
        status=review.status,
        explanations=kept,
        most_likely=likely,
        missing=_questions(review.missing, 4),
        agenda=_questions(review.agenda, 6),
    )
    return result, problems


async def write(run: Run, evidence: Evidence) -> dict[str, Any]:
    """Write and check a review. One correction is allowed.

    Raises:
        RunError: If fewer than two explanations are supported after the correction.
    """
    if not evidence.is_enough:
        nothing = Review(
            status="insufficient_evidence",
            explanations=[],
            most_likely="UNCLEAR",
            missing=["Who has been in contact with this account outside the connected systems?"],
            agenda=[],
        )
        return nothing.model_dump(mode="json")
    prompt = build_prompt(evidence)
    draft = Review.model_validate(await run.ask("write", ModelRequest(SYSTEM, prompt), Review))
    review, problems = check(draft, evidence)
    if problems:
        again = ModelRequest(SYSTEM, correction(prompt, draft, problems))
        review, _ = check(Review.model_validate(await run.ask("correct", again, Review)), evidence)
    if review.status == "ok" and len(review.explanations) < _MIN_EXPLANATIONS:
        raise RunError("UNSUPPORTED", "Fewer than two explanations were supported")
    return review.model_dump(mode="json")


async def execute(run: Run, db: TenantDatabase) -> dict[str, Any]:
    """Run the workflow, and propose a task with the agenda."""

    async def _collect() -> dict[str, Any]:
        return (await collect(db, run.account_id)).to_dict()

    evidence = Evidence.from_dict(await run.do("collect", _collect))
    review = await write(run, evidence)
    if review["agenda"]:
        content = TaskContent(title="Deal review", items=review["agenda"])
        run.proposals.append(Proposal(Kind.CRM_TASK, content))
    return review
