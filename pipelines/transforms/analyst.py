"""Playbook Analyst: once a month, one proposal for a better setting.

It studies which recommendations people rejected, runs past decisions again with other
settings and proposes the change that would have avoided the most rejections. Fixed rules
and no model, because every number can be computed exactly. A person decides (ADR 0014).
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError

from agents.evidence import Item
from agents.proposals import Kind, PlaybookContent, Proposal
from agents.records import load_settings, store_proposals
from orchestrator.rules.engine import NBAOrchestrator
from pipelines.replay import replay_decision
from scoring.playbook import Playbook, PlaybookVersion, load_playbook, with_setting
from storage.tenancy import TenantDatabase

WORKFLOW = "PLAYBOOK_ANALYST"
VERSION = "playbook-analyst-1"
PERIOD = timedelta(days=90)
_EVERY = timedelta(days=25)
#: Rejections that say the recommendation itself was wrong. Others are about the data
_REASONS = ("WRONG_TIMING", "DISAGREE")
#: Small steps, so one change can be judged before the next
STEPS: dict[str, tuple[float, ...]] = {
    "fatigue_thresholds.medium": (-10, -5, 5, 10),
    "fatigue_thresholds.high": (-10, -5, 5, 10),
    "churn_thresholds.medium": (-0.1, -0.05, 0.05, 0.1),
    "churn_thresholds.high": (-0.1, -0.05, 0.05, 0.1),
    "high_intent_score": (-10, -5, 5, 10),
}
MIN_AVOIDED = 5
#: Avoided rejections per accepted recommendation that would also be different
MIN_RATIO = 3


def _setting(playbook: Playbook, path: str) -> float:
    node: Any = playbook.model_dump()
    for key in path.split("."):
        node = node[key]
    return float(node)


def candidates(current: PlaybookVersion) -> list[tuple[str, float, Playbook]]:
    """Return the allowed changes of one setting, smallest first."""
    found = []
    for path, steps in STEPS.items():
        for step in sorted(steps, key=abs):
            value = round(_setting(current.playbook, path) + step, 4)
            try:
                found.append((path, value, with_setting(current.playbook, path, value)))
            except ValidationError:  # outside the limits, or thresholds out of order
                continue
    return found


def best_change(
    rows: list[dict[str, Any]], current: PlaybookVersion, refused: set[tuple[str, float]]
) -> PlaybookContent | None:
    """Return the change that fits past responses best, or None if none is clear.

    Args:
        rows: Decisions with a response. ``response`` is ``rejected`` or ``accepted``.
        current: The playbook in use.
        refused: Changes that a person rejected lately.
    """
    before = [replay_decision(r, current) for r in rows]
    best: PlaybookContent | None = None
    for path, value, playbook in candidates(current):
        if (path, value) in refused:
            continue
        version = PlaybookVersion(current.version, playbook)
        rules = NBAOrchestrator(version)
        changed = [
            r["response"]
            for r, old in zip(rows, before, strict=True)
            if replay_decision(r, version, rules) != old
        ]
        avoided, lost = changed.count("rejected"), changed.count("accepted")
        if avoided < MIN_AVOIDED or avoided < MIN_RATIO * lost:
            continue
        if best is None or avoided - lost > best.rejected_avoided - best.accepted_lost:
            best = PlaybookContent(
                base_version=current.version,
                path=path,
                before=_setting(current.playbook, path),
                after=value,
                decisions=len(rows),
                rejected_avoided=avoided,
                accepted_lost=lost,
                evidence=[],
            )
    return best


async def run_analyst(db: TenantDatabase, as_of: datetime) -> dict[str, int]:
    """Study a tenant's responses and propose at most one change."""
    async with db.transaction() as conn:
        settings = await load_settings(conn)
        if not settings["is_enabled"] or settings["levels"][Kind.PLAYBOOK_CHANGE.value] == 0:
            return {"studied": 0, "proposed": 0}
        is_done = await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM agent_runs WHERE workflow = $1 "
            "AND created_at > $2::timestamptz - $3::interval)",
            WORKFLOW,
            as_of,
            _EVERY,
        )
        if is_done:
            return {"studied": 0, "proposed": 0}
        current = await load_playbook(conn)
        rows = await _responses(conn, as_of)
        refused = {
            (r["path"], float(r["after"]))
            for r in await conn.fetch(
                "SELECT a.content ->> 'path' AS path, a.content ->> 'after' AS after "
                "FROM agent_approvals a JOIN agent_proposals p ON p.id = a.proposal_id "
                "WHERE p.kind = 'PLAYBOOK_CHANGE' AND a.decision = 'REJECTED' "
                "AND a.created_at > $1::timestamptz - INTERVAL '180 days'",
                as_of,
            )
        }
        change = best_change([r for r in rows if r["response"]], current, refused)
        items = _evidence(rows, change, as_of)
        proposals = []
        if change:
            change = change.model_copy(update={"evidence": [i.id for i in items]})
            proposals.append(Proposal(Kind.PLAYBOOK_CHANGE, change))
        run_id = await conn.fetchval(
            """
            INSERT INTO agent_runs (workflow, version, requested_by, state, output, created_at,
                                    started_at, finished_at, expires_at)
            VALUES ($1, $2, 'harmoni', 'completed', $3::jsonb, $4, $4, $4, $4) RETURNING id::text
            """,
            WORKFLOW,
            VERSION,
            json.dumps({"status": "proposal" if change else "no_clear_change"}),
            as_of,
        )
        await conn.execute(
            "INSERT INTO agent_steps (run_id, name, state, output, finished_at) "
            "VALUES ($1::uuid, 'collect', 'done', $2::jsonb, NOW())",
            run_id,
            json.dumps({"items": [asdict(i) for i in items]}),
        )
        proposed = await store_proposals(conn, run_id, proposals)
    return {"studied": len(rows), "proposed": proposed}


async def _responses(conn: Any, as_of: datetime) -> list[dict[str, Any]]:
    """Return the decisions with a person's last response."""
    rows = await conn.fetch(
        """
        SELECT d.account_id, d.account_domain, d.decided_at, d.rule_id, d.chosen_action,
               d.inputs::text AS inputs, e.event_type, e.reason
        FROM nba_decisions d
        JOIN LATERAL (SELECT event_type, reason FROM nba_events
                      WHERE action_id = d.action_id AND created_at <= $1
                        AND event_type IN ('ACCEPTED', 'CHANGED', 'REJECTED')
                      ORDER BY created_at DESC LIMIT 1) e ON TRUE
        -- A varied action was not the choice of the settings
        WHERE d.decided_at > $1::timestamptz - $2::interval
          AND d.chosen_action = d.eligible_actions[1]
        ORDER BY d.decided_at
        """,
        as_of,
        PERIOD,
    )
    result = []
    for r in rows:
        response = None
        if r["event_type"] == "ACCEPTED":
            response = "accepted"
        elif r["event_type"] == "REJECTED" and r["reason"] in _REASONS:
            response = "rejected"
        result.append({**dict(r), "inputs": json.loads(r["inputs"]), "response": response})
    return result


def _words(name: str) -> str:
    return name.replace("_", " ").lower()


def _evidence(
    rows: list[dict[str, Any]], change: PlaybookContent | None, as_of: datetime
) -> list[Item]:
    texts = [f"{len(rows)} recommendations got a response in the last {PERIOD.days} days"]
    rejected = Counter(
        (r["chosen_action"], r["reason"]) for r in rows if r["event_type"] == "REJECTED"
    )
    texts += [
        f"{count} times {_words(action)} was rejected: {_words(reason)}"
        for (action, reason), count in rejected.most_common(5)
    ]
    if change:
        texts.append(
            f"With the new value, {change.rejected_avoided} rejected and {change.accepted_lost} "
            f"accepted recommendations would have been different"
        )
    date = as_of.date().isoformat()
    return [Item(f"E{i}", text, date, "nba_events", []) for i, text in enumerate(texts, 1)]
