"""Tests that the published scoring reference matches the code."""

from __future__ import annotations

from scoring.churn.model import CHURN_RISK_THRESHOLDS, _classify_risk
from scoring.reference import DOC_PATH, render


def test_scoring_doc_is_current() -> None:
    assert DOC_PATH.read_text(encoding="utf-8") == render(), "Run: python -m scoring.reference"


def test_churn_thresholds_match_classifier() -> None:
    lower = 0.0
    for level, limit in CHURN_RISK_THRESHOLDS.items():
        assert _classify_risk(lower) == level
        lower = limit
