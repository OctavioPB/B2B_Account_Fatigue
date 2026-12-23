"""Tests for orchestrator.repository — conflict selection and persistence."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest

from orchestrator.models import ActionType, NextBestAction
from orchestrator.repository import (
    INSERT_ACTION_SQL,
    SUPERSEDE_ACTIONS_SQL,
    persist_actions,
    select_actions_to_insert,
)

_NOW = datetime(2024, 7, 1, 12, 0, 0, tzinfo=UTC)
_END = _NOW + timedelta(days=5)


def _decision(action_type: ActionType, ends_at: datetime | None = None) -> dict:
    return NextBestAction(
        account_id="acct-1",
        account_domain="acme.com",
        action_type=action_type,
        rationale="test",
        created_at=_NOW,
        ends_at=ends_at,
    ).to_dict()


def _existing(action_type: ActionType, expires_at: datetime = _END) -> dict[str, dict]:
    return {
        "acct-1": {
            "action_type": action_type.value,
            "is_active": True,
            "expires_at": expires_at,
        }
    }


class TestSelectActionsToInsert:
    def test_first_action_is_selected_with_an_id(self):
        selected = select_actions_to_insert([_decision(ActionType.NURTURE)], {})
        assert len(selected) == 1
        assert selected[0]["id"]

    @pytest.mark.parametrize("seconds", [-1, 0, 1])
    def test_same_cooldown_is_not_repeated(self, seconds):
        decision = _decision(ActionType.COOLDOWN, _END + timedelta(seconds=seconds))
        assert select_actions_to_insert([decision], _existing(ActionType.COOLDOWN)) == []

    def test_longer_cooldown_replaces_shorter(self):
        decision = _decision(ActionType.COOLDOWN, _END + timedelta(days=25))
        assert len(select_actions_to_insert([decision], _existing(ActionType.COOLDOWN))) == 1

    def test_protected_action_is_kept(self):
        decision = _decision(ActionType.NURTURE)
        assert select_actions_to_insert([decision], _existing(ActionType.DEAL_REVIEW)) == []


class _FakeConnection:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    @asynccontextmanager
    async def transaction(self):
        yield

    async def execute(self, query: str, *args: object) -> str:
        self.calls.append((query, *args))
        return "OK"


async def test_replaced_actions_point_to_the_new_one():
    conn = _FakeConnection()
    actions = select_actions_to_insert([_decision(ActionType.NURTURE)], {})

    assert await persist_actions(conn, actions) == 1

    insert, supersede = conn.calls
    assert insert[0] == INSERT_ACTION_SQL
    assert insert[1] == actions[0]["id"]
    assert supersede == (SUPERSEDE_ACTIONS_SQL, actions[0]["id"], "acct-1", _NOW)
