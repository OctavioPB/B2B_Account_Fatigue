"""Governor operations on one tenant's data (ADR 0009).

Every change to an account's budget happens in a transaction that holds the
account's lock, so simultaneous requests are answered one after the other.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from governor.reconcile import match_contacts
from governor.rules import (
    ABSOLUTE_RULES,
    DAY,
    WINDOW,
    AccountState,
    Channel,
    Decision,
    Evaluation,
    Load,
    Mode,
    Purpose,
    SenderLimits,
    apply_mode,
    contact_units,
    evaluate,
)
from identity.resolver import normalize_domain
from scoring.models import FatigueSeverity
from scoring.playbook import BUILT_IN, PlaybookVersion, playbook_from_row
from storage.tenancy import TenantDatabase

RESERVATION = timedelta(minutes=15)
MAX_RESERVATION = timedelta(hours=24)
#: How long ago a contact made while the service was unavailable can be recorded
MAX_LATE_RECORD = timedelta(days=7)


class GovernorError(RuntimeError):
    """The request cannot be carried out in the current state."""


class UnknownSenderError(GovernorError):
    """The sender does not exist, was revoked, or uses an old credential."""


class NotFoundError(GovernorError):
    """There is no such reservation for this caller."""


@dataclass(frozen=True, slots=True)
class Caller:
    """Who asks: a registered sender or a person."""

    actor: str
    sender_id: str | None = None
    sender_version: int | None = None
    user_id: str | None = None


@dataclass(frozen=True, slots=True)
class ContactRequest:
    """A contact that someone wants to make."""

    account: str
    channel: Channel
    purpose: Purpose
    #: Email of the person, if known. Only its owner's id or a hash is stored
    recipient: str | None = None
    #: Job title, if the person is not known
    role: str | None = None


@dataclass(frozen=True, slots=True)
class _Subject:
    """An account and person as found in the tenant's data."""

    domain: str
    account_id: str | None
    member_id: str | None
    person_key: str | None


async def current_mode(conn: Any) -> Mode:
    """Return the tenant's mode. New tenants observe."""
    value = await conn.fetchval(
        "SELECT mode FROM governor_mode_changes ORDER BY created_at DESC LIMIT 1"
    )
    return Mode(value) if value else Mode.OBSERVE


async def set_mode(conn: Any, mode: Mode, changed_by: str) -> None:
    """Change how much the Governor decides."""
    await conn.execute(
        "INSERT INTO governor_mode_changes (mode, changed_by) VALUES ($1, $2)",
        mode.value,
        changed_by,
    )


class Governor:
    """Answers, reserves and records contacts for one tenant."""

    def __init__(self, db: TenantDatabase) -> None:
        self._db = db

    async def check(
        self, caller: Caller, request: ContactRequest, now: datetime | None = None
    ) -> dict[str, Any]:
        """Return what a reservation would answer now. Holds nothing."""
        now = now or datetime.now(UTC)
        async with self._db.transaction() as conn:
            sender = await self._sender(conn, caller, now)
            subject = await _find(conn, request)
            result, version, mode = await self._evaluate(conn, request, subject, sender, now)
            return await _record(
                conn, "CHECK", caller, request, subject, result, version, mode, now
            )

    async def reserve(
        self,
        caller: Caller,
        request: ContactRequest,
        idempotency_key: str,
        hold: timedelta = RESERVATION,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Hold part of the budget if the contact is allowed.

        Repeating a request with the same key returns the first answer.

        Raises:
            UnknownSenderError: If the sender may not use the Governor.
            GovernorError: If the key was used for a different contact.
        """
        async with self._db.transaction() as conn:
            subject = await _find(conn, request, create=True)
            await _lock(conn, f"account:{subject.account_id}")
            if caller.sender_id:
                # Always after the account, so two requests never wait for each other
                await _lock(conn, f"sender:{caller.sender_id}")
            now = now or datetime.now(UTC)  # after waiting for the lock
            sender = await self._sender(conn, caller, now)
            previous, has_new_contacts = await _previous(
                conn, caller, idempotency_key, request, subject
            )
            if previous:
                return previous
            if has_new_contacts:
                await match_contacts(conn, now, subject.account_id)
            result, version, mode = await self._evaluate(conn, request, subject, sender, now)
            answer = await _record(
                conn,
                "RESERVE",
                caller,
                request,
                subject,
                result,
                version,
                mode,
                now,
                idempotency_key=idempotency_key,
            )
            if answer["decision"] == Decision.ALLOW:
                expires = now + min(hold, MAX_RESERVATION)
                await _hold(conn, answer["id"], subject, request, now, expires)
                answer["expires_at"] = expires
            return answer

    async def confirm(
        self, caller: Caller, reservation_id: str, now: datetime | None = None
    ) -> None:
        """Record that the contact happened.

        Accepted after the reservation ended too, because the contact is a fact.
        """
        await self._close(caller, reservation_id, "CONFIRMED", now or datetime.now(UTC))

    async def release(
        self, caller: Caller, reservation_id: str, now: datetime | None = None
    ) -> None:
        """Return the budget of a contact that will not happen."""
        await self._close(caller, reservation_id, "RELEASED", now or datetime.now(UTC))

    async def override(
        self,
        caller: Caller,
        request: ContactRequest,
        reason: str,
        contacted_at: datetime | None = None,
        idempotency_key: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Let a person contact an account against the rules, with a reason.

        Args:
            caller: The person. Senders cannot override.
            request: The contact.
            reason: One of ``OVERRIDE_REASONS``.
            contacted_at: Set if the contact already happened while the service was
                unavailable. It is then recorded even against an absolute rule.
            idempotency_key: Prevents recording the same contact twice.
            now: Time of the decision.

        Raises:
            GovernorError: If the caller is not a person or the rule is absolute.
        """
        if caller.user_id is None:
            raise GovernorError("Only a person can override a limit")
        async with self._db.transaction() as conn:
            subject = await _find(conn, request, create=True)
            await _lock(conn, f"account:{subject.account_id}")
            now = now or datetime.now(UTC)
            if contacted_at and not now - MAX_LATE_RECORD <= contacted_at <= now:
                raise GovernorError("contacted_at must be in the last 7 days")
            if idempotency_key:
                previous, _ = await _previous(conn, caller, idempotency_key, request, subject)
                if previous:
                    return previous
            result, version, mode = await self._evaluate(conn, request, subject, None, now)
            if result.rule_id in ABSOLUTE_RULES and contacted_at is None:
                raise GovernorError(f"{result.reason}. This cannot be overridden")
            answer = await _record(
                conn,
                "OVERRIDE",
                caller,
                request,
                subject,
                result,
                version,
                mode,
                now,
                idempotency_key=idempotency_key,
                override_reason=reason,
            )
            expires = now + RESERVATION
            await _hold(conn, answer["id"], subject, request, now, expires, contacted_at)
            answer["expires_at"] = None if contacted_at else expires
            return answer

    async def account_state(self, account: str, now: datetime | None = None) -> dict[str, Any]:
        """Return an account's budget and the next date for one email.

        Raises:
            NotFoundError: If the account is unknown.
        """
        now = now or datetime.now(UTC)
        request = ContactRequest(account, Channel.EMAIL, Purpose.DEAL)
        async with self._db.transaction() as conn:
            subject = await _find(conn, request)
            if subject.account_id is None:
                raise NotFoundError("Unknown account")
            result, _, mode = await self._evaluate(conn, request, subject, None, now)
            action = await conn.fetchrow(
                """
                SELECT action_type::text AS action_type, rationale FROM next_best_actions
                WHERE account_id = $1::uuid AND is_active AND expires_at > $2
                ORDER BY created_at DESC LIMIT 1
                """,
                subject.account_id,
                now,
            )
            score = await conn.fetchrow(
                """
                SELECT score, severity::text AS severity FROM account_fatigue_scores
                WHERE account_id = $1::uuid ORDER BY computed_at DESC LIMIT 1
                """,
                subject.account_id,
            )
            is_control = await conn.fetchval(
                """
                SELECT EXISTS (SELECT 1 FROM experiment_assignments x
                               JOIN experiments e ON e.id = x.experiment_id
                               WHERE x.account_id = $1::uuid AND x.arm = 'CONTROL'
                                 AND e.kind = 'GOVERNOR' AND e.ended_at IS NULL)
                """,
                subject.account_id,
            )
        # Showing a limit to people or agents would change how they treat the comparison group
        available = is_control or result.decision == Decision.ALLOW
        return {
            "account_domain": subject.domain,
            "mode": mode,
            "available": available,
            "rule_id": "comparison_group" if is_control else result.rule_id,
            "reason": "In the comparison group, without limits" if is_control else result.reason,
            "next_available_at": None if is_control else result.retry_at,
            "units_used": result.usage["account_used"],
            "units_limit": result.usage["account_limit"],
            "fatigue_score": score and float(score["score"]),
            "fatigue_severity": score and score["severity"],
            "action_type": action and action["action_type"],
            "action_reason": action and action["rationale"],
        }

    async def _close(self, caller: Caller, reservation_id: str, state: str, now: datetime) -> None:
        async with self._db.transaction() as conn:
            await self._sender(conn, caller, now)
            row = await conn.fetchrow(
                """
                SELECT r.state, r.account_id::text AS account_id, d.sender_id::text AS sender_id
                FROM governor_reservations r JOIN governor_decisions d ON d.id = r.id
                WHERE r.id = $1::uuid
                """,
                reservation_id,
            )
            # A person may close any reservation, and a sender only its own
            if row is None or (caller.sender_id and row["sender_id"] != caller.sender_id):
                raise NotFoundError("Unknown reservation")
            await _lock(conn, f"account:{row['account_id']}")
            current = await conn.fetchval(
                "SELECT state FROM governor_reservations WHERE id = $1::uuid", reservation_id
            )
            if current == state:
                return
            if current != "RESERVED":
                raise GovernorError(f"The reservation is already {current.lower()}")
            await conn.execute(
                """
                UPDATE governor_reservations
                SET state = $2, contact_at = CASE WHEN $2 = 'CONFIRMED' THEN $3::timestamptz END
                WHERE id = $1::uuid
                """,
                reservation_id,
                state,
                now,
            )

    async def _sender(self, conn: Any, caller: Caller, now: datetime) -> SenderLimits | None:
        if caller.sender_id is None:
            return None
        row = await conn.fetchrow(
            "SELECT * FROM governor_senders WHERE id = $1::uuid", caller.sender_id
        )
        if (
            row is None
            or not row["is_active"]
            or row["credential_version"] != caller.sender_version
        ):
            raise UnknownSenderError("This sender is not active or its credential was replaced")
        recent = []
        if row["daily_limit"] is not None:
            recent = await conn.fetch(
                """
                SELECT r.created_at FROM governor_reservations r
                JOIN governor_decisions d ON d.id = r.id
                WHERE d.sender_id = $1::uuid AND d.created_at > $2 AND r.units > 0
                  AND (r.state = 'CONFIRMED' OR (r.state = 'RESERVED' AND r.expires_at > $3))
                """,
                caller.sender_id,
                now - DAY,
                now,
            )
        return SenderLimits(
            frozenset(row["channels"]),
            frozenset(row["purposes"]),
            row["daily_limit"],
            [r["created_at"] for r in recent],
        )

    async def _evaluate(
        self,
        conn: Any,
        request: ContactRequest,
        subject: _Subject,
        sender: SenderLimits | None,
        now: datetime,
    ) -> tuple[Evaluation, PlaybookVersion, Mode]:
        version, mode, state = await _load_state(conn, subject, now)
        result = evaluate(
            request.channel, request.purpose, subject.person_key, state, version.playbook, sender
        )
        return result, version, mode


async def _lock(conn: Any, name: str) -> None:
    # The schema is part of the key, because locks are shared by the whole database
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':' || $1, 0))", name
    )


async def _find(conn: Any, request: ContactRequest, create: bool = False) -> _Subject:
    domain = normalize_domain(request.account)
    row = await conn.fetchrow(
        """
        SELECT x.domain, a.id::text AS account_id
        FROM (SELECT COALESCE((
                  SELECT canonical_domain FROM domain_aliases
                  WHERE alias_domain = $1 AND effective_from <= NOW()
                    AND (effective_to IS NULL OR effective_to > NOW())
                  LIMIT 1), $1) AS domain) x
        LEFT JOIN accounts a ON a.domain = x.domain
        """,
        domain,
    )
    domain, account_id = row["domain"], row["account_id"]
    if account_id is None and create:
        # Without DO UPDATE, which would lock the row before the account's own lock
        await conn.execute(
            "INSERT INTO accounts (domain) VALUES ($1) ON CONFLICT (domain) DO NOTHING", domain
        )
        account_id = await conn.fetchval("SELECT id::text FROM accounts WHERE domain = $1", domain)
    email = (request.recipient or "").strip().lower()
    role = " ".join((request.role or "").lower().split())
    member_id = None
    if account_id and (email or role):
        # A title identifies a person only if one person has it
        members = await conn.fetch(
            """
            SELECT id::text FROM committee_members
            WHERE account_id = $1::uuid
              AND CASE WHEN $2 <> '' THEN lower(email) = $2
                       ELSE is_active AND lower(title) = $3 END
            LIMIT 2
            """,
            account_id,
            email,
            role,
        )
        member_id = members[0]["id"] if len(members) == 1 else None
    person_key = member_id
    if member_id is None and email:
        person_key = "email:" + hashlib.sha256(f"{domain}|{email}".encode()).hexdigest()[:32]
    elif member_id is None and role:
        person_key = f"role:{role[:100]}"
    return _Subject(domain, account_id, member_id, person_key)


async def _load_state(
    conn: Any, subject: _Subject, now: datetime
) -> tuple[PlaybookVersion, Mode, AccountState]:
    # Few round trips, because other requests for this account wait for this one
    row = await conn.fetchrow(
        """
        SELECT
            -- The comparison group of a pilot is only observed (ADR 0013)
            CASE WHEN EXISTS (SELECT 1 FROM experiment_assignments x
                              JOIN experiments e ON e.id = x.experiment_id
                              WHERE x.account_id = $1::uuid AND x.arm = 'CONTROL'
                                AND e.kind = 'GOVERNOR' AND e.ended_at IS NULL) THEN 'observe'
                 ELSE (SELECT mode FROM governor_mode_changes ORDER BY created_at DESC LIMIT 1)
            END AS mode,
            p.*,
            (SELECT severity::text FROM account_fatigue_scores
             WHERE account_id = $1::uuid AND computed_at > $3::timestamptz - INTERVAL '1 day'
             ORDER BY computed_at DESC LIMIT 1) AS severity,
            (SELECT MAX(expires_at) FROM account_cooldowns
             WHERE entity_type = 'account' AND entity_id = $1::uuid
               AND cleared_at IS NULL AND expires_at > $3) AS paused_until,
            EXISTS (SELECT 1 FROM fct_outreach_touch
                    WHERE account_id = $1::uuid AND member_id = $2::uuid
                      AND touch_type IN ('UNSUBSCRIBED', 'SPAM_REPORTED')) AS opted_out
        FROM (SELECT 1) one
        LEFT JOIN LATERAL (SELECT version, settings::text AS settings, note, created_by, created_at
                           FROM tenant_playbooks ORDER BY version DESC LIMIT 1) p ON TRUE
        """,
        subject.account_id,
        subject.member_id,
        now,
    )
    # Contacts linked to a reservation count through it, with the units of its purpose
    loads = await conn.fetch(
        """
        SELECT CASE WHEN channel = 'PHONE' THEN 2 ELSE 1 END::float8 AS units,
               occurred_at + $4::interval AS frees_at, member_id::text AS person_key
        FROM fct_outreach_touch t
        WHERE account_id = $1::uuid AND direction = 'OUTBOUND' AND touch_type <> 'MEETING_HELD'
          AND occurred_at > $2 AND occurred_at <= $3
          AND NOT EXISTS (SELECT 1 FROM governor_reservations r WHERE r.event_id = t.event_id)
        UNION ALL
        SELECT units::float8, COALESCE(contact_at + $4::interval, expires_at), person_key
        FROM governor_reservations
        WHERE account_id = $1::uuid AND units > 0
          AND ((state = 'CONFIRMED' AND contact_at > $2)
               OR (state = 'RESERVED' AND expires_at > $3))
        """,
        subject.account_id,
        now - WINDOW,
        now,
        WINDOW,
    )
    return (
        playbook_from_row(row) if row["version"] is not None else BUILT_IN,
        Mode(row["mode"]) if row["mode"] else Mode.OBSERVE,
        AccountState(
            severity=FatigueSeverity(row["severity"]) if row["severity"] else None,
            paused_until=row["paused_until"],
            opted_out=row["opted_out"],
            loads=[Load(x["units"], x["frees_at"], x["person_key"]) for x in loads],
        ),
    )


async def _record(
    conn: Any,
    operation: str,
    caller: Caller,
    request: ContactRequest,
    subject: _Subject,
    result: Evaluation,
    version: PlaybookVersion,
    mode: Mode,
    now: datetime,
    idempotency_key: str | None = None,
    override_reason: str | None = None,
) -> dict[str, Any]:
    decision = Decision.ALLOW if operation == "OVERRIDE" else apply_mode(result, mode)
    decision_id = await conn.fetchval(
        """
        INSERT INTO governor_decisions (
            operation, sender_id, user_id, actor, account_id, account_domain, person_key, channel,
            purpose, units, rule_id, evaluated, decision, reason, retry_at, mode,
            playbook_version, usage, override_reason, idempotency_key, created_at)
        VALUES ($1, $2::uuid, $3::uuid, $4, $5::uuid, $6, $7, $8, $9, $10::float8::numeric, $11,
                $12, $13, $14, $15, $16, $17, $18::jsonb, $19, $20, $21)
        RETURNING id::text
        """,
        operation,
        caller.sender_id,
        caller.user_id,
        caller.actor,
        subject.account_id,
        subject.domain,
        subject.person_key,
        request.channel.value,
        request.purpose.value,
        contact_units(request.channel, request.purpose),
        result.rule_id,
        result.decision.value,
        decision.value,
        result.reason,
        result.retry_at,
        mode.value,
        version.version,
        json.dumps(result.usage),
        override_reason,
        idempotency_key,
        now,
    )
    return {
        "id": decision_id,
        "decision": decision,
        "evaluated": result.decision,
        "mode": mode,
        "rule_id": result.rule_id,
        "reason": result.reason,
        "retry_at": result.retry_at,
        "account_domain": subject.domain,
        # Without a known person, an opt-out cannot be checked
        "recipient_known": subject.member_id is not None,
        "usage": result.usage,
        "expires_at": None,
    }


async def _previous(
    conn: Any, caller: Caller, key: str, request: ContactRequest, subject: _Subject
) -> tuple[dict[str, Any] | None, bool]:
    """Return the first answer for a key, and if contacts arrived since an open reservation."""
    row = await conn.fetchrow(
        """
        SELECT EXISTS (
                   SELECT 1 FROM governor_reservations o
                   JOIN fct_outreach_touch t
                     ON t.account_id = o.account_id AND t.ingested_at > o.created_at
                    AND t.occurred_at > o.created_at - INTERVAL '1 hour'
                   WHERE o.account_id = $3::uuid AND o.event_id IS NULL
                     AND o.created_at > NOW() - INTERVAL '3 days') AS has_new_contacts,
               d.id::text AS id, d.decision, d.evaluated, d.mode, d.rule_id, d.reason, d.retry_at,
               d.account_domain, d.usage::text AS usage, d.person_key, d.channel, d.purpose,
               r.expires_at, r.member_id
        FROM (SELECT 1) one
        LEFT JOIN governor_decisions d
          ON COALESCE(d.sender_id, d.user_id) = $1::uuid AND d.idempotency_key = $2
        LEFT JOIN governor_reservations r ON r.id = d.id
        """,
        caller.sender_id or caller.user_id,
        key,
        subject.account_id,
    )
    if row["id"] is None:
        return None, row["has_new_contacts"]
    asked = (subject.domain, subject.person_key, request.channel.value, request.purpose.value)
    if asked != (row["account_domain"], row["person_key"], row["channel"], row["purpose"]):
        raise GovernorError("This idempotency key was used for a different contact")
    names = ("id", "mode", "rule_id", "reason", "retry_at", "account_domain", "expires_at")
    return {
        **{name: row[name] for name in names},
        "decision": Decision(row["decision"]),
        "evaluated": Decision(row["evaluated"]),
        "recipient_known": subject.member_id is not None,
        "usage": json.loads(row["usage"]),
    }, False


async def _hold(
    conn: Any,
    decision_id: str,
    subject: _Subject,
    request: ContactRequest,
    now: datetime,
    expires_at: datetime,
    contacted_at: datetime | None = None,
) -> None:
    await conn.execute(
        """
        INSERT INTO governor_reservations (id, account_id, member_id, person_key, channel, units,
                                           state, created_at, expires_at, contact_at)
        VALUES ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6::float8::numeric, $7, $8, $9, $10)
        """,
        decision_id,
        subject.account_id,
        subject.member_id,
        subject.person_key,
        request.channel.value,
        contact_units(request.channel, request.purpose),
        "CONFIRMED" if contacted_at else "RESERVED",
        now,
        expires_at,
        contacted_at,
    )
