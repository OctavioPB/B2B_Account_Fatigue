"""Decides about what agents propose, and carries it out (ADR 0014).

Agents only store proposals. Nothing here runs without an approval of the exact content:
the approval holds a fingerprint, and any later change makes it void.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError

from agents.proposals import CONTENT, EDITABLE, MAX_LEVEL, Kind, content_hash
from governor.rules import Channel, Decision, Purpose
from governor.service import Caller, ContactRequest, Governor
from orchestrator.decision_log import REJECTION_REASONS
from scoring.playbook import (
    PlaybookConflictError,
    load_playbook,
    save_playbook,
    with_setting,
)
from storage.tenancy import TenantDatabase

#: Enough time to open the email program and send
SEND_TIME = timedelta(hours=2)
_AUTOMATIC = "harmoni (level 2)"


class ApprovalError(RuntimeError):
    """The decision is not possible. The message is shown to the person."""


class UnknownProposalError(ApprovalError):
    """There is no such proposal in this tenant."""


class BlockedByGovernorError(ApprovalError):
    """The contact is not allowed now."""

    def __init__(self, reason: str, retry_at: datetime | None) -> None:
        super().__init__(reason)
        self.retry_at = retry_at


@dataclass(frozen=True, slots=True)
class Person:
    """Who decides."""

    user_id: str
    actor: str


_SELECT = """
    SELECT p.id::text, p.run_id::text, p.account_id::text, p.kind, p.content::text AS content,
           p.version, p.content_hash, p.edited_by, p.result::text AS result, p.created_at,
           p.expires_at, a.domain AS account_domain, r.workflow, r.action_id::text,
           CASE WHEN p.state = 'waiting_approval' AND p.expires_at <= NOW() THEN 'expired'
                ELSE p.state END AS state
    FROM agent_proposals p JOIN agent_runs r ON r.id = p.run_id
    LEFT JOIN accounts a ON a.id = p.account_id
"""


def _parsed(row: Any) -> dict[str, Any]:
    return {**row, "content": json.loads(row["content"]), "result": json.loads(row["result"])}


async def _open(conn: Any, proposal_id: str, states: tuple[str, ...]) -> dict[str, Any]:
    """Lock a proposal and check that it is in one of the states and unchanged."""
    row = await conn.fetchrow(f"{_SELECT} WHERE p.id = $1::uuid FOR UPDATE OF p", proposal_id)
    if row is None:
        raise UnknownProposalError("Proposal not found")
    if row["state"] not in states:
        raise ApprovalError(f"This proposal is already {row['state'].replace('_', ' ')}")
    proposal = _parsed(row)
    found = content_hash(proposal["id"], proposal["kind"], proposal["content"])
    if found != proposal["content_hash"]:
        raise ApprovalError("The stored content does not match its fingerprint")
    return proposal


async def inbox(conn: Any, only_waiting: bool = True) -> list[dict[str, Any]]:
    """Return proposals with the evidence behind them, oldest first if they wait."""
    where = (
        "p.state IN ('waiting_approval', 'approved') AND "
        "(p.state = 'approved' OR p.expires_at > NOW()) ORDER BY p.created_at"
        if only_waiting
        else "TRUE ORDER BY p.created_at DESC"
    )
    rows = await conn.fetch(
        f"""
        SELECT q.*, s.output::text AS evidence, r.output::text AS run_output,
               d.decision, d.reason, d.actor AS decided_by, d.created_at AS decided_at
        FROM ({_SELECT} WHERE {where} LIMIT 200) q
        JOIN agent_runs r ON r.id = q.run_id::uuid
        LEFT JOIN agent_steps s ON s.run_id = r.id AND s.name = 'collect' AND s.state = 'done'
        LEFT JOIN LATERAL (SELECT * FROM agent_approvals WHERE proposal_id = q.id::uuid
                           ORDER BY created_at DESC LIMIT 1) d ON TRUE
        ORDER BY q.created_at {"" if only_waiting else "DESC"}
        """  # noqa: S608 - only fixed text
    )
    result = []
    for row in rows:
        proposal = _parsed(row)
        evidence = json.loads(proposal.pop("evidence") or "{}").get("items", [])
        output = json.loads(proposal.pop("run_output") or "{}")
        # A draft and a committee update rest on only some of the facts
        cited = proposal["content"].get("evidence") or output.get("evidence")
        proposal["evidence"] = [e for e in evidence if not cited or e["id"] in cited]
        proposal["editable"] = sorted(EDITABLE[Kind(proposal["kind"])])
        result.append(proposal)
    return result


async def edit(
    conn: Any, proposal_id: str, expected_hash: str, changes: dict[str, Any], person: Person
) -> str:
    """Change the content. An approval of the earlier content no longer counts.

    Returns:
        The new fingerprint.

    Raises:
        ApprovalError: If someone else changed it first or the change is not allowed.
    """
    proposal = await _open(conn, proposal_id, ("waiting_approval",))
    _same(proposal, expected_hash)
    kind = Kind(proposal["kind"])
    if refused := set(changes) - EDITABLE[kind]:
        raise ApprovalError(f"These parts cannot be changed: {', '.join(sorted(refused))}")
    try:
        content = CONTENT[kind].model_validate({**proposal["content"], **changes})
    except ValidationError as exc:
        first = exc.errors()[0]
        raise ApprovalError(f"{first['loc'][0]}: {first['msg']}") from exc
    data = content.model_dump(mode="json")
    digest = content_hash(proposal_id, kind.value, data)
    await conn.execute(
        "UPDATE agent_proposals SET content = $2::jsonb, content_hash = $3, "
        "version = version + 1, edited_by = $4 WHERE id = $1::uuid",
        proposal_id,
        json.dumps(data),
        digest,
        person.actor,
    )
    return digest


async def reject(
    conn: Any, proposal_id: str, expected_hash: str, reason: str, person: Person
) -> None:
    """Refuse a proposal with a reason from the decision log's list."""
    if reason not in REJECTION_REASONS:
        raise ApprovalError(f"Unknown reason: {reason}")
    proposal = await _open(conn, proposal_id, ("waiting_approval",))
    _same(proposal, expected_hash)
    await _record(conn, proposal, "REJECTED", person.actor, person.user_id, reason)
    await _set(conn, proposal_id, "rejected")


async def approve(
    db: TenantDatabase, proposal_id: str, expected_hash: str, person: Person
) -> dict[str, Any]:
    """Approve exactly the content that the person saw, and carry it out.

    Returns:
        The state and the result. For an email, until when it can be sent.

    Raises:
        BlockedByGovernorError: If an email is not allowed now.
        ApprovalError: If the content changed or the proposal is closed.
    """
    contact = None
    async with db.transaction() as conn:
        proposal = await _open(conn, proposal_id, ("waiting_approval",))
        _same(proposal, expected_hash)
        if proposal["kind"] == Kind.MESSAGE_DRAFT.value:
            contact = await _contact(conn, proposal)
    answer: dict[str, Any] | None = None
    if contact:
        answer = await _reserve(db, contact, person)
    try:
        async with db.transaction() as conn:
            # Again, because the content could change while the Governor answered
            proposal = await _open(conn, proposal_id, ("waiting_approval",))
            _same(proposal, expected_hash)
            await _record(conn, proposal, "APPROVED", person.actor, person.user_id)
            return await _execute(conn, proposal, answer, person.actor)
    except ApprovalError:
        if answer:
            await Governor(db).release(_caller(person), answer["reservation_id"])
        raise


async def approve_automatic(conn: Any, levels: dict[str, int]) -> int:
    """Approve internal tasks of tenants that chose level 2. Returns how many."""
    kinds = [k.value for k in Kind if MAX_LEVEL[k] == 2 and levels.get(k.value) == 2]
    rows = await conn.fetch(
        "SELECT id::text FROM agent_proposals WHERE state = 'waiting_approval' "
        "AND kind = ANY($1::text[]) AND expires_at > NOW() AND edited_by IS NULL "
        "ORDER BY created_at LIMIT 50",
        kinds,
    )
    for row in rows:
        proposal = await _open(conn, row["id"], ("waiting_approval",))
        await _record(conn, proposal, "APPROVED", _AUTOMATIC, None)
        await _execute(conn, proposal, None)
    return len(rows)


async def approved_task(conn: Any, proposal_id: str) -> dict[str, Any]:
    """Return a task that may be created now.

    Raises:
        ApprovalError: If the exact content has no approval.
    """
    proposal = await _open(conn, proposal_id, ("approved",))
    is_approved = await conn.fetchval(
        "SELECT decision = 'APPROVED' AND content_hash = $2 FROM agent_approvals "
        "WHERE proposal_id = $1::uuid ORDER BY created_at DESC LIMIT 1",
        proposal_id,
        proposal["content_hash"],
    )
    if not is_approved:
        raise ApprovalError("This content was not approved")
    return proposal


async def finish_task(conn: Any, proposal_id: str, task_id: str | None, error: str | None) -> None:
    """Store the CRM's answer for an approved task."""
    result: dict[str, Any] = {"error": error} if error else {"task_id": task_id}
    await _set(conn, proposal_id, "failed" if error else "done", result)


async def close_message(
    db: TenantDatabase, proposal_id: str, was_sent: bool, person: Person
) -> None:
    """Record that a person sent the approved email, or that they will not.

    An email that was not sent needs a new approval, because limits can change.
    """
    async with db.transaction() as conn:
        proposal = await _open(conn, proposal_id, ("approved",))
        if proposal["kind"] != Kind.MESSAGE_DRAFT.value:
            raise ApprovalError("Only an email can be marked as sent")
        if proposal["result"]["user_id"] != person.user_id:
            raise ApprovalError("Only the person who approved this email can do that")
    governor, caller = Governor(db), _caller(person)
    reservation = proposal["result"]["reservation_id"]
    # The Governor accepts a repeated answer, so a crash between the two steps is harmless
    await (governor.confirm if was_sent else governor.release)(caller, reservation)
    async with db.transaction() as conn:
        proposal = await _open(conn, proposal_id, ("approved",))
        if was_sent:
            await _set(conn, proposal_id, "done")
        else:
            await _record(conn, proposal, "WITHDRAWN", person.actor, person.user_id)
            await _set(conn, proposal_id, "waiting_approval", {})


async def conclude(
    conn: Any,
    run_id: str,
    decision: str,
    cause: str,
    loss_reason: str | None,
    person: Person,
) -> None:
    """Record what the meeting decided about a deal.

    Raises:
        UnknownProposalError: If there is no finished review with this id.
    """
    row = await conn.fetchrow(
        "SELECT action_id::text FROM agent_runs WHERE id = $1::uuid "
        "AND workflow = 'DEAL_REVIEW' AND state = 'completed'",
        run_id,
    )
    if row is None:
        raise UnknownProposalError("Review not found")
    await conn.execute(
        "INSERT INTO deal_review_conclusions (run_id, decision, cause, loss_reason, user_id, "
        "actor) VALUES ($1::uuid, $2, $3, $4, $5::uuid, $6)",
        run_id,
        decision,
        cause,
        loss_reason,
        person.user_id,
        person.actor,
    )
    if row["action_id"]:
        await conn.execute(
            "INSERT INTO nba_events (action_id, event_type, actor, user_id) "
            "SELECT $1::uuid, 'EXECUTED', $2, $3::uuid WHERE NOT EXISTS (SELECT 1 "
            "FROM nba_events WHERE action_id = $1::uuid AND event_type = 'EXECUTED')",
            row["action_id"],
            person.actor,
            person.user_id,
        )


# ----------------------------------------------------------------------
# Steps
# ----------------------------------------------------------------------


def _same(proposal: dict[str, Any], expected_hash: str) -> None:
    if proposal["content_hash"] != expected_hash:
        raise ApprovalError("Someone changed this proposal. Read it again")


async def _record(
    conn: Any,
    proposal: dict[str, Any],
    decision: str,
    actor: str,
    user_id: str | None,
    reason: str | None = None,
) -> None:
    await conn.execute(
        """
        INSERT INTO agent_approvals (proposal_id, version, content_hash, content, decision,
                                     reason, user_id, actor)
        VALUES ($1::uuid, $2, $3, $4::jsonb, $5, $6, $7::uuid, $8)
        """,
        proposal["id"],
        proposal["version"],
        proposal["content_hash"],
        json.dumps(proposal["content"]),
        decision,
        reason,
        user_id,
        actor,
    )


async def _set(
    conn: Any, proposal_id: str, state: str, result: dict[str, Any] | None = None
) -> None:
    await conn.execute(
        "UPDATE agent_proposals SET state = $2, result = COALESCE($3::jsonb, result) "
        "WHERE id = $1::uuid",
        proposal_id,
        state,
        None if result is None else json.dumps(result),
    )


async def _contact(conn: Any, proposal: dict[str, Any]) -> ContactRequest:
    email = await conn.fetchval(
        "SELECT email FROM committee_members WHERE id = $1::uuid AND account_id = $2::uuid "
        "AND is_active",
        proposal["content"]["member_id"],
        proposal["account_id"],
    )
    if email is None:
        raise ApprovalError("This person is no longer in the committee")
    return ContactRequest(proposal["account_domain"], Channel.EMAIL, Purpose.DEAL, email)


def _caller(person: Person) -> Caller:
    return Caller(person.actor, None, None, person.user_id)


async def _reserve(db: TenantDatabase, contact: ContactRequest, person: Person) -> dict[str, Any]:
    governor, caller = Governor(db), _caller(person)
    # A new key each time. If the approval fails, its reservation is released
    answer = await governor.reserve(caller, contact, f"draft:{uuid.uuid4()}", SEND_TIME)
    if answer["decision"] != Decision.ALLOW:
        raise BlockedByGovernorError(answer["reason"], answer["retry_at"])
    if answer["evaluated"] == Decision.DENY:
        # Observe and warn allow everything, but nobody drafts to a person who opted out
        await governor.release(caller, str(answer["id"]))
        raise BlockedByGovernorError(answer["reason"], None)
    return {
        "reservation_id": str(answer["id"]),
        "send_before": answer["expires_at"].isoformat(),
        "user_id": person.user_id,
        # In the modes observe and warn the limit is only information
        "warning": None if answer["evaluated"] == Decision.ALLOW else answer["reason"],
    }


async def _execute(
    conn: Any, proposal: dict[str, Any], answer: dict[str, Any] | None, actor: str = _AUTOMATIC
) -> dict[str, Any]:
    """Carry out an approved proposal in the transaction of its approval."""
    kind, content = Kind(proposal["kind"]), proposal["content"]
    state = "done"
    result: dict[str, Any] = dict(answer or {})
    if kind in (Kind.MESSAGE_DRAFT, Kind.CRM_TASK):
        # A person sends the email. The action worker creates the task
        state = "approved"
    elif kind == Kind.COMMITTEE_UPDATE:
        # The next dbt snapshot adds a version to the SCD Type 2 history (ADR 0002)
        found = await conn.fetchval(
            "UPDATE committee_members SET is_active = $3, updated_at = NOW() "
            "WHERE id = $1::uuid AND account_id = $2::uuid RETURNING TRUE",
            content["member_id"],
            proposal["account_id"],
            content["change"] == "REACTIVATE",
        )
        if not found:
            raise ApprovalError("This person no longer exists")
    elif kind == Kind.DATA_FIX:
        # Without progress, the next sync reads the whole import period. Events that are
        # already stored are not added twice
        await conn.execute(
            "DELETE FROM import_progress WHERE source = 'HUBSPOT' AND object_type = ANY($1)",
            content["object_types"],
        )
    elif kind == Kind.PLAYBOOK_CHANGE:
        result = {"version": await _change_playbook(conn, content, actor)}
    await _set(conn, proposal["id"], state, result)
    return {"state": state, "decided_at": datetime.now(UTC), **result}


async def _change_playbook(conn: Any, content: dict[str, Any], actor: str) -> int:
    """Save the proposed setting as a new version. Returns its number."""
    current = await load_playbook(conn)
    try:
        playbook = with_setting(current.playbook, content["path"], content["after"])
        saved = await save_playbook(
            conn, playbook, content["base_version"], actor, f"Proposal: {content['path']}"
        )
    except PlaybookConflictError as exc:
        raise ApprovalError("The playbook changed after this proposal was made") from exc
    return saved.version
