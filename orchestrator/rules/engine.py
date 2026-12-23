"""NBAOrchestrator — deterministic rules-based Next Best Action engine.

Decision tree mapping (FatigueScore × IntentScore × ChurnProbability) → NextBestAction.

Rule priority (first match wins):

  1. COOLDOWN        — fatigue HIGH or CRITICAL, or a cooldown lock still running
     → All outreach paused. Fatigue override supersedes all other signals.

  2. DEAL_REVIEW     — churn CRITICAL
     → Deal is imminently at risk. Immediate human review required regardless
       of intent level.

  3. EXEC_ESCALATION — churn HIGH
     → Deal drifting toward loss. Route to AE or VP for executive engagement.

  4. ACCELERATE      — intent ≥ 70 AND fatigue LOW AND churn LOW
     → All conditions optimal. Push cadence and volume.

  5. PRICING_TRIGGER — intent ≥ 70 AND fatigue LOW/MEDIUM AND churn LOW/MEDIUM
     → Buying committee is interested. Surface pricing/ROI content.

  6. RE_ENGAGE       — churn MEDIUM AND intent < 70
     → Account drifting. Personalized re-engagement before it deteriorates further.

  7. NURTURE         — default fallback
     → Low-pressure educational content; maintain relationship without pressure.

Missing scores are UNKNOWN (None), never a safe value. ACCELERATE and
PRICING_TRIGGER need all three scores.

FEATURE_RL_ORCHESTRATOR guard: the RL policy module is never invoked by this
engine. Any attempt to enable it requires the env var to be explicitly set to
"true" and will fail in production CI where the var is absent.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from orchestrator.models import (
    ActionType,
    NextBestAction,
    should_overwrite,
)
from scoring.fatigue.cooldown import COOLDOWN_TTL_SECONDS
from scoring.models import (
    AccountFatigueScore,
    ChurnPrediction,
    ChurnRiskLevel,
    CooldownEntry,
    FatigueSeverity,
    IntentScore,
)

if TYPE_CHECKING:
    from scoring.playbook import PlaybookVersion

logger = logging.getLogger(__name__)

# Minimum intent score considered "high intent" for PRICING_TRIGGER / ACCELERATE
_HIGH_INTENT_THRESHOLD = 70.0

# Shown in rationales and triggered_by when a score is missing
_UNKNOWN = "UNKNOWN"


class NBAOrchestrator:
    """Deterministic rules-based NBA orchestrator.

    Production code MUST use this class. The RL policy (orchestrator/rl/) is
    isolated behind the FEATURE_RL_ORCHESTRATOR=true flag and is never active
    in CI or production environments.

    Usage::

        orchestrator = NBAOrchestrator()
        action = orchestrator.decide(account_id, domain, fatigue, intent, churn)
    """

    def __init__(self, playbook: PlaybookVersion | None = None) -> None:
        """Create the engine.

        Args:
            playbook: The customer's settings. Built-in defaults if not given.
        """
        _assert_rl_flag_is_off()
        self._playbook_version = playbook.version if playbook else 0
        self._high_intent = (
            playbook.playbook.high_intent_score if playbook else _HIGH_INTENT_THRESHOLD
        )
        self._durations = playbook.playbook.pause_seconds if playbook else COOLDOWN_TTL_SECONDS

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def decide(
        self,
        account_id: str,
        account_domain: str,
        fatigue: AccountFatigueScore | None,
        intent: IntentScore | None,
        churn: ChurnPrediction | None,
        as_of: datetime | None = None,
        cooldown: CooldownEntry | None = None,
    ) -> NextBestAction:
        """Apply the decision tree and return a NextBestAction for one account.

        Args:
            account_id:      Account UUID string.
            account_domain:  Normalised company domain.
            fatigue:         Latest AccountFatigueScore, or None if unknown.
            intent:          Latest IntentScore, or None if unknown.
            churn:           Latest ChurnPrediction, or None if unknown.
            as_of:           Timestamp for the created_at field (defaults to UTC now).
            cooldown:        Active cooldown lock for the account, if any.

        Returns:
            NextBestAction (not yet persisted).
        """
        as_of = as_of or datetime.now(UTC)
        action_type, rationale, triggered_by = _apply_rules(
            fatigue, intent, churn, cooldown, self._high_intent
        )

        action = NextBestAction(
            account_id=account_id,
            account_domain=account_domain,
            action_type=action_type,
            rationale=rationale,
            triggered_by=triggered_by,
            fatigue_score=round(fatigue.score, 2) if fatigue else None,
            intent_score=round(intent.score, 2) if intent else None,
            churn_probability=round(churn.churn_probability, 4) if churn else None,
            created_at=as_of,
            playbook_version=self._playbook_version,
            ends_at=(
                _cooldown_end(fatigue, cooldown, as_of, self._durations)
                if action_type == ActionType.COOLDOWN
                else None
            ),
        )

        logger.debug(
            "NBA decided account=%s action=%s priority=%d",
            account_domain,
            action_type.value,
            action.priority,
        )
        return action

    def resolve(
        self,
        existing: NextBestAction | None,
        incoming: NextBestAction,
    ) -> NextBestAction:
        """Apply conflict resolution: return the action that should be active.

        If existing is None or the incoming action should overwrite it, returns
        incoming (with existing deactivated by the caller).

        If the existing protected action blocks the incoming one, returns existing
        unchanged so the caller knows not to create a new row.
        """
        if existing is None or should_overwrite(existing, incoming):
            return incoming
        logger.debug(
            "Conflict resolution: keeping existing %s over incoming %s for account=%s",
            existing.action_type.value,
            incoming.action_type.value,
            incoming.account_domain,
        )
        return existing


# ---------------------------------------------------------------------------
# Decision tree (module-level pure function — easy to unit-test directly)
# ---------------------------------------------------------------------------


def _apply_rules(
    fatigue: AccountFatigueScore | None,
    intent: IntentScore | None,
    churn: ChurnPrediction | None,
    cooldown: CooldownEntry | None = None,
    high_intent: float = _HIGH_INTENT_THRESHOLD,
) -> tuple[ActionType, str, list[str]]:
    """Return (action_type, rationale, triggered_by) for the given signal state.

    None means the score is unknown. An unknown score is never read as a good one.
    """
    sev = fatigue.severity.value if fatigue else _UNKNOWN
    clevel = churn.risk_level.value if churn else _UNKNOWN
    iscore = f"{intent.score:.1f}" if intent else _UNKNOWN

    # Rule 1: Fatigue override — all outreach paused
    if fatigue is not None and fatigue.is_over_threshold:
        return (
            ActionType.COOLDOWN,
            f"Account fatigue is {sev} (score {fatigue.score:.1f}) — "
            "all outreach paused to prevent permanent opt-out.",
            [f"fatigue_severity={sev}", f"fatigue_score={fatigue.score:.1f}"],
        )
    if cooldown is not None:
        return (
            ActionType.COOLDOWN,
            f"A {cooldown.severity.value} cooldown is still running (fatigue is now {sev}) — "
            "outreach stays paused until it ends.",
            [f"cooldown_severity={cooldown.severity.value}", f"fatigue_severity={sev}"],
        )

    # Rule 2: Churn critical — immediate human review
    if churn is not None and churn.risk_level == ChurnRiskLevel.CRITICAL:
        return (
            ActionType.DEAL_REVIEW,
            f"Churn probability is CRITICAL ({churn.churn_probability:.0%}) — "
            "deal requires immediate human review before any automated outreach.",
            ["churn_risk_level=CRITICAL", f"churn_probability={churn.churn_probability:.3f}"],
        )

    # Rule 3: Churn high — executive escalation
    if churn is not None and churn.risk_level == ChurnRiskLevel.HIGH:
        return (
            ActionType.EXEC_ESCALATION,
            f"Churn probability is HIGH ({churn.churn_probability:.0%}) — "
            "route to AE or VP for executive-to-executive engagement.",
            ["churn_risk_level=HIGH", f"churn_probability={churn.churn_probability:.3f}"],
        )

    # Rules 4 and 5 increase commercial pressure, so all three scores must be known.
    # Fatigue is LOW or MEDIUM and churn is LOW or MEDIUM at this point.
    if (
        fatigue is not None
        and churn is not None
        and intent is not None
        and intent.score >= high_intent
    ):
        signals = [
            f"intent_score={iscore}",
            f"fatigue_severity={sev}",
            f"churn_risk_level={clevel}",
        ]
        # Rule 4: All signals positive — accelerate cadence
        if fatigue.severity == FatigueSeverity.LOW and churn.risk_level == ChurnRiskLevel.LOW:
            return (
                ActionType.ACCELERATE,
                f"Intent is high ({iscore}), fatigue is LOW, churn is LOW — "
                "all signals positive; escalate outreach cadence.",
                signals,
            )
        # Rule 5: High intent with some friction — surface pricing content
        return (
            ActionType.PRICING_TRIGGER,
            f"Intent is high ({iscore}) with manageable fatigue ({sev}) — "
            "surface pricing and ROI content to advance the commercial conversation.",
            signals,
        )

    # Rule 6: Account drifting — personalised re-engagement
    if churn is not None and churn.risk_level == ChurnRiskLevel.MEDIUM:
        return (
            ActionType.RE_ENGAGE,
            f"Churn probability is MEDIUM ({churn.churn_probability:.0%}); intent is {iscore} "
            f"and fatigue is {sev} — personalised re-engagement sequence required.",
            [
                "churn_risk_level=MEDIUM",
                f"churn_probability={churn.churn_probability:.3f}",
                f"intent_score={iscore}",
                f"fatigue_severity={sev}",
            ],
        )

    # Rule 7: Default — nurture
    has_unknown = _UNKNOWN in (sev, iscore, clevel)
    reason = "Some scores are not available" if has_unknown else "No urgent signal detected"
    return (
        ActionType.NURTURE,
        f"{reason} (fatigue={sev}, intent={iscore}, churn={clevel}) — "
        "maintain relationship with low-pressure educational content.",
        [
            f"fatigue_severity={sev}",
            f"intent_score={iscore}",
            f"churn_risk_level={clevel}",
        ],
    )


def _cooldown_end(
    fatigue: AccountFatigueScore | None,
    cooldown: CooldownEntry | None,
    as_of: datetime,
    durations: dict[FatigueSeverity, int] = COOLDOWN_TTL_SECONDS,
) -> datetime:
    """Return when a COOLDOWN action ends: with the lock that enforces it.

    If fatigue calls for a longer pause than the current lock (or there is no
    lock yet), use the duration the lock will get when the fatigue pipeline sets it.
    """
    locked = durations[cooldown.severity] if cooldown else 0
    required = (
        durations[fatigue.severity] if fatigue is not None and fatigue.is_over_threshold else 0
    )
    seconds = cooldown.ttl_seconds if cooldown and locked >= required else required
    return as_of + timedelta(seconds=seconds)


# ---------------------------------------------------------------------------
# Feature flag guard
# ---------------------------------------------------------------------------


def _assert_rl_flag_is_off() -> None:
    """Raise RuntimeError if FEATURE_RL_ORCHESTRATOR is enabled.

    This guard runs at NBAOrchestrator instantiation time. Production code that
    instantiates NBAOrchestrator will fail fast if the flag is accidentally enabled
    without the RL policy having passed offline evaluation benchmarks.
    """
    flag = os.getenv("FEATURE_RL_ORCHESTRATOR", "false").strip().lower()
    if flag == "true":
        raise RuntimeError(
            "FEATURE_RL_ORCHESTRATOR=true is set but the RL policy has not passed "
            "offline evaluation benchmarks. NBAOrchestrator (rules engine) cannot "
            "be used alongside the RL flag. Either disable the flag or use the RL "
            "policy class directly via orchestrator.rl — see CLAUDE.md Hard Rule #4."
        )
