"""Conflict resolution and persistence for NextBestActions.

The table keeps history: a replaced action is deactivated and its
``superseded_by`` column points to the action that replaced it.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any, Protocol

from orchestrator.models import ActionType, NextBestAction, should_overwrite

# Two cooldowns that end within this time of each other are the same pause.
_SAME_END_TOLERANCE = timedelta(minutes=1)

INSERT_ACTION_SQL = """
    INSERT INTO next_best_actions (
        id, account_id, account_domain, action_type, priority,
        rationale, triggered_by, fatigue_score, intent_score,
        churn_probability, is_active, expires_at, created_at, playbook_version
    ) VALUES (
        $1::uuid, $2::uuid, $3, $4::nba_action_type, $5, $6, $7::jsonb,
        $8, $9, $10, TRUE, $11, $12, $13
    )
    ON CONFLICT (id) DO NOTHING
"""

# Includes expired actions, which stay active until something replaces them.
SUPERSEDE_ACTIONS_SQL = """
    UPDATE next_best_actions
    SET is_active     = FALSE,
        superseded_by = $1::uuid
    WHERE account_id  = $2::uuid
      AND is_active
      AND id         <> $1::uuid
      AND created_at <= $3
"""


class Connection(Protocol):
    """The part of asyncpg.Connection used here."""

    def transaction(self) -> Any:  # noqa: ANN401 - asyncpg transaction context manager
        """Return an async context manager for one transaction."""

    async def execute(self, query: str, *args: object) -> str:
        """Run one statement."""


def select_actions_to_insert(
    decisions: list[dict[str, Any]],
    existing_by_account: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return the decisions that should become the active action.

    Args:
        decisions: New actions in NextBestAction.to_dict() form.
        existing_by_account: Active, unexpired action per account_id, with
            action_type, is_active, expires_at and ``rule_choice``, which is what the
            rules recommended when it was chosen.

    Returns:
        The decisions to store, each with a new ``id``. The id is assigned
        before storage so that a retried insert cannot create a second row.
    """
    selected = []
    for decision in decisions:
        existing_row = existing_by_account.get(decision["account_id"])
        if existing_row is not None:
            incoming = NextBestAction.from_dict(decision)
            existing = NextBestAction(
                account_id=decision["account_id"],
                account_domain=decision["account_domain"],
                action_type=ActionType(existing_row["action_type"]),
                rationale="existing",
                is_active=existing_row["is_active"],
                ends_at=existing_row["expires_at"],
            )
            before = ActionType(existing_row.get("rule_choice") or existing_row["action_type"])
            now = ActionType(decision.get("rule_choice") or decision["action_type"])
            if _is_same_state(existing, incoming, before, now):
                continue
            if not should_overwrite(existing, incoming):
                continue
        selected.append({**decision, "id": str(uuid.uuid4())})
    return selected


def _is_same_state(
    existing: NextBestAction, incoming: NextBestAction, before: ActionType, now: ActionType
) -> bool:
    """Return True if the rules still recommend the same. The action then stays until it expires.

    A new row for every run would separate people's responses from their action and
    notify webhooks every hour. With controlled variation, a new choice every hour would
    also make the recorded probability wrong, so what the rules recommend is compared.
    """
    if not existing.is_active or before != now:
        return False
    return (
        incoming.action_type != ActionType.COOLDOWN
        or abs(incoming.expires_at - existing.expires_at) <= _SAME_END_TOLERANCE
    )


async def persist_actions(conn: Connection, actions: list[dict[str, Any]]) -> int:
    """Store new actions and link the ones they replace. Safe to retry.

    Args:
        conn: Open database connection.
        actions: Output of select_actions_to_insert().

    Returns:
        Number of actions processed.
    """
    async with conn.transaction():
        for action in actions:
            created_at = datetime.fromisoformat(action["created_at"])
            await conn.execute(
                INSERT_ACTION_SQL,
                action["id"],
                action["account_id"],
                action["account_domain"],
                action["action_type"],
                action["priority"],
                action["rationale"],
                json.dumps(action["triggered_by"]),
                action["fatigue_score"],
                action["intent_score"],
                action["churn_probability"],
                datetime.fromisoformat(action["expires_at"]),
                created_at,
                action.get("playbook_version", 0),
            )
            await conn.execute(
                SUPERSEDE_ACTIONS_SQL, action["id"], action["account_id"], created_at
            )
    return len(actions)
