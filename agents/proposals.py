"""What agents can propose, and the fingerprint that ties an approval to exact content.

This module only describes proposals. orchestrator/approvals.py decides and executes.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agents.citations import Claim


class Kind(str, Enum):
    """A kind of proposal. Each one has its own autonomy level."""

    CRM_TASK = "CRM_TASK"
    COMMITTEE_UPDATE = "COMMITTEE_UPDATE"
    MESSAGE_DRAFT = "MESSAGE_DRAFT"
    CONTENT_KIT = "CONTENT_KIT"
    DATA_FIX = "DATA_FIX"
    PLAYBOOK_CHANGE = "PLAYBOOK_CHANGE"


#: Level 2 only for a task in the CRM: it is internal and can be deleted.
#: Level 3, contact without approval, does not exist (ADR 0014)
MAX_LEVEL = {kind: 2 if kind == Kind.CRM_TASK else 1 for kind in Kind}

_Line = Annotated[str, Field(min_length=1, max_length=300)]


class _Content(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskContent(_Content):
    """A task for the owner of the company in the CRM."""

    title: str = Field(min_length=1, max_length=120)
    items: list[_Line] = Field(min_length=1, max_length=10)


class CommitteeContent(_Content):
    """A change of one known person."""

    member_id: str
    role: str
    change: Literal["DEACTIVATE", "REACTIVATE"]
    reason: Literal["BOUNCED", "REPLIED"]
    evidence: list[str]


class MessageContent(_Content):
    """An email that a person sends."""

    member_id: str
    role: str
    subject: str = Field(min_length=1, max_length=150)
    body: str = Field(min_length=1, max_length=2000)


class KitClaim(Claim):
    """A statement from approved content."""

    text: _Line


class Piece(_Content):
    """The part for one role."""

    role: str = Field(min_length=1, max_length=60)
    points: list[KitClaim] = Field(min_length=1, max_length=4)


class KitContent(_Content):
    """One summary for everyone and a short piece per role."""

    summary: list[KitClaim] = Field(min_length=1, max_length=5)
    pieces: list[Piece] = Field(max_length=6)


class FixContent(_Content):
    """A correction of the data."""

    fix: Literal["IMPORT_AGAIN"]
    object_types: list[str] = Field(min_length=1)


class PlaybookContent(_Content):
    """One setting of the playbook, and what it would have changed in past decisions."""

    base_version: int
    path: str
    before: float
    after: float
    decisions: int
    rejected_avoided: int
    accepted_lost: int
    evidence: list[str]


CONTENT: dict[Kind, type[_Content]] = {
    Kind.CRM_TASK: TaskContent,
    Kind.COMMITTEE_UPDATE: CommitteeContent,
    Kind.MESSAGE_DRAFT: MessageContent,
    Kind.CONTENT_KIT: KitContent,
    Kind.DATA_FIX: FixContent,
    Kind.PLAYBOOK_CHANGE: PlaybookContent,
}
#: What a person can change before the approval. Never who or what it is about
EDITABLE: dict[Kind, frozenset[str]] = {
    Kind.CRM_TASK: frozenset({"title", "items"}),
    Kind.COMMITTEE_UPDATE: frozenset(),
    Kind.MESSAGE_DRAFT: frozenset({"subject", "body"}),
    Kind.CONTENT_KIT: frozenset({"summary", "pieces"}),
    Kind.DATA_FIX: frozenset(),
    Kind.PLAYBOOK_CHANGE: frozenset(),
}


@dataclass(frozen=True, slots=True)
class Proposal:
    """Something that needs a decision by a person."""

    kind: Kind
    content: _Content


def content_hash(proposal_id: str, kind: str, content: dict[str, Any]) -> str:
    """Return the fingerprint of a proposal. Any change gives another one."""
    text = json.dumps([proposal_id, kind, content], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()
