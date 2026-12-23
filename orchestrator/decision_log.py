"""Records decisions, responses and outcomes (ADR 0012). Every table is append-only."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from orchestrator.models import PROTECTED_ACTION_TYPES, ActionType, NextBestAction
from scoring.models import AccountFatigueScore, ChurnPrediction, CooldownEntry, IntentScore

HORIZONS = (7, 30, 90)
# Late CRM updates are included before an outcome is final
_SETTLING_TIME = timedelta(days=2)

RESPONSES = ("ACCEPTED", "CHANGED", "REJECTED")
REJECTION_REASONS = (
    "WRONG_TIMING",
    "ALREADY_DONE",
    "MISSING_CONTEXT",
    "WRONG_DATA",
    "DISAGREE",
)

# In a state where the rules choose the key, these actions are acceptable too.
# Actions that protect an account or need a person's judgement have no alternative.
_ALTERNATIVES: dict[ActionType, tuple[ActionType, ...]] = {
    ActionType.ACCELERATE: (ActionType.PRICING_TRIGGER, ActionType.NURTURE),
    ActionType.PRICING_TRIGGER: (ActionType.NURTURE,),
    ActionType.RE_ENGAGE: (ActionType.NURTURE,),
    ActionType.NURTURE: (ActionType.RE_ENGAGE,),
}


def eligible_actions(rule_choice: ActionType) -> tuple[ActionType, ...]:
    """Return the acceptable actions for the state in which the rules choose this one."""
    return (rule_choice, *_ALTERNATIVES.get(rule_choice, ()))


def rule_id(action: NextBestAction) -> str:
    """Return a stable name for the rule that produced an action."""
    if action.action_type == ActionType.COOLDOWN:
        is_running = any(t.startswith("cooldown_severity") for t in action.triggered_by)
        return "pause_running" if is_running else "fatigue_limit"
    return {
        ActionType.DEAL_REVIEW: "churn_critical",
        ActionType.EXEC_ESCALATION: "churn_high",
        ActionType.ACCELERATE: "high_intent_all_clear",
        ActionType.PRICING_TRIGGER: "high_intent_some_friction",
        ActionType.RE_ENGAGE: "churn_medium",
        ActionType.NURTURE: "default",
    }[action.action_type]


def decision_inputs(
    fatigue: AccountFatigueScore | None,
    intent: IntentScore | None,
    churn: ChurnPrediction | None,
    pause: CooldownEntry | None,
) -> dict[str, Any]:
    """Return everything the rules used, in a form that can be replayed."""
    return {
        "fatigue": fatigue
        and {
            "score": fatigue.score,
            "severity": fatigue.severity.value,
            "computed_at": fatigue.computed_at.isoformat(),
            "segment": fatigue.account_segment,
            "components": {c.name: c.score for c in fatigue.components},
        },
        "intent": intent
        and {
            "score": intent.score,
            "confidence": intent.confidence,
            "model_version": intent.model_version,
            "computed_at": intent.computed_at.isoformat(),
        },
        "churn": churn
        and {
            "probability": churn.churn_probability,
            "risk_level": churn.risk_level.value,
            "model_version": churn.model_version,
            "computed_at": churn.computed_at.isoformat(),
        },
        "pause": pause and {"severity": pause.severity.value, "seconds_left": pause.ttl_seconds},
    }


async def record_decisions(
    conn: Any, actions: list[dict[str, Any]], inputs: dict[str, dict[str, Any]]
) -> None:
    """Record the new actions.

    Args:
        conn: A tenant connection, in the transaction that stored the actions.
        actions: Output of select_actions_to_insert(). ``selection`` is present if the
            action was not simply the choice of the rules.
        inputs: Output of decision_inputs() per account id.
    """
    rows = []
    for data in actions:
        action = NextBestAction.from_dict(data)
        selection = data.get("selection") or {
            "policy": "rules",
            "eligible": [a.value for a in eligible_actions(action.action_type)],
            "probability": 1.0,
            "rule_id": rule_id(action),
        }
        rows.append(
            (
                data["id"],
                action.account_id,
                action.account_domain,
                action.created_at,
                selection["policy"],
                selection["rule_id"],
                action.playbook_version,
                json.dumps(inputs[action.account_id]),
                selection["eligible"],
                action.action_type.value,
                selection["probability"],
            )
        )
    await conn.executemany(
        """
        INSERT INTO nba_decisions (action_id, account_id, account_domain, decided_at, policy,
            rule_id, playbook_version, inputs, eligible_actions, chosen_action,
            selection_probability)
        VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6, $7, $8::jsonb, $9, $10, $11::float8::numeric)
        ON CONFLICT (action_id) DO NOTHING
        """,
        rows,
    )


async def record_event(
    conn: Any,
    action_id: str,
    event_type: str,
    actor: str,
    user_id: str | None = None,
    reason: str | None = None,
    changed_to: str | None = None,
) -> None:
    """Add an event to an action."""
    await conn.execute(
        """
        INSERT INTO nba_events (action_id, event_type, actor, user_id, reason, changed_to)
        VALUES ($1::uuid, $2, $3, $4::uuid, $5, $6) ON CONFLICT DO NOTHING
        """,
        action_id,
        event_type,
        actor,
        user_id,
        reason,
        changed_to,
    )


class UnknownActionError(LookupError):
    """There is no such action."""


class ResponseError(RuntimeError):
    """The response does not fit the action's state."""


async def respond(
    conn: Any,
    action_id: str,
    event_type: str,
    actor: str,
    user_id: str | None = None,
    reason: str | None = None,
    changed_to: str | None = None,
) -> None:
    """Record a response, from the dashboard or from Slack.

    Raises:
        UnknownActionError: If the action does not exist.
        ResponseError: If the action ended or cannot be changed that way.
    """
    action = await conn.fetchrow(
        """
        SELECT action_type::text AS action_type, is_active AND expires_at > NOW() AS is_current
        FROM next_best_actions WHERE id = $1::uuid
        """,
        action_id,
    )
    if action is None:
        raise UnknownActionError("Action not found")
    if not action["is_current"] and event_type != "EXECUTED":
        raise ResponseError("This action is no longer current")
    if event_type == "CHANGED":
        if ActionType(action["action_type"]) in PROTECTED_ACTION_TYPES:
            raise ResponseError("A pause or a deal review cannot be changed")
        if changed_to == action["action_type"]:
            raise ResponseError("This is already the action")
    await record_event(conn, action_id, event_type, actor, user_id, reason, changed_to)


async def record_expirations(conn: Any, as_of: datetime) -> None:
    """Mark the actions that ended without a response."""
    await conn.execute(
        """
        INSERT INTO nba_events (action_id, event_type, actor, created_at)
        SELECT n.id, 'EXPIRED', 'harmoni', n.expires_at FROM next_best_actions n
        WHERE n.expires_at BETWEEN $1::timestamptz - INTERVAL '7 days' AND $1
          AND n.superseded_by IS NULL
          AND NOT EXISTS (SELECT 1 FROM nba_events e WHERE e.action_id = n.id
                          AND e.event_type IN ('ACCEPTED', 'CHANGED', 'REJECTED', 'EXECUTED'))
        ON CONFLICT DO NOTHING
        """,
        as_of,
    )


async def record_outcomes(conn: Any, as_of: datetime) -> int:
    """Compute the outcomes whose period has ended. Returns how many were added."""
    added = 0
    for days in HORIZONS:
        status = await conn.execute(
            """
            INSERT INTO account_outcomes (action_id, account_id, horizon_days, replied, met,
                                          stage_changed, opted_out, won, lost, computed_at)
            SELECT d.action_id, d.account_id, $1::int, t.replied, t.met, s.stage_changed,
                   t.opted_out, s.won, s.lost, $2
            FROM nba_decisions d
            CROSS JOIN LATERAL (
                SELECT COALESCE(BOOL_OR(touch_type IN ('EMAIL_REPLIED', 'SOCIAL_REPLIED',
                                                       'CALL_RECEIVED')), FALSE) AS replied,
                       COALESCE(BOOL_OR(touch_type = 'MEETING_HELD'), FALSE) AS met,
                       COALESCE(BOOL_OR(touch_type IN ('UNSUBSCRIBED', 'SPAM_REPORTED')), FALSE)
                           AS opted_out
                FROM fct_outreach_touch
                WHERE account_id = d.account_id AND occurred_at > d.decided_at
                  AND occurred_at <= d.decided_at + make_interval(days => $1)
            ) t
            CROSS JOIN LATERAL (
                -- A deal's first known state is not a change
                SELECT COALESCE(BOOL_OR(stage <> previous_stage), FALSE) AS stage_changed,
                       COALESCE(BOOL_OR(result = 'WON' AND previous_result = 'OPEN'), FALSE) AS won,
                       COALESCE(BOOL_OR(result = 'LOST' AND previous_result = 'OPEN'), FALSE)
                           AS lost
                FROM (SELECT occurred_at, stage, result,
                             LAG(stage) OVER w AS previous_stage,
                             LAG(result) OVER w AS previous_result
                      FROM deals WHERE account_id = d.account_id AND stage IS NOT NULL
                      WINDOW w AS (PARTITION BY crm_source, external_id ORDER BY occurred_at)) x
                WHERE occurred_at > d.decided_at
                  AND occurred_at <= d.decided_at + make_interval(days => $1)
            ) s
            WHERE d.decided_at + make_interval(days => $1) <= $3
              AND NOT EXISTS (SELECT 1 FROM account_outcomes o
                              WHERE o.action_id = d.action_id AND o.horizon_days = $1)
            ON CONFLICT DO NOTHING
            """,
            days,
            as_of,
            as_of - _SETTLING_TIME,
        )
        added += int(status.split()[-1])
    return added
