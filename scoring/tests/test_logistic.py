"""Calibration, ranges, drift and the stored form of the logistic model."""

from __future__ import annotations

import numpy as np
import pytest

from scoring.churn.hazard import HAZARD_NAMES, hazard_row, time_to_loss
from scoring.churn.model import ChurnPredictor
from scoring.evaluation.harness import EvaluationHarness, calibration
from scoring.intent.features import FeatureEngineer
from scoring.logistic import LogisticModel
from scoring.models import FEATURE_NAMES, AccountFeatureVector, MemberEngagementRow
from scoring.uncertainty import assess

NAMES = ["total_signals_30d", "velocity_7d"]


def rare(n=6000, seed=0):
    """An event that happens in about 8% of the rows. Counts vary by chance."""
    rng = np.random.default_rng(seed)
    rate = rng.gamma(2, 10, n)
    x = np.column_stack([rng.poisson(rate), rng.normal(size=n)])
    p = 1 / (1 + np.exp(1.2 + 0.08 * rate - 0.5 * x[:, 1]))
    return x.astype(float), (rng.random(n) < p).astype(int), p


def test_probabilities_mean_what_they_say():
    x, y, _ = rare()
    model = LogisticModel.train(x[:4000], y[:4000], names=NAMES)
    p = model.predict_proba(x[4000:])[:, 1]
    assert p.mean() == pytest.approx(y[4000:].mean(), abs=0.015)
    assert calibration(y[4000:], p)[1] < 0.03


def test_ranges_hold_the_true_probability():
    """Averaged over data sets, because one set of weights moves all its ranges together."""
    inside = []
    for seed in range(12):
        x, y, truth = rare(5000, seed)
        model = LogisticModel.train(x[:4000], y[:4000], names=NAMES)
        low, high = model.predict_range(x[4000:])
        inside.append(np.mean((low <= truth[4000:]) & (truth[4000:] <= high)))
    assert 0.72 <= np.mean(inside) <= 0.88


def test_few_events_give_a_wider_range():
    x, y, _ = rare()
    model = LogisticModel.train(x, y, names=NAMES)
    # Few events say less about the rate than many
    few, many = model.predict_range(np.array([[2.0, 0.0], [80.0, 0.0]]))
    logit = np.log(many / (1 - many)) - np.log(few / (1 - few))
    assert (few < many).all()
    assert (logit > 0).all()


def test_stored_form(tmp_path):
    x, y, _ = rare(500)
    model = LogisticModel.train(x, y, names=NAMES)
    path = str(tmp_path / "m.json")
    model.save(path)
    assert np.allclose(LogisticModel.load(path, NAMES).predict_proba(x), model.predict_proba(x))
    with pytest.raises(ValueError, match="other features"):
        LogisticModel.load(path, FEATURE_NAMES)


def test_drift():
    x, y, _ = rare()
    model = LogisticModel.fit(x[:3000], y[:3000], names=NAMES)
    assert max(model.drift(x[3000:]).values()) < 0.05
    changed = x[3000:] * [3, 1]
    assert model.drift(changed)["total_signals_30d"] > 0.25
    assert model.drift(changed)["velocity_7d"] < 0.05


def test_harness_reports_calibration_and_segments():
    x, y, _ = rare(2000)
    model = LogisticModel.fit(x, y, names=NAMES)
    segments = np.where(np.arange(2000) < 1995, "SMB", "ENTERPRISE").astype(object)
    harness = EvaluationHarness("m", data_source="SYNTHETIC")
    result = harness.evaluate(model, x, y, segments)
    text = harness.report(result)
    assert "on SYNTHETIC data" in text
    assert "Segment SMB" in text
    assert result.brier < 0.1
    assert sum(c["rows"] for c in result.calibration_curve) == 2000


class TestTimeToLoss:
    def test_probability_rises_with_time_and_with_the_hazard(self):
        rng = np.random.default_rng(0)
        features = np.zeros((4000, len(FEATURE_NAMES)))
        features[:, 7] = rng.integers(0, 5, 4000)
        weeks = rng.integers(0, 40, 4000)
        rows = np.array([hazard_row(list(f), w) for f, w in zip(features, weeks, strict=True)])
        lost = rng.random(4000) < 0.01 + 0.03 * features[:, 7]
        model = LogisticModel.fit(rows, lost.astype(int), names=HAZARD_NAMES)
        calm = time_to_loss(model, [0.0] * len(FEATURE_NAMES), 3)
        bad = [0.0] * len(FEATURE_NAMES)
        bad[7] = 4.0
        risky = time_to_loss(model, bad, 3)
        within = risky["within_weeks"]
        assert within["4"] < within["8"] < within["12"]
        assert calm["within_weeks"]["12"] < within["4"] + 0.2
        assert within["12"] == pytest.approx(1 - (1 - 0.13) ** 12, abs=0.1)
        assert risky["median_week"] < 10


class TestEvidence:
    def _vector(self, **values):
        return AccountFeatureVector("a", "x.com", **values)

    def test_status(self):
        def group(value):
            return value >= 0.5

        rich = self._vector(total_signals_30d=80, unique_members_30d=4, days_since_last_signal=1)
        poor = self._vector(total_signals_30d=2, unique_members_30d=1, days_since_last_signal=4)
        assert assess(rich, 0.6, 0.8, group)["status"] == "enough"
        assert assess(rich, 0.4, 0.6, group)["status"] == "borderline"
        found = assess(poor, 0.3, 0.7, group)
        assert found["status"] == "insufficient"
        assert found["missing"] == ["FEW_SIGNALS", "FEW_ACTIVE_PEOPLE"]
        # Little data does not matter if every value in the range means the same
        assert assess(poor, 0.6, 0.9, group)["status"] == "enough"

    def test_a_silent_account_names_what_is_missing(self):
        predictor = ChurnPredictor()
        x, y, _ = rare(400)
        wide = np.zeros((400, len(FEATURE_NAMES)))
        wide[:, 2] = x[:, 0]
        predictor = ChurnPredictor.from_training_run(wide, y)
        breakdown = predictor.predict(self._vector(missing_role_groups=2)).signal_breakdown
        assert breakdown["trained_on"] == "SYNTHETIC"
        assert breakdown["evidence"]["missing"] == [
            "NO_RECENT_SIGNALS",
            "FEW_ACTIVE_PEOPLE",
            "ROLES_UNKNOWN",
        ]


def test_committee_gaps():
    from datetime import UTC, datetime

    now = datetime(2026, 12, 1, tzinfo=UTC)
    rows = [MemberEngagementRow(now, "m1", "MANAGER", 0.5, 3, 3.0, 0, 0)]
    vector = FeatureEngineer().compute("a", "x.com", [], rows, 3, now, frozenset({"VP", "MANAGER"}))
    gaps = (vector.missing_role_groups, vector.single_active_contact, vector.inactive_sponsor)
    assert gaps == (1, 1, 1)
