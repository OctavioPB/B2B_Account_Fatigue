"""Fatigue component calculators for the Account Fatigue Score engine.

Each calculator is a single-responsibility class with one public method:
    compute(outreach_rows, as_of) -> ComponentResult

The five components and their fatigue signals:

1. OutreachFrequencyCalculator  — messages sent per week vs. segment baseline.
2. EngagementDecayCalculator    — falling open/click/reply rate, or none at all.
3. NegativeSignalCalculator     — unsubscribes, spam reports, bounces.
4. ContactConcentrationCalculator — over-reliance on a single committee member.
5. RecencyCalculator            — how long outreach has gone without a meaningful reply.

All scores are on a 0–100 scale (higher = more fatigue contributed).

Invariant: with no new events, no component increases as time passes. Ratio
components therefore use windows that end at the last send, not at ``as_of``.
A window ending at ``as_of`` loses its oldest sends during a pause, which shifts
the ratio and makes a resting account look more fatigued.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from scoring.models import OutreachDaySummary

# ---------------------------------------------------------------------------
# ComponentResult — return type for all calculators
# ---------------------------------------------------------------------------


@dataclass
class ComponentResult:
    """Output of one fatigue dimension calculator."""

    score: float  # 0.0–100.0
    breakdown: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Shared window helpers
# ---------------------------------------------------------------------------

# Outreach older than this no longer contributes to any component.
_ACTIVE_WINDOW_DAYS = 30


def _last_send_date(
    outreach_rows: list[OutreachDaySummary],
    as_of: datetime,
) -> datetime | None:
    """Return the most recent date with at least one send, or None."""
    return max(
        (r.sent_date for r in outreach_rows if r.sent_count > 0 and r.sent_date <= as_of),
        default=None,
    )


def _rows_in_window(
    outreach_rows: list[OutreachDaySummary],
    end: datetime,
    *,
    from_days: float,
    to_days: float = 0.0,
) -> list[OutreachDaySummary]:
    """Return rows dated within (end - from_days, end - to_days]."""
    start = end - timedelta(days=from_days)
    stop = end - timedelta(days=to_days)
    return [r for r in outreach_rows if start < r.sent_date <= stop]


# ---------------------------------------------------------------------------
# 1. Outreach Frequency Calculator
# ---------------------------------------------------------------------------

# Weekly send-rate baselines (messages per week) per account segment.
_FREQUENCY_BASELINES: dict[str, float] = {
    "ENTERPRISE": 2.0,
    "MID_MARKET": 4.0,
    "SMB": 6.0,
    "DEFAULT": 4.0,
}

# At this many times the baseline, score saturates at 100.
_FREQUENCY_SATURATION_MULTIPLE = 2.5


class OutreachFrequencyCalculator:
    """Score based on outreach volume relative to the account segment baseline.

    Sends at the weekly baseline → score ≈ 40 (moderate load).
    Sends at 2.5× baseline    → score = 100 (maximum fatigue from volume).
    Zero sends                → score = 0.
    """

    def compute(
        self,
        outreach_rows: list[OutreachDaySummary],
        as_of: datetime | None = None,
        *,
        account_segment: str = "DEFAULT",
    ) -> ComponentResult:
        as_of = as_of or datetime.now(UTC)
        t7 = as_of - timedelta(days=7)
        t14 = as_of - timedelta(days=14)

        sent_7d = sum(r.sent_count for r in outreach_rows if r.sent_date >= t7)
        sent_14d = sum(r.sent_count for r in outreach_rows if r.sent_date >= t14)

        baseline_weekly = _FREQUENCY_BASELINES.get(account_segment, _FREQUENCY_BASELINES["DEFAULT"])
        # Convert 7-day count to a weekly rate for comparison
        actual_weekly = sent_7d  # already a 7-day window ≈ weekly rate

        ratio = actual_weekly / baseline_weekly if baseline_weekly > 0 else 0.0
        # Linear ramp: ratio 0 → score 0; ratio at saturation multiple → score 100
        score = min(100.0, (ratio / _FREQUENCY_SATURATION_MULTIPLE) * 100.0)

        return ComponentResult(
            score=round(score, 2),
            breakdown={
                "sent_7d": sent_7d,
                "sent_14d": sent_14d,
                "baseline_weekly": baseline_weekly,
                "actual_weekly": actual_weekly,
                "frequency_ratio": round(ratio, 3),
                "account_segment": account_segment,
            },
        )


# ---------------------------------------------------------------------------
# 2. Engagement Decay Calculator
# ---------------------------------------------------------------------------


# Relative value of each response. Opens count least because mail clients and
# security scanners trigger them without a person reading the message.
_ENGAGEMENT_WEIGHTS: dict[str, float] = {
    "replied": 1.0,
    "clicked": 0.5,
    "opened": 0.1,
}

_DECAY_RECENT_DAYS = 7

# Non-response: a weighted engagement rate below this counts as a shortfall.
# 0.02 is equal to one open for every five messages, with no clicks or replies.
_NON_RESPONSE_EXPECTED_RATE = 0.02
# Non-response starts to count above the first number of sends in 30 days and
# has full effect at the second.
_NON_RESPONSE_MIN_SENDS = 5
_NON_RESPONSE_FULL_SENDS = 20
# Sends this close to the last send are ignored: people need time to respond.
_NON_RESPONSE_GRACE_DAYS = 3


def _weighted_engagement(rows: list[OutreachDaySummary]) -> float:
    return sum(
        r.replied_count * _ENGAGEMENT_WEIGHTS["replied"]
        + r.clicked_count * _ENGAGEMENT_WEIGHTS["clicked"]
        + r.opened_count * _ENGAGEMENT_WEIGHTS["opened"]
        for r in rows
    )


class EngagementDecayCalculator:
    """Score based on lost engagement: a falling rate, or no response at all.

    The score is the higher of two measures:

    - Decay: the weighted engagement rate (replies > clicks > opens) in the 7
      days up to the last send, against the 23 days before that.
    - Non-response: sustained outreach that almost nobody has responded to.
      Decay cannot see this case because there is no earlier rate to fall from.

    Stable or rising engagement → score = 0.
    Engagement dropped to zero despite ongoing outreach → score = 100.
    No sends in the last 7 days → score = 0 (silence is not disengagement
    when nothing was sent).
    """

    def compute(
        self,
        outreach_rows: list[OutreachDaySummary],
        as_of: datetime | None = None,
    ) -> ComponentResult:
        as_of = as_of or datetime.now(UTC)
        last_send = _last_send_date(outreach_rows, as_of)

        recent: list[OutreachDaySummary] = []
        prior: list[OutreachDaySummary] = []
        if last_send is not None and as_of - last_send <= timedelta(days=_DECAY_RECENT_DAYS):
            recent = _rows_in_window(outreach_rows, last_send, from_days=_DECAY_RECENT_DAYS)
            prior = _rows_in_window(
                outreach_rows,
                last_send,
                from_days=_ACTIVE_WINDOW_DAYS,
                to_days=_DECAY_RECENT_DAYS,
            )

        def _engagement_rate(rows: list[OutreachDaySummary]) -> float:
            sent = sum(r.sent_count for r in rows)
            return _weighted_engagement(rows) / sent if sent else 0.0

        recent_rate = _engagement_rate(recent)
        prior_rate = _engagement_rate(prior)

        recent_sent = sum(r.sent_count for r in recent)
        prior_sent = sum(r.sent_count for r in prior)

        if recent_sent == 0 or prior_sent == 0 or prior_rate == 0.0:
            # No baseline to compare against — cannot measure decay
            score = 0.0
            decay_ratio = 0.0
        else:
            # How much worse is recent engagement vs. the prior window?
            decay_ratio = max(0.0, 1.0 - recent_rate / prior_rate)
            score = min(100.0, decay_ratio * 100.0)

        non_response = self._non_response_score(outreach_rows, last_send, as_of) if recent else 0.0
        score = max(score, non_response)

        return ComponentResult(
            score=round(score, 2),
            breakdown={
                "non_response_score": round(non_response, 2),
                "recent_sent_7d": recent_sent,
                "prior_sent_8_30d": prior_sent,
                "recent_engagement_rate": round(recent_rate, 4),
                "prior_engagement_rate": round(prior_rate, 4),
                "decay_ratio": round(decay_ratio, 4),
            },
        )

    @staticmethod
    def _non_response_score(
        outreach_rows: list[OutreachDaySummary],
        last_send: datetime | None,
        as_of: datetime,
    ) -> float:
        """Return 0–100 for sustained outreach with little or no response."""
        if last_send is None:
            return 0.0
        sent = sum(
            r.sent_count
            for r in _rows_in_window(
                outreach_rows,
                last_send,
                from_days=_ACTIVE_WINDOW_DAYS,
                to_days=_NON_RESPONSE_GRACE_DAYS,
            )
        )
        if sent <= _NON_RESPONSE_MIN_SENDS:
            return 0.0
        # Responses that arrive after the last send still count.
        window_start = last_send - timedelta(days=_ACTIVE_WINDOW_DAYS)
        responses = [r for r in outreach_rows if window_start < r.sent_date <= as_of]
        rate = _weighted_engagement(responses) / sent
        shortfall = max(0.0, 1.0 - rate / _NON_RESPONSE_EXPECTED_RATE)
        volume = (sent - _NON_RESPONSE_MIN_SENDS) / (
            _NON_RESPONSE_FULL_SENDS - _NON_RESPONSE_MIN_SENDS
        )
        return 100.0 * shortfall * min(1.0, volume)


# ---------------------------------------------------------------------------
# 3. Negative Signal Calculator
# ---------------------------------------------------------------------------

# Per-event severity weights (applied to rate, not raw count)
_NEGATIVE_WEIGHTS: dict[str, float] = {
    "unsubscribed": 3.0,  # deliberate opt-out — strongest signal
    "spam_reported": 5.0,  # explicit rejection — most severe
    "bounced": 1.0,  # deliverability issue — weakest negative
}

# Score saturates at this weighted rate (as a % of sent volume)
_NEGATIVE_SATURATION_RATE = 0.20  # 20% weighted negative rate → score 100

# Rates are never computed on fewer sends than this, so that one bounce in a
# handful of messages does not saturate the score.
_NEGATIVE_MIN_SENDS = 10

# Negative events keep full weight for this long, then fade to 0 at 30 days.
_NEGATIVE_FULL_WEIGHT_DAYS = 7.0


def _negative_event_weight(age_days: float) -> float:
    """Return the remaining weight (1.0–0.0) of a negative event of this age."""
    fade_days = _ACTIVE_WINDOW_DAYS - _NEGATIVE_FULL_WEIGHT_DAYS
    return max(0.0, min(1.0, (_ACTIVE_WINDOW_DAYS - age_days) / fade_days))


class NegativeSignalCalculator:
    """Score based on unsubscribes, spam reports, and bounces in the last 30 days.

    Rates are normalized by sent volume to avoid penalizing high-outreach accounts
    unfairly for the same absolute negative count as low-outreach accounts.
    Volume is taken from the 30 days up to the last send, so it stays constant
    during a pause while the negative events themselves fade.

    Zero negatives          → score = 0.
    ≥20% weighted neg. rate → score = 100.
    """

    def compute(
        self,
        outreach_rows: list[OutreachDaySummary],
        as_of: datetime | None = None,
    ) -> ComponentResult:
        as_of = as_of or datetime.now(UTC)
        t30 = as_of - timedelta(days=30)

        rows_30d = [r for r in outreach_rows if t30 <= r.sent_date <= as_of]

        last_send = _last_send_date(outreach_rows, as_of)
        sent_30d = (
            sum(
                r.sent_count
                for r in _rows_in_window(outreach_rows, last_send, from_days=_ACTIVE_WINDOW_DAYS)
            )
            if last_send is not None
            else 0
        )
        unsubs_30d = sum(r.unsubscribed_count for r in rows_30d)
        spam_30d = sum(r.spam_reported_count for r in rows_30d)
        bounces_30d = sum(r.bounced_count for r in rows_30d)

        weighted_count = sum(
            (
                r.unsubscribed_count * _NEGATIVE_WEIGHTS["unsubscribed"]
                + r.spam_reported_count * _NEGATIVE_WEIGHTS["spam_reported"]
                + r.bounced_count * _NEGATIVE_WEIGHTS["bounced"]
            )
            * _negative_event_weight((as_of - r.sent_date).total_seconds() / 86400.0)
            for r in rows_30d
        )
        weighted_rate = weighted_count / max(sent_30d, _NEGATIVE_MIN_SENDS)
        score = min(100.0, (weighted_rate / _NEGATIVE_SATURATION_RATE) * 100.0)

        return ComponentResult(
            score=round(score, 2),
            breakdown={
                "sent_30d": sent_30d,
                "unsubscribed_30d": unsubs_30d,
                "spam_reported_30d": spam_30d,
                "bounced_30d": bounces_30d,
                "weighted_negative_rate": round(weighted_rate, 4),
                "saturation_rate": _NEGATIVE_SATURATION_RATE,
            },
        )


# ---------------------------------------------------------------------------
# 4. Contact Concentration Calculator
# ---------------------------------------------------------------------------


class ContactConcentrationCalculator:
    """Score based on how concentrated outreach is on a single committee member.

    Uses the normalised Herfindahl-Hirschman Index (HHI):
        HHI      = Σ(share_i²)       range: [1/n, 1.0]
        HHI_norm = (HHI − 1/n) / (1 − 1/n)   range: [0.0, 1.0]

    n is the size of the known committee, so members who were never contacted
    count as a share of zero. Without ``committee_size``, n falls back to the
    members present in the outreach rows.

    HHI_norm = 0 → perfectly even distribution → score = 0.
    HHI_norm = 1 → all outreach to one member  → score = 100.
    Known committee of one, or unknown → score = 0 (nobody else to contact).
    """

    def compute(
        self,
        outreach_rows: list[OutreachDaySummary],
        as_of: datetime | None = None,
        *,
        committee_size: int | None = None,
    ) -> ComponentResult:
        as_of = as_of or datetime.now(UTC)
        last_send = _last_send_date(outreach_rows, as_of)
        is_active = last_send is not None and as_of - last_send <= timedelta(
            days=_ACTIVE_WINDOW_DAYS
        )
        rows_30d = (
            _rows_in_window(outreach_rows, last_send, from_days=_ACTIVE_WINDOW_DAYS)
            if is_active and last_send is not None
            else []
        )

        # Aggregate sent count per member
        per_member: dict[str, int] = {}
        for r in rows_30d:
            per_member[r.member_id] = per_member.get(r.member_id, 0) + r.sent_count

        total = sum(per_member.values())
        n_contacted = sum(1 for count in per_member.values() if count > 0)
        # Outreach can reach people not yet recorded in the committee.
        n_members = max(len(per_member), committee_size or 0)

        if total == 0 or n_members <= 1:
            return ComponentResult(
                score=0.0,
                breakdown={
                    "unique_members_contacted_30d": n_contacted,
                    "committee_size": n_members,
                    "total_sent_30d": total,
                    "hhi_normalized": 0.0,
                    "note": "single or no member — concentration not applicable",
                },
            )

        shares = [count / total for count in per_member.values()]
        hhi = sum(s**2 for s in shares)
        hhi_min = 1.0 / n_members
        # Avoid divide-by-zero when n=1 (already handled above)
        hhi_norm = (hhi - hhi_min) / (1.0 - hhi_min)
        score = min(100.0, hhi_norm * 100.0)

        return ComponentResult(
            score=round(score, 2),
            breakdown={
                "unique_members_contacted_30d": n_contacted,
                "committee_size": n_members,
                "total_sent_30d": total,
                "per_member_counts": per_member,
                "hhi_raw": round(hhi, 4),
                "hhi_normalized": round(hhi_norm, 4),
            },
        )


# ---------------------------------------------------------------------------
# 5. Recency Calculator
# ---------------------------------------------------------------------------

# Days after last meaningful reply at which score reaches its maximum
_RECENCY_MAX_DAYS = 30.0
# Score returned when there has been outreach but zero meaningful replies ever
_RECENCY_NO_REPLY_SCORE = 80.0
# Score when there is no outreach in the lookback window (can't measure)
_RECENCY_NO_OUTREACH_SCORE = 0.0


class RecencyCalculator:
    """Score based on how long outreach continued without a meaningful reply.

    The gap runs from the last meaningful reply to the last send, so it grows
    with unanswered outreach and stays constant while outreach is paused.

    A "meaningful reply" is one where `meaningful_reply_count > 0`.

    No outreach in 30d              → score = 0 (not measuring a fatigued state)
    Gap up to 7d                    → score = 0 (fresh engagement)
    Gap of 7–30d                    → score scales linearly 0→70
    Outreach sent but no reply ever → score = 80 (persistent non-response)
    No outreach + no reply          → score = 0
    """

    def compute(
        self,
        outreach_rows: list[OutreachDaySummary],
        as_of: datetime | None = None,
    ) -> ComponentResult:
        as_of = as_of or datetime.now(UTC)
        t30 = as_of - timedelta(days=30)

        rows_30d = [r for r in outreach_rows if r.sent_date >= t30]
        sent_30d = sum(r.sent_count for r in rows_30d)

        if sent_30d == 0:
            return ComponentResult(
                score=_RECENCY_NO_OUTREACH_SCORE,
                breakdown={
                    "sent_30d": 0,
                    "days_since_meaningful_reply": None,
                    "note": "no outreach — recency not applicable",
                },
            )

        # Find the most recent meaningful reply across all time
        reply_dates = [r.sent_date for r in outreach_rows if r.meaningful_reply_count > 0]

        if not reply_dates:
            return ComponentResult(
                score=_RECENCY_NO_REPLY_SCORE,
                breakdown={
                    "sent_30d": sent_30d,
                    "days_since_meaningful_reply": None,
                    "note": "outreach sent but no meaningful reply on record",
                },
            )

        last_reply = max(reply_dates)
        days_since = max(0.0, (as_of - last_reply).total_seconds() / 86400.0)

        last_send = _last_send_date(outreach_rows, as_of) or as_of
        gap_days = max(0.0, (last_send - last_reply).total_seconds() / 86400.0)

        if gap_days <= 7.0:
            score = 0.0
        else:
            # Linear scale from 0 (at 7d) to 70 (at _RECENCY_MAX_DAYS)
            score = min(70.0, ((gap_days - 7.0) / (_RECENCY_MAX_DAYS - 7.0)) * 70.0)

        return ComponentResult(
            score=round(score, 2),
            breakdown={
                "sent_30d": sent_30d,
                "days_since_meaningful_reply": round(days_since, 1),
                "unanswered_outreach_days": round(gap_days, 1),
                "last_meaningful_reply_date": last_reply.isoformat(),
            },
        )
