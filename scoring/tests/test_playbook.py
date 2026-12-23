"""Playbook limits, defaults and their effect on the engines."""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from orchestrator.models import ActionType
from orchestrator.rules.engine import NBAOrchestrator
from scoring.churn.model import _classify_risk
from scoring.fatigue.engine import FatigueScoreEngine, _classify_severity
from scoring.models import (
    AccountFatigueScore,
    ChurnPrediction,
    ChurnRiskLevel,
    FatigueSeverity,
    IntentScore,
)
from scoring.playbook import DEFAULT_PLAYBOOK, Playbook, PlaybookVersion


def _changed(path: str, value: object) -> dict:
    settings = copy.deepcopy(DEFAULT_PLAYBOOK.model_dump())
    *parents, last = path.split(".")
    target = settings
    for key in parents:
        target = target[key]
    target[last] = value
    return settings


class TestDefaults:
    def test_defaults_classify_like_the_engines(self):
        for score in range(101):
            assert DEFAULT_PLAYBOOK.severity(score) == _classify_severity(score)
            assert DEFAULT_PLAYBOOK.churn_risk(score / 100) == _classify_risk(score / 100)

    def test_json_round_trip(self):
        assert Playbook.model_validate_json(DEFAULT_PLAYBOOK.model_dump_json()) == DEFAULT_PLAYBOOK


class TestLimits:
    @pytest.mark.parametrize(
        ("path", "value"),
        [
            ("fatigue_thresholds.high", 80),  # above the safety limit
            ("fatigue_thresholds.medium", 45),
            ("pause_days.high", 1),
            ("pause_days.critical", 14),
            ("high_intent_score", 55),
            ("churn_thresholds.high", 0.75),
            ("role_weights.VP", 1.2),
            ("fatigue_weights.SMB.recency", 0.5),  # the total is no longer 1
            ("fatigue_weights.SMB", {"recency": 1}),
            ("unknown", 1),
        ],
    )
    def test_each_rule(self, path, value):
        settings = _changed(path, value)
        is_allowed = path in {"fatigue_thresholds.medium", "pause_days.critical"} or (
            path == "high_intent_score"
        )
        if is_allowed:
            Playbook.model_validate(settings)
        else:
            with pytest.raises(ValidationError):
                Playbook.model_validate(settings)

    def test_negative_signals_cannot_be_ignored(self):
        weights = {**DEFAULT_PLAYBOOK.fatigue_weights["SMB"]}
        weights["outreach_frequency"] += weights["negative_signal"]
        weights["negative_signal"] = 0
        with pytest.raises(ValidationError, match="negative_signal"):
            Playbook.model_validate(_changed("fatigue_weights.SMB", weights))

    def test_thresholds_must_rise(self):
        settings = _changed("fatigue_thresholds.high", 50)
        settings["fatigue_thresholds"]["medium"] = 50
        with pytest.raises(ValidationError, match="must rise"):
            Playbook.model_validate(settings)


class TestEffect:
    def test_threshold_changes_the_severity(self):
        strict = Playbook.model_validate(_changed("fatigue_thresholds.high", 40))
        assert strict.severity(45) == FatigueSeverity.HIGH
        # Without contacts, the score is low under every playbook
        score = FatigueScoreEngine(playbook=strict).compute("1", "acme.com", [])
        assert score.severity == FatigueSeverity.LOW

    def test_decision_uses_the_intent_threshold_and_records_the_version(self):
        strict = PlaybookVersion(3, Playbook.model_validate(_changed("high_intent_score", 90)))
        inputs = (
            AccountFatigueScore("1", "acme.com", 10, FatigueSeverity.LOW),
            IntentScore("1", "acme.com", 80, 0.9),
            ChurnPrediction("1", "acme.com", 0.1, ChurnRiskLevel.LOW),
        )
        assert NBAOrchestrator().decide("1", "a.com", *inputs).action_type == ActionType.ACCELERATE
        action = NBAOrchestrator(strict).decide("1", "a.com", *inputs)
        assert (action.action_type, action.playbook_version) == (ActionType.NURTURE, 3)

    def test_pause_lasts_as_long_as_the_playbook_says(self):
        longer = PlaybookVersion(1, Playbook.model_validate(_changed("pause_days.high", 10)))
        tired = AccountFatigueScore("1", "acme.com", 65, FatigueSeverity.HIGH)
        action = NBAOrchestrator(longer).decide("1", "acme.com", tired, None, None)
        assert (action.expires_at - action.created_at).days == 10
