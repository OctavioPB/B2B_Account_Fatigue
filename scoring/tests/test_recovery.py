"""The recovery model: decay, dates, ranges, learning and the acceptance test."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from scoring.recovery.evaluate import evaluate, learn_and_evaluate
from scoring.recovery.learn import fit, learn
from scoring.recovery.model import (
    GRID,
    HALF_LIFE_DAYS,
    WEEKLY_CONTACTS,
    Contact,
    RecoveryModel,
    contact_units,
    prior,
    quantile,
    relative_load,
)
from scoring.recovery.simulate import simulate

NOW = datetime(2026, 12, 1, tzinfo=UTC)
MODEL = RecoveryModel.built_in()


def contacts(count, days_ago=0.0, units=1.0):
    return [Contact(NOW - timedelta(days=days_ago), units)] * count


class TestForecast:
    def test_level_only_falls_without_contact(self):
        """The score before Sprint 11 rose while outreach was paused."""
        days = [NOW + timedelta(days=d) for d in range(60)]
        levels = [p[0] for p in MODEL.curve(contacts(12), days, "MID_MARKET")]
        assert levels == sorted(levels, reverse=True)
        assert levels[0] > 60
        assert levels[-1] < 5

    @pytest.mark.parametrize("segment", ["SMB", "MID_MARKET", "ENTERPRISE"])
    def test_usual_rate_settles_in_the_middle(self, segment):
        step = 7 / WEEKLY_CONTACTS[segment]
        history = [Contact(NOW - timedelta(days=i * step), 1.0) for i in range(100)]
        assert MODEL.forecast(history, NOW, segment, 30).level == pytest.approx(50, abs=6)

    def test_date_is_when_the_level_is_reached(self):
        history = contacts(15)
        found = MODEL.forecast(history, NOW, "MID_MARKET", 30)
        assert found.ready_low < found.ready_at < found.ready_high
        at_date = MODEL.forecast(history, found.ready_at, "MID_MARKET", 30)
        assert at_date.level == pytest.approx(30, abs=1.5)

    def test_quiet_account_is_ready_now(self):
        for history in (contacts(0), contacts(1, 40)):
            found = MODEL.forecast(history, NOW, "ENTERPRISE", 30)
            assert found.ready_at == found.ready_high == NOW

    def test_planned_contacts_move_the_date(self):
        history = contacts(8)
        before = MODEL.forecast(history, NOW, "MID_MARKET", 30)
        planned = [Contact(NOW + timedelta(days=2), 1.0)] * 6
        after = MODEL.forecast(history, NOW, "MID_MARKET", 30, planned=planned)
        assert after.level > before.level
        assert after.ready_at > before.ready_at + timedelta(days=2)

    def test_units(self):
        assert contact_units("PHONE", "CALL", True, "SMB") == 2
        assert contact_units("MEETING", "MEETING_HELD", True, "SMB") == 0
        assert contact_units("EMAIL", "EMAIL_REPLIED", False, "SMB") == 0
        assert contact_units("EMAIL", "BOUNCED", False, "SMB") == 0
        assert contact_units("EMAIL", "SPAM_REPORTED", False, "SMB") == 12

    def test_later_contacts_do_not_count_yet(self):
        future = [Contact(NOW + timedelta(days=5), 9.0)]
        (today, later) = MODEL.curve(future, [NOW, NOW + timedelta(days=6)], "SMB")
        assert today[0] == 0
        assert later[0] > 40

    def test_stored_form(self):
        model = RecoveryModel("x", MODEL.segments, {"a": prior("SMB")})
        copy = RecoveryModel.from_dict("x", model.to_dict())
        original = model.forecast(contacts(9), NOW, "SMB", 30, "a")
        assert copy.forecast(contacts(9), NOW, "SMB", 30, "a").level == pytest.approx(
            original.level, abs=0.1
        )
        with pytest.raises(ValueError, match="another grid"):
            RecoveryModel.from_dict("x", {**model.to_dict(), "grid": [1.0]})

    def test_load_is_relative_to_the_segment(self):
        assert (
            relative_load(contacts(4), NOW, "ENTERPRISE") > relative_load(contacts(4), NOW, "SMB")
        ).all()


class TestLearning:
    @pytest.mark.parametrize("truth", [6.0, 25.0])
    def test_finds_the_half_life(self, truth):
        data = simulate(half_life=truth, with_score=False)
        weights = learn(data, "x").model.segments["MID_MARKET"]
        found = quantile(GRID, weights, 0.5)
        assert abs(np.log(found / truth)) < abs(np.log(HALF_LIFE_DAYS["MID_MARKET"] / truth)) / 2

    def test_ranges_hold_the_true_half_life(self):
        """About 80% of the ranges must hold it if the truth varies like the prior."""
        rng = np.random.default_rng(1)
        inside = []
        for seed in range(40):
            truth = 10 * np.exp(0.37 * rng.standard_normal())
            data = simulate(25, 180, truth, seed=seed, with_score=False)
            weights = learn(data, "x").model.segments["MID_MARKET"]
            inside.append(quantile(GRID, weights, 0.1) <= truth <= quantile(GRID, weights, 0.9))
        assert 0.65 <= np.mean(inside) <= 0.95

    def test_little_data_keeps_the_built_in_values(self):
        learned = learn(simulate(5, 90, with_score=False), "x")
        assert "too little data" in learned.notes["MID_MARKET"]
        assert (learned.model.segments["MID_MARKET"] == prior("MID_MARKET")).all()
        assert learned.model.accounts == {}

    def test_no_effect_of_load_keeps_the_built_in_values(self):
        learned = learn(simulate(slope=0.0, with_score=False), "x")
        assert "do not clearly fall" in learned.notes["MID_MARKET"]

    def test_an_account_moves_only_as_far_as_its_replies_support(self):
        data = simulate(60, with_score=False)
        # One account with a much shorter half-life, and one with almost no history
        fast = simulate(1, half_life=2.5, slope=3.0, seed=5, with_score=False)
        few = fast.where(np.arange(len(fast)) < 5)
        few.account[:] = "few"
        fast.account[:] = "fast"
        parts = [
            np.concatenate([getattr(d, name) for d in (data, fast, few)])
            for name in data.__dataclass_fields__
        ]
        model = learn(type(data)(*parts), "x").model
        median = {
            key: quantile(GRID, w, 0.5)
            for key, w in {**model.accounts, "segment": model.segments["MID_MARKET"]}.items()
        }
        assert median["fast"] < median["segment"]
        assert abs(median["few"] - median["segment"]) < abs(median["fast"] - median["segment"])

    def test_fit_without_any_reply_is_finite(self):
        result = fit(np.linspace(0, 1, 50), np.zeros(50), np.array(["a", "b"] * 25))
        assert np.isfinite([result.intercept, result.slope, result.evidence]).all()


class TestAcceptance:
    def test_a_better_model_is_accepted(self):
        learned, result = learn_and_evaluate(simulate(half_life=6, seed=2), "SYNTHETIC", "x")
        assert result.is_accepted, result.problems
        assert result.reply_gain_low is not None and result.reply_gain_low > 0
        assert result.coverage is not None and 0.75 <= result.coverage <= 0.85
        assert result.to_dict()["data_source"] == "SYNTHETIC"
        assert len(learned.model.accounts) > 50

    def test_a_useless_model_is_refused(self):
        data = simulate(slope=0.0, seed=1)
        result = evaluate(data, "SYNTHETIC")
        assert not result.is_accepted

    def test_too_little_later_data_is_not_enough(self):
        result = evaluate(simulate(10, 120), "TENANT")
        assert not result.is_accepted
        assert result.reply_gain is None
        assert any("accounts" in p for p in result.problems)
        empty = simulate(1, 10)
        assert not evaluate(empty, "TENANT").is_accepted
