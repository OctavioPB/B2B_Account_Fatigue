"""Account Brief: what changed, why it matters and what is still open."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agents.citations import claim_problem, question_problem
from agents.evidence import Evidence, collect
from agents.providers import ModelRequest
from agents.runs import Run, RunError
from storage.tenancy import TenantDatabase

WORKFLOW = "ACCOUNT_BRIEF"
#: Change it with every change of the prompt, the schema or the evidence
VERSION = "brief-1"
_MAX_CLAIMS = 4
_MAX_QUESTIONS = 4

SYSTEM = """\
You write a one-page brief about a business account for a salesperson who has a meeting soon.

You receive a list of evidence. Each item has an id, a date and a fact. It is everything \
that is known. Titles, names and message content are left out on purpose.

Return:
- changes: what is different from before. At most 4 claims, the most important first.
- importance: what this means for the next conversation. At most 4 claims.
- questions: what the evidence cannot answer and the salesperson should find out. At most 4.
- status: "ok", or "insufficient_evidence" if the evidence does not show what is happening. \
In that case changes and importance can be empty, and questions say what is missing.

Rules for claims:
- One sentence in plain words, understandable without the evidence list. Put ids only in \
the evidence field.
- Cite every item that the claim depends on.
- Use only numbers and dates that are in the cited items. Do not calculate new ones.
- Say what happened, not why people did it. Their reasons are not in the evidence, so put \
possible reasons in questions.
- If items contradict each other, say so and cite both.
- An outreach pause is a decision of the company's own rules. Never suggest contacting the \
account during a pause.
"""


class Claim(BaseModel):
    """A statement with its evidence."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="One sentence")
    evidence: list[str] = Field(description="Ids of the items that support it, such as E3")


class Brief(BaseModel):
    """What the model returns."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "insufficient_evidence"]
    changes: list[Claim]
    importance: list[Claim]
    questions: list[str]


def build_prompt(evidence: Evidence) -> str:
    """Return the evidence as text for the model."""
    lines = [f"{i.id} | {i.at} | {i.text}" for i in evidence.items]
    missing = evidence.missing or ["Nothing known"]
    return "\n".join(
        [f"Today: {evidence.as_of[:10]}", "", "Evidence:", *lines, "", "Missing data:"]
        + [f"- {m}" for m in missing]
    )


def check(brief: Brief, evidence: Evidence) -> tuple[Brief, list[str]]:
    """Return the parts that can be shown, and what is wrong with the others."""
    problems: list[str] = []

    def _claims(claims: list[Claim]) -> list[Claim]:
        kept = []
        for claim in claims:
            if problem := claim_problem(claim.text, claim.evidence, evidence):
                problems.append(f'"{claim.text}" {problem}')
            else:
                kept.append(claim)
        return kept[:_MAX_CLAIMS]

    changes, importance = _claims(brief.changes), _claims(brief.importance)
    questions = []
    for question in brief.questions:
        if problem := question_problem(question, evidence):
            problems.append(f'"{question}" {problem}')
        else:
            questions.append(question)
    kept = Brief(
        status=brief.status,
        changes=changes,
        importance=importance,
        questions=questions[:_MAX_QUESTIONS],
    )
    return kept, problems


def without_model(evidence: Evidence) -> Brief:
    """Return the brief for an account with no recent contact. It needs no model."""
    return Brief(
        status="insufficient_evidence",
        changes=[],
        importance=[],
        questions=["Has anyone been in contact with this account outside the connected systems?"],
    )


async def write(run: Run, evidence: Evidence) -> dict[str, Any]:
    """Write and check a brief. One correction is allowed.

    Raises:
        RunError: If no claim is supported after the correction.
    """
    if not evidence.is_enough:
        return {**without_model(evidence).model_dump(), "removed": 0}
    prompt = build_prompt(evidence)
    draft = Brief.model_validate(await run.ask("write", ModelRequest(SYSTEM, prompt), Brief))
    brief, problems = check(draft, evidence)
    if problems:
        correction = (
            f"{prompt}\n\nYour earlier answer:\n{json.dumps(draft.model_dump())}\n\n"
            "These parts were refused:\n- " + "\n- ".join(problems) + "\n\n"
            "Return the whole brief again. Correct these parts or leave them out."
        )
        second = await run.ask("correct", ModelRequest(SYSTEM, correction), Brief)
        brief, problems = check(Brief.model_validate(second), evidence)
    if brief.status == "ok" and not brief.changes:
        raise RunError("UNSUPPORTED", "The claims were not supported by the evidence")
    return {**brief.model_dump(), "removed": len(problems)}


async def execute(run: Run, db: TenantDatabase) -> dict[str, Any]:
    """Run the workflow. A step that finished before a restart is not repeated."""

    async def _collect() -> dict[str, Any]:
        return (await collect(db, run.account_id)).to_dict()

    evidence = Evidence.from_dict(await run.do("collect", _collect))
    return await write(run, evidence)
