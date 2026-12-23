"""Makes contact histories with a known half-life, to test the method.

Results on this data show that the method works if accounts behave like the model. They say
nothing about real accounts.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np

from scoring.fatigue.engine import FatigueScoreEngine
from scoring.models import OutreachDaySummary
from scoring.recovery.learn import Observations, as_array
from scoring.recovery.model import WEEKLY_CONTACTS, Contact, relative_load

_START = datetime(2026, 1, 1, tzinfo=UTC)


def simulate(
    accounts: int = 120,
    days: int = 270,
    half_life: float = 14.0,
    segment: str = "MID_MARKET",
    slope: float = 0.9,
    seed: int = 0,
    with_score: bool = True,
) -> Observations:
    """Return observations of accounts that are contacted in bursts and pauses."""
    rng = np.random.default_rng(seed)
    engine = FatigueScoreEngine()
    names, day_numbers, loads, scores, replies, opt_outs = [], [], [], [], [], []
    weekly = WEEKLY_CONTACTS[segment]
    normal = weekly / 7 * half_life / np.log(2)
    for a in range(accounts):
        own_rate = rng.normal(-1.0, 0.5)
        load, rate = 0.0, weekly / 7
        contacts: list[Contact] = []
        history: list[OutreachDaySummary] = []
        for d in range(days):
            now = _START + timedelta(days=d)
            load *= 2 ** (-1 / half_life)
            if d % 21 == 0:  # a new campaign, or a quiet time
                rate = weekly / 7 * rng.choice([0.0, 0.5, 1.5, 3.0])
            sent = int(rng.poisson(rate))
            if not sent:
                continue
            replied = rng.random() < 1 / (1 + np.exp(-(own_rate - slope * load / normal)))
            opted_out = rng.random() < 1 / (1 + np.exp(5 - 0.8 * load / normal))
            if d >= 60:  # before that the history is not complete
                names.append(f"a{a}")
                day_numbers.append(d)
                loads.append(relative_load(contacts, now, segment))
                recent = [h for h in history if h.sent_date > now - timedelta(days=60)]
                score = (
                    engine.compute(f"a{a}", "x.com", recent, segment, now) if with_score else None
                )
                scores.append(score.score if score else 0.0)
                replies.append(replied)
                opt_outs.append(opted_out)
            load += sent + weekly * opted_out
            contacts.append(Contact(now, sent + weekly * float(opted_out)))
            history.append(
                OutreachDaySummary(
                    sent_date=now,
                    member_id=f"m{rng.integers(4)}",
                    channel="EMAIL",
                    sent_count=sent,
                    opened_count=0,
                    clicked_count=0,
                    replied_count=int(replied),
                    meaningful_reply_count=int(replied),
                    bounced_count=0,
                    unsubscribed_count=int(opted_out),
                    spam_reported_count=0,
                )
            )
    size = len(names)
    return Observations(
        account=as_array(names),
        segment=as_array([segment] * size),
        day=np.array(day_numbers, dtype=float),
        load=np.array(loads),
        score=np.array(scores),
        replied=np.array(replies, dtype=bool),
        opted_out=np.array(opt_outs, dtype=bool),
    )
