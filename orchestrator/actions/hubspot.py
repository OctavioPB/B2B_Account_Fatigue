"""Writes to HubSpot: a task for an accepted action, and each account's status."""

from __future__ import annotations

import html
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from ingestion.hubspot.client import HubSpotClient, HubSpotError
from orchestrator.models import ActionType
from storage.circuit_breakers import CircuitBreaker, get_circuit_breaker
from storage.tenancy import TenantDatabase

#: HubSpot's type id for "task to company"
TASK_TO_COMPANY = 192
_RECHECK_MISSING = timedelta(days=1)
_BATCH = 100

GROUP = {"name": "harmoni", "label": "harmoni"}
STATUS_PROPERTY = "harmoni_outreach_status"


def _property(name: str, label: str, kind: str, field: str, description: str) -> dict[str, Any]:
    return {
        "name": name,
        "label": label,
        "type": kind,
        "fieldType": field,
        "description": description,
    }


PROPERTIES: list[dict[str, Any]] = [
    {
        **_property(
            STATUS_PROPERTY,
            "Outreach status",
            "enumeration",
            "select",
            "Paused: do not enroll this company's contacts in sequences or workflows",
        ),
        "options": [
            {"label": "Available", "value": "AVAILABLE", "displayOrder": 0, "hidden": False},
            {"label": "Paused", "value": "PAUSED", "displayOrder": 1, "hidden": False},
        ],
    },
    _property("harmoni_paused_until", "Paused until", "datetime", "date", "End of the pause"),
    _property("harmoni_fatigue_score", "Account fatigue", "number", "number", "0 to 100"),
    _property("harmoni_next_action", "Recommended action", "string", "text", "Current action"),
    _property("harmoni_action_reason", "Reason", "string", "textarea", "Why it is recommended"),
]
_NAMES = [p["name"] for p in PROPERTIES]

ACTION_LABELS: dict[ActionType, str] = {
    ActionType.COOLDOWN: "Pause outreach",
    ActionType.DEAL_REVIEW: "Review the deal",
    ActionType.EXEC_ESCALATION: "Involve an executive",
    ActionType.PRICING_TRIGGER: "Discuss pricing",
    ActionType.ACCELERATE: "Move the deal forward",
    ActionType.RE_ENGAGE: "Re-engage the committee",
    ActionType.NURTURE: "Share useful content",
}
_TASK_TYPE = {
    ActionType.DEAL_REVIEW: "TODO",
    ActionType.EXEC_ESCALATION: "CALL",
}
_AGENT_TASK_DUE = timedelta(days=2)
_URGENT = (ActionType.DEAL_REVIEW, ActionType.EXEC_ESCALATION)


class HubSpotUnavailableError(HubSpotError):
    """HubSpot did not answer or had an internal error."""


async def protected(call: Any, breaker: CircuitBreaker | None = None) -> Any:
    """Await a HubSpot call through the circuit breaker.

    Only an outage counts as a failure. One customer's missing permission must not
    stop the others.
    """
    refused: list[Exception] = []

    async def _run() -> Any:
        try:
            return await call()
        except HubSpotError as exc:
            if exc.status is None or exc.status >= 500:
                raise HubSpotUnavailableError(str(exc), exc.status) from exc
            refused.append(exc)
        except Exception as exc:  # noqa: BLE001 - raised again below
            refused.append(exc)
        return None

    result = await (breaker or get_circuit_breaker("hubspot"))(_run)()
    if refused:
        raise refused[0]
    return result


async def find_companies(
    client: HubSpotClient, domains: list[str], properties: tuple[str, ...] = ()
) -> dict[str, list[dict[str, Any]]]:
    """Return the HubSpot companies of each domain."""
    found: dict[str, list[dict[str, Any]]] = {}
    for start in range(0, len(domains), _BATCH):
        chunk = domains[start : start + _BATCH]
        condition = {"propertyName": "domain", "operator": "IN", "values": chunk}
        for row in await client.search("companies", ("domain", *properties), [[condition]]):
            found.setdefault(str(row["properties"]["domain"]).lower(), []).append(row)
    return found


async def create_task(
    db: TenantDatabase, client: HubSpotClient, action_id: str, is_retry: bool, app_url: str
) -> str:
    """Create a task on the company for an accepted action. Returns the task's id.

    Raises:
        HubSpotError: If HubSpot has no company with the account's domain, or refuses.
    """
    async with db.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT n.account_domain, n.rationale, n.expires_at,
                   COALESCE(e.changed_to, n.action_type::text) AS action_type, e.actor,
                   ARRAY(SELECT d.alias_domain FROM domain_aliases d
                         WHERE d.canonical_domain = n.account_domain) AS aliases
            FROM next_best_actions n
            JOIN LATERAL (SELECT * FROM nba_events WHERE action_id = n.id
                          AND event_type IN ('ACCEPTED', 'CHANGED')
                          ORDER BY created_at DESC LIMIT 1) e ON TRUE
            WHERE n.id = $1::uuid
            """,
            action_id,
        )
    action = ActionType(row["action_type"])
    # The reference makes the task findable if HubSpot created it but the answer was lost
    subject = f"{ACTION_LABELS[action]}: {row['account_domain']} [harmoni {action_id[:8]}]"
    reason = "" if action == ActionType.COOLDOWN else f"{row['rationale']}\n\n"
    return await _task(
        client,
        [row["account_domain"], *row["aliases"]],
        {
            "hs_timestamp": str(int(row["expires_at"].timestamp() * 1000)),
            "hs_task_subject": subject,
            "hs_task_body": f"{reason}Accepted by {row['actor']}.\n"
            f"{app_url}/accounts/{row['account_domain']}",
            "hs_task_priority": "HIGH" if action in _URGENT else "MEDIUM",
            "hs_task_type": _TASK_TYPE.get(action, "EMAIL"),
        },
        is_retry,
    )


async def create_agent_task(
    db: TenantDatabase,
    client: HubSpotClient,
    proposal: dict[str, Any],
    is_retry: bool,
    app_url: str,
) -> str:
    """Create the task of an approved proposal. Returns the task's id."""
    domain, content = proposal["account_domain"], proposal["content"]
    async with db.acquire() as conn:
        aliases = await conn.fetch(
            "SELECT alias_domain FROM domain_aliases WHERE canonical_domain = $1", domain
        )
    due = datetime.now(UTC) + _AGENT_TASK_DUE
    lines = "\n".join(f"- {html.escape(item)}" for item in content["items"])
    return await _task(
        client,
        [domain, *(a["alias_domain"] for a in aliases)],
        {
            "hs_timestamp": str(int(due.timestamp() * 1000)),
            "hs_task_subject": f"{content['title']}: {domain} [harmoni {proposal['id'][:8]}]",
            "hs_task_body": f"{lines}\n\n{app_url}/accounts/{domain}",
            "hs_task_priority": "HIGH",
            "hs_task_type": "TODO",
        },
        is_retry,
    )


async def _task(
    client: HubSpotClient, domains: list[str], properties: dict[str, str], is_retry: bool
) -> str:
    """Create a task for the owner of the company, or find the one of a lost answer."""
    if is_retry:
        condition = {
            "propertyName": "hs_task_subject",
            "operator": "EQ",
            "value": properties["hs_task_subject"],
        }
        existing = await client.search("tasks", ("hs_task_subject",), [[condition]])
        if existing:
            return str(existing[0]["id"])
    companies = await find_companies(client, domains, ("hubspot_owner_id",))
    company = next((c for found in companies.values() for c in found), None)
    if company is None:
        raise HubSpotError(f"HubSpot has no company with the domain {domains[0]}", 404)
    owner = company["properties"].get("hubspot_owner_id")
    return await client.create(
        "tasks",
        {
            **properties,
            "hs_task_status": "NOT_STARTED",
            **({"hubspot_owner_id": owner} if owner else {}),
        },
        [
            {
                "to": {"id": company["id"]},
                "types": [
                    {
                        "associationCategory": "HUBSPOT_DEFINED",
                        "associationTypeId": TASK_TO_COMPANY,
                    }
                ],
            }
        ],
    )


_STATE_SQL = """
    SELECT a.id::text AS account_id, a.domain, f.score, p.paused_until,
           n.action_type::text AS action_type, n.rationale,
           ARRAY(SELECT d.alias_domain FROM domain_aliases d
                 WHERE d.canonical_domain = a.domain) AS aliases
    FROM accounts a
    LEFT JOIN LATERAL (SELECT score FROM account_fatigue_scores
                       WHERE account_id = a.id AND computed_at > $1::timestamptz - INTERVAL '1 day'
                       ORDER BY computed_at DESC LIMIT 1) f ON TRUE
    LEFT JOIN LATERAL (SELECT MAX(expires_at) AS paused_until FROM account_cooldowns
                       WHERE entity_type = 'account' AND entity_id = a.id
                         AND cleared_at IS NULL AND expires_at > $1) p ON TRUE
    LEFT JOIN LATERAL (SELECT action_type, rationale FROM next_best_actions
                       WHERE account_id = a.id AND is_active AND expires_at > $1
                       ORDER BY created_at DESC LIMIT 1) n ON TRUE
    -- The comparison group of a pilot works as before, without a status (ADR 0013)
    WHERE a.is_active AND NOT EXISTS (
        SELECT 1 FROM experiment_assignments x JOIN experiments e ON e.id = x.experiment_id
        WHERE x.account_id = a.id AND x.arm = 'CONTROL' AND e.ended_at IS NULL)
"""


def _state_of(row: Any) -> dict[str, str]:
    """Return the property values of an account. Empty text clears a value."""
    until = row["paused_until"]
    action = row["action_type"] and ActionType(row["action_type"])
    return {
        STATUS_PROPERTY: "PAUSED" if until else "AVAILABLE",
        "harmoni_paused_until": str(int(until.timestamp() * 1000)) if until else "",
        "harmoni_fatigue_score": "" if row["score"] is None else str(round(float(row["score"]))),
        "harmoni_next_action": ACTION_LABELS[action] if action else "",
        "harmoni_action_reason": row["rationale"] or "",
    }


async def publish_states(
    db: TenantDatabase, client: HubSpotClient, is_on: bool, now: datetime | None = None
) -> int:
    """Send the accounts whose status changed. Returns the number of companies updated.

    When the feature is turned off, the values are cleared: an old "Paused" would
    otherwise stop the customer's workflows forever.
    """
    now = now or datetime.now(UTC)
    async with db.acquire() as conn:
        rows = await conn.fetch(_STATE_SQL, now) if is_on else []
        shown = {
            r["account_id"]: r
            for r in await conn.fetch(
                """
                SELECT s.account_id::text, s.properties::text AS properties, s.companies,
                       s.pushed_at, a.domain,
                       ARRAY(SELECT d.alias_domain FROM domain_aliases d
                             WHERE d.canonical_domain = a.domain) AS aliases
                FROM hubspot_company_state s JOIN accounts a ON a.id = s.account_id
                """
            )
        }
    wanted: dict[str, tuple[list[str], dict[str, str] | None]] = {}
    for row in rows:
        state, old = _state_of(row), shown.get(row["account_id"])
        is_missing = old and not old["companies"] and old["pushed_at"] < now - _RECHECK_MISSING
        if old is None or is_missing or json.loads(old["properties"]) != state:
            wanted[row["account_id"]] = ([row["domain"], *row["aliases"]], state)
    current = {r["account_id"] for r in rows}
    for key, old in shown.items():
        if key not in current:
            wanted[key] = ([old["domain"], *old["aliases"]], None)
    if not wanted:
        return 0
    if is_on and not shown:
        await client.ensure_properties("companies", GROUP, PROPERTIES)

    updated = 0
    keys = list(wanted)
    for start in range(0, len(keys), _BATCH):
        part = keys[start : start + _BATCH]
        domains = list(dict.fromkeys(d for k in part for d in wanted[k][0]))
        companies = await find_companies(client, domains)
        ids = {k: [str(c["id"]) for d in wanted[k][0] for c in companies.get(d, [])] for k in part}
        cleared = dict.fromkeys(_NAMES, "")
        done = await client.update(
            "companies", {i: wanted[k][1] or cleared for k in part for i in ids[k]}
        )
        updated += len(done)
        async with db.transaction() as conn:
            for key in part:
                if not set(ids[key]) <= done:
                    continue  # not confirmed, so the next run sends it again
                shown_state = wanted[key][1]
                if shown_state is None:
                    await conn.execute(
                        "DELETE FROM hubspot_company_state WHERE account_id = $1::uuid", key
                    )
                    continue
                await conn.execute(
                    """
                    INSERT INTO hubspot_company_state VALUES ($1::uuid, $2::jsonb, $3, $4)
                    ON CONFLICT (account_id) DO UPDATE SET properties = EXCLUDED.properties,
                        companies = EXCLUDED.companies, pushed_at = EXCLUDED.pushed_at
                    """,
                    key,
                    json.dumps(shown_state),
                    len(ids[key]),
                    now,
                )
    return updated
