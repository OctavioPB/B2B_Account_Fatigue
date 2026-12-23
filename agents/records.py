"""Settings and proposals in the database. Has no connection to a model provider."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

from agents.proposals import MAX_LEVEL, Kind, Proposal, content_hash

APPROVAL_TIME = timedelta(days=7)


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


async def store_proposals(conn: Any, run_id: str, proposals: list[Proposal]) -> int:
    """Store the proposals of a run that the tenant's levels allow. Returns how many.

    A new result replaces what nobody decided yet about the result before.
    """
    levels = (await load_settings(conn))["levels"]
    allowed = [p for p in proposals if levels[p.kind.value] > 0]
    await conn.execute(
        "UPDATE agent_proposals p SET state = 'expired' "
        "FROM agent_runs old, agent_runs new "
        "WHERE new.id = $1::uuid AND old.id = p.run_id AND old.workflow = new.workflow "
        "AND old.account_id IS NOT DISTINCT FROM new.account_id "
        "AND p.state = 'waiting_approval'",
        run_id,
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
            run_id,
            proposal.kind.value,
            json.dumps(content),
            content_hash(key, proposal.kind.value, content),
            APPROVAL_TIME,
        )
    return len(allowed)
