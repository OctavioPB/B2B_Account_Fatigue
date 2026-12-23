"""Agent runs in PostgreSQL: queue, steps, limits, budget and trace (ADR 0010)."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from agents.proposals import MAX_LEVEL, Kind, Proposal, content_hash
from agents.providers import (
    PRICES,
    ModelProvider,
    ModelRequest,
    ProviderError,
    Usage,
    highest_cost,
    price_of,
)
from storage.tenancy import TenantDatabase

RUN_SECONDS = 180
#: Longer than a run can take, so two workers never have the same run
LEASE = timedelta(seconds=RUN_SECONDS + 60)
MAX_ATTEMPTS = 3
MAX_MODEL_CALLS = 4
QUEUE_TIME = timedelta(hours=1)
TRACE_TIME = timedelta(days=30)
APPROVAL_TIME = timedelta(days=7)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"\+?\d[\d ()-]{8,}\d")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


class RunError(RuntimeError):
    """The run cannot continue.

    Attributes:
        code: Shown to people through a fixed text.
        is_temporary: Try the run again later.
    """

    def __init__(self, code: str, message: str, is_temporary: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.is_temporary = is_temporary


class LostRunError(RuntimeError):
    """Another worker has the run now. Nothing may be written."""


def redact(text: str) -> str:
    """Remove email addresses and phone numbers. Evidence has none, so this is a second check."""
    text = _EMAIL.sub("[email]", text)
    return _PHONE.sub(lambda m: m[0] if _DATE.match(m[0]) else "[phone]", text)


async def request_run(
    conn: Any,
    workflow: str,
    account_id: str | None,
    version: str,
    actor: str,
    values: dict[str, Any] | None = None,
    action_id: str | None = None,
) -> str:
    """Queue a run, or return the one that is already waiting for this account.

    Args:
        conn: A tenant connection in a transaction.
        workflow: A name in agents.workflows.
        account_id: None for a run about the whole tenant.
        version: Version of the workflow, for the trace.
        actor: Who asked.
        values: Choices of the person, such as the recipient.
        action_id: The recommendation that the run belongs to.

    Raises:
        RunError: If the tenant has not turned agents on, or the budget is used.
    """
    settings = await load_settings(conn)
    if not settings["is_enabled"]:
        raise RunError("STOPPED", "An administrator has not turned agents on")
    if settings["spent_usd"] >= settings["monthly_budget_usd"]:
        raise RunError("BUDGET", "This month's budget for agents is used")
    row = await conn.fetchrow(
        """
        INSERT INTO agent_runs (workflow, account_id, version, requested_by, expires_at, input,
                                action_id)
        VALUES ($1, $2::uuid, $3, $4, NOW() + $5::interval, $6::jsonb, $7::uuid)
        ON CONFLICT (workflow, (COALESCE(account_id, '00000000-0000-0000-0000-000000000000'::uuid)))
            WHERE state IN ('queued', 'running') DO NOTHING
        RETURNING id::text
        """,
        workflow,
        account_id,
        version,
        actor,
        QUEUE_TIME,
        json.dumps(values or {}),
        action_id,
    )
    if row:
        return str(row["id"])
    return str(
        await conn.fetchval(
            "SELECT id::text FROM agent_runs WHERE workflow = $1 "
            "AND account_id IS NOT DISTINCT FROM $2::uuid AND state IN ('queued', 'running')",
            workflow,
            account_id,
        )
    )


async def load_settings(conn: Any) -> dict[str, Any]:
    """Return the tenant's switch and budget, and this month's use."""
    row = await conn.fetchrow(
        """
        SELECT COALESCE((SELECT is_enabled FROM agent_settings), FALSE) AS is_enabled,
               COALESCE((SELECT monthly_budget_usd FROM agent_settings), 20) AS monthly_budget_usd,
               COALESCE((SELECT auto_deal_review FROM agent_settings), FALSE) AS auto_deal_review,
               COALESCE((SELECT levels FROM agent_settings), '{}')::text AS levels,
               COALESCE((SELECT SUM(cost_usd) FROM agent_steps
                         WHERE started_at >= date_trunc('month', NOW(), 'UTC')), 0) AS spent_usd,
               (SELECT COUNT(*) FROM agent_runs
                WHERE state = 'completed' AND workflow = 'ACCOUNT_BRIEF'
                  AND created_at >= date_trunc('month', NOW(), 'UTC')) AS completed,
               (SELECT AVG(cost) FROM (
                    SELECT SUM(s.cost_usd) AS cost FROM agent_runs r
                    JOIN agent_steps s ON s.run_id = r.id
                    WHERE r.state = 'completed' AND r.workflow = 'ACCOUNT_BRIEF'
                      AND r.created_at >= date_trunc('month', NOW(), 'UTC')
                    GROUP BY r.id) c) AS average_cost_usd
        """
    )
    stored = json.loads(row["levels"])
    # Nothing can be approved or used until an administrator allows it
    levels = {k.value: min(stored.get(k.value, 0), MAX_LEVEL[k]) for k in Kind}
    return {**dict(row), "levels": levels}


async def feedback_summary(conn: Any) -> list[dict[str, Any]]:
    """Return how people rated each workflow in the last 90 days."""
    rows = await conn.fetch(
        """
        SELECT r.workflow, COUNT(*) FILTER (WHERE f.is_useful) AS useful,
               COUNT(*) FILTER (WHERE NOT f.is_useful) AS not_useful
        FROM agent_feedback f JOIN agent_runs r ON r.id = f.run_id
        WHERE f.created_at > NOW() - INTERVAL '90 days' GROUP BY r.workflow ORDER BY r.workflow
        """
    )
    return [dict(r) for r in rows]


async def save_settings(
    conn: Any,
    is_enabled: bool,
    budget: Decimal,
    actor: str,
    levels: dict[str, int] | None = None,
    auto_deal_review: bool = False,
) -> None:
    """Change the switch, the budget and the levels. Runs that wait stop with the switch.

    Raises:
        ValueError: If a level is not possible for its kind.
    """
    for kind, level in (levels or {}).items():
        if not 0 <= level <= MAX_LEVEL[Kind(kind)]:
            raise ValueError(f"{kind} supports levels 0 to {MAX_LEVEL[Kind(kind)]}")
    await conn.execute(
        """
        INSERT INTO agent_settings (is_enabled, monthly_budget_usd, updated_by, levels,
                                    auto_deal_review)
        VALUES ($1, $2, $3, COALESCE($4::jsonb, '{}'), $5)
        ON CONFLICT (only_row) DO UPDATE SET is_enabled = $1, monthly_budget_usd = $2,
            updated_by = $3, updated_at = NOW(), auto_deal_review = $5,
            levels = agent_settings.levels || COALESCE($4::jsonb, '{}')
        """,
        is_enabled,
        budget,
        actor,
        json.dumps(levels) if levels else None,
        auto_deal_review,
    )


async def claim(db: TenantDatabase, now: datetime) -> dict[str, Any] | None:
    """Take the next run. Includes runs whose worker stopped."""
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE agent_runs SET state = 'expired', finished_at = $1 "
            "WHERE state = 'queued' AND expires_at <= $1",
            now,
        )
        row = await conn.fetchrow(
            """
            UPDATE agent_runs SET state = 'running', attempts = attempts + 1, locked_by = $2,
                   locked_until = $1::timestamptz + $3::interval,
                   started_at = COALESCE(started_at, $1)
            WHERE id = (SELECT id FROM agent_runs
                        WHERE (state = 'queued' AND next_attempt_at <= $1)
                           OR (state = 'running' AND locked_until <= $1)
                        ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING id::text, workflow, account_id::text, attempts, locked_by,
                      input::text AS input
            """,
            now,
            uuid.uuid4(),
            LEASE,
        )
    return dict(row) if row else None


async def remove_old_traces(conn: Any, now: datetime) -> None:
    """Delete prompts and answers after 30 days, and close proposals that nobody decided."""
    await conn.execute(
        "UPDATE agent_proposals SET state = 'expired' "
        "WHERE state = 'waiting_approval' AND expires_at <= $1",
        now,
    )
    await conn.execute(
        "UPDATE agent_steps SET prompt = NULL, answer = NULL "
        "WHERE started_at < $1::timestamptz - $2::interval AND prompt IS NOT NULL",
        now,
        TRACE_TIME,
    )


@dataclass(slots=True)
class Run:
    """One claimed run. Its steps are stored, so a restart continues after the last one."""

    db: TenantDatabase
    provider: ModelProvider
    id: str
    account_id: str
    attempts: int
    lock: uuid.UUID
    input: dict[str, Any] = field(default_factory=dict)
    proposals: list[Proposal] = field(default_factory=list)

    async def _hold(self, conn: Any) -> None:
        """Stop if another worker took the run."""
        if not await conn.fetchval(
            "SELECT TRUE FROM agent_runs WHERE id = $1::uuid AND state = 'running' "
            "AND locked_by = $2 FOR UPDATE",
            self.id,
            self.lock,
        ):
            raise LostRunError(self.id)

    async def _done(self, name: str) -> dict[str, Any] | None:
        async with self.db.acquire() as conn:
            stored = await conn.fetchval(
                "SELECT output::text FROM agent_steps "
                "WHERE run_id = $1::uuid AND name = $2 AND state = 'done'",
                self.id,
                name,
            )
        return json.loads(stored) if stored else None

    async def do(
        self, name: str, action: Callable[[], Awaitable[dict[str, Any]]]
    ) -> dict[str, Any]:
        """Run a step of code once and store its result."""
        if (stored := await self._done(name)) is not None:
            return stored
        output = await action()
        async with self.db.transaction() as conn:
            await self._hold(conn)
            await conn.execute(
                "INSERT INTO agent_steps (run_id, name, state, output, finished_at) "
                "VALUES ($1::uuid, $2, 'done', $3::jsonb, NOW())",
                self.id,
                name,
                json.dumps(output),
            )
        return output

    async def ask(
        self, name: str, request: ModelRequest, schema: type[BaseModel]
    ) -> dict[str, Any]:
        """Ask the model once and store the answer.

        Raises:
            RunError: If a limit is reached or there is no usable answer.
        """
        if (stored := await self._done(name)) is not None:
            return stored
        request = ModelRequest(redact(request.system), redact(request.prompt), request.max_tokens)
        step_id = await self._reserve(name, request)
        try:
            answer = await self.provider.answer(request, schema)
        except ProviderError as exc:
            await self._finish(step_id, "failed", exc.usage, None, str(exc))
            code = "UNAVAILABLE" if exc.is_temporary else "NO_ANSWER"
            raise RunError(code, str(exc), exc.is_temporary) from exc
        output = answer.value.model_dump(mode="json")
        await self._finish(step_id, "done", answer.usage, output, None)
        return output

    async def _reserve(self, name: str, request: ModelRequest) -> int:
        """Record the call with its highest cost before it is made, so a crash counts too."""
        cost = highest_cost(self.provider.model, request)
        async with self.db.transaction() as conn:
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':agents', 0))"
            )
            await self._hold(conn)
            settings = await load_settings(conn)
            if not settings["is_enabled"]:
                raise RunError("STOPPED", "An administrator stopped the agents")
            if settings["spent_usd"] + cost > settings["monthly_budget_usd"]:
                raise RunError("BUDGET", "This month's budget for agents is used")
            calls = await conn.fetchval(
                "SELECT COUNT(*) FROM agent_steps WHERE run_id = $1::uuid AND model IS NOT NULL",
                self.id,
            )
            if calls >= MAX_MODEL_CALLS:
                raise RunError("LIMIT", "The run used all its model calls")
            return int(
                await conn.fetchval(
                    """
                    INSERT INTO agent_steps (run_id, name, state, model, cost_usd, prompt)
                    VALUES ($1::uuid, $2, 'started', $3, $4, $5) RETURNING id
                    """,
                    self.id,
                    name,
                    self.provider.model,
                    cost,
                    f"{request.system}\n\n{request.prompt}",
                )
            )

    async def _finish(
        self,
        step_id: int,
        state: str,
        usage: Usage | None,
        output: dict[str, Any] | None,
        error: str | None,
    ) -> None:
        # Unknown usage keeps the reserved cost. A fallback model can have another price
        price = PRICES.get(usage.model) if usage else None
        cost = usage.cost(price or price_of(self.provider.model)) if usage else None
        async with self.db.transaction() as conn:
            # The money is spent even if the run was lost, so the cost comes first
            await conn.execute(
                """
                UPDATE agent_steps SET cost_usd = COALESCE($2, cost_usd),
                       model = COALESCE($3, model), input_tokens = $4, output_tokens = $5
                WHERE id = $1
                """,
                step_id,
                cost,
                usage and usage.model,
                usage and usage.input_tokens,
                usage and usage.output_tokens,
            )
        async with self.db.transaction() as conn:
            await self._hold(conn)
            text = json.dumps(output) if output is not None else None
            await conn.execute(
                "UPDATE agent_steps SET state = $2, output = $3::jsonb, answer = $3, error = $4, "
                "finished_at = NOW() WHERE id = $1",
                step_id,
                state,
                redact(text) if text else None,
                error,
            )

    async def complete(self, output: dict[str, Any]) -> None:
        """Store the result, and the proposals that the tenant's levels allow."""
        async with self.db.transaction() as conn:
            await self._hold(conn)
            levels = (await load_settings(conn))["levels"]
            allowed = [p for p in self.proposals if levels[p.kind.value] > 0]
            # A new result replaces what nobody decided yet
            await conn.execute(
                "UPDATE agent_proposals p SET state = 'expired' "
                "FROM agent_runs old, agent_runs new "
                "WHERE new.id = $1::uuid AND old.id = p.run_id AND old.workflow = new.workflow "
                "AND old.account_id IS NOT DISTINCT FROM new.account_id "
                "AND p.state = 'waiting_approval'",
                self.id,
            )
            for proposal in allowed:
                key, content = str(uuid.uuid4()), proposal.content.model_dump(mode="json")
                await conn.execute(
                    """
                    INSERT INTO agent_proposals (id, run_id, account_id, kind, content,
                                                 content_hash, expires_at)
                    SELECT $1::uuid, id, account_id, $3, $4::jsonb, $5, NOW() + $6::interval
                    FROM agent_runs WHERE id = $2::uuid
                    """,
                    key,
                    self.id,
                    proposal.kind.value,
                    json.dumps(content),
                    content_hash(key, proposal.kind.value, content),
                    APPROVAL_TIME,
                )
            await conn.execute(
                "UPDATE agent_runs SET state = 'completed', output = $2::jsonb, "
                "finished_at = NOW(), locked_by = NULL WHERE id = $1::uuid",
                self.id,
                json.dumps(output),
            )

    async def fail(self, error: RunError) -> None:
        """Try again later, or end the run."""
        is_last = not error.is_temporary or self.attempts >= MAX_ATTEMPTS
        async with self.db.transaction() as conn:
            await self._hold(conn)
            await conn.execute(
                """
                UPDATE agent_runs SET state = $2, error_code = $3, error = $4, locked_by = NULL,
                       next_attempt_at = NOW() + $5::interval,
                       finished_at = CASE WHEN $2 = 'failed' THEN NOW() END
                WHERE id = $1::uuid
                """,
                self.id,
                "failed" if is_last else "queued",
                error.code,
                str(error)[:500],
                timedelta(seconds=30 * 2**self.attempts),
            )
