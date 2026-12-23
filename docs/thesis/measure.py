"""Measures the figures of chapters 8, 9, 14 and 18 of the thesis. All data here is simulated.

    python docs/thesis/measure.py    (from the repository root, with PYTHONPATH=.)

Writes ``docs/thesis/measurements.json``. It takes about a minute on 8 cores.
"""

from __future__ import annotations

import json
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from orchestrator.experiments.evaluation import action_effect
from orchestrator.experiments.log import Logged
from orchestrator.experiments.sequential import accounts_needed, difference
from scoring.churn.train import generate_synthetic_churn_data
from scoring.churn.train import train as train_churn
from scoring.fatigue.engine import FatigueScoreEngine
from scoring.intent.train import train as train_intent
from scoring.models import OutreachDaySummary
from scoring.recovery.evaluate import learn_and_evaluate
from scoring.recovery.model import GRID, quantile
from scoring.recovery.simulate import simulate

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
SEND, WAIT = "RE_ENGAGE", "NURTURE"


def pause() -> list[dict[str, Any]]:
    """Fatigue during 31 days without outreach. Same account as RESEARCH.md, section 2.1."""
    rows = [
        OutreachDaySummary(
            sent_date=NOW - timedelta(days=d),
            member_id=m,
            channel="EMAIL",
            sent_count=1,
            opened_count=int(d > 7 or d == 3),
            clicked_count=0,
            replied_count=0,
            meaningful_reply_count=0,
            bounced_count=0,
            unsubscribed_count=int(m == "a" and d in (2, 12)),
            spam_reported_count=0,
        )
        for d in range(1, 31)
        for m in "abc"
    ]
    engine = FatigueScoreEngine()
    found = [engine.compute("a", "b.com", rows, as_of=NOW + timedelta(days=d)) for d in range(32)]
    return [
        {"day": d, "score": round(f.score, 1), "severity": f.severity.value}
        for d, f in enumerate(found)
    ]


def recovery(job: tuple[float, int]) -> dict[str, Any]:
    """Learn a known half-life, then test on later data next to the fatigue score."""
    truth, seed = job
    learned, result = learn_and_evaluate(simulate(half_life=truth, seed=seed), "SYNTHETIC", "x")
    weights = learned.model.weights("MID_MARKET")
    low, middle, high = (round(quantile(GRID, weights, q), 1) for q in (0.1, 0.5, 0.9))
    half_life = {"low": low, "median": middle, "high": high}
    return {"truth": truth, "seed": seed, "learned": half_life} | result.to_dict()


def looks(job: tuple[int, int, float]) -> tuple[int, int, int]:
    """Count tests that ever show a difference, with a look after every 40 accounts."""
    seed, runs, effect = job
    rng = np.random.default_rng(seed)
    size = 1000 if effect == 0 else accounts_needed(0.2, effect)
    ours = usual = 0
    for _ in range(runs):
        treated = rng.random(size) < 0.5
        y = (rng.random(size) < np.where(treated, 0.2 + effect, 0.2)).astype(float)
        found = [difference(treated[:n], y[:n], size) for n in range(120, size + 1, 40)]
        ours += any(f is not None and (f.low > 0 or f.high < 0) for f in found)
        for n in range(120, size + 1, 40):
            t, o = treated[:n], y[:n]
            error = np.sqrt(o[t].var() / t.sum() + o[~t].var() / (~t).sum())
            if abs(o[t].mean() - o[~t].mean()) > 1.96 * error:
                usual += 1
                break
    return ours, usual, runs


def _decisions(seed: int, by_people: bool) -> list[Logged]:
    """Decisions with a true effect of +0.15. People prefer to act on interested accounts."""
    rng = np.random.default_rng(seed)
    result = []
    for i in range(2000):
        intent = float(rng.random())
        chance_sent = (0.2 + 0.6 * intent) if by_people else 0.7
        sent = rng.random() < chance_sent
        replied = bool(rng.random() < 0.1 + 0.3 * intent + 0.15 * sent)
        when = NOW + timedelta(hours=i)
        outcome = {"responded": replied, "met": False, "opted_out": False, "lost": False}
        probability = chance_sent if sent else 1 - chance_sent
        result.append(
            Logged(
                action_id=str(i),
                account_id=f"a{i % 500}",
                decided_at=when,
                policy="variation",
                eligible=(SEND, WAIT),
                action=SEND if sent else WAIT,
                probability=probability,
                features=(0.2, intent, 0.3, 0.0, 0.0, 0.0),
                is_limited=False,
                outcome=outcome,
                known_at=when + timedelta(days=32),
            )
        )
    return result


def effect(seed: int) -> dict[str, float | bool]:
    """Estimate a known effect from random decisions, and naively from choices of people."""
    found = action_effect(_decisions(seed, False), SEND, WAIT, lambda o: float(o["responded"]))
    if found.value is None or found.low is None or found.high is None:
        raise RuntimeError(f"No estimate: {found.problem}")
    chosen = _decisions(seed, True)
    y = np.array([float((d.outcome or {})["responded"]) for d in chosen])
    sent = np.array([d.action == SEND for d in chosen])
    return {
        "value": found.value,
        "covered": found.low < 0.15 < found.high,
        "naive": float(y[sent].mean() - y[~sent].mean()),
    }


def models() -> dict[str, Any]:
    """Train on synthetic labels. The share of the larger class shows how easy the task is."""
    churn, churn_auc = train_churn(save=False)
    _, intent_auc = train_intent(save=False)
    x, y = generate_synthetic_churn_data()
    cut = int(len(y) * 0.8)
    p = churn._pipeline.predict_proba(x[cut:])[:, 1]
    brier = float(((p - y[cut:]) ** 2).mean())
    return {"churn_auc": churn_auc, "churn_brier": brier, "intent_auc": intent_auc}


def main() -> None:
    """Run everything and write the results."""
    half_lives = [(t, s) for t in (6.0, 14.0, 30.0) for s in range(3)]
    with ProcessPoolExecutor(8) as pool:
        recovered = pool.map(recovery, half_lives)
        same = pool.map(looks, [(s, 250, 0.0) for s in range(8)])
        differs = pool.map(looks, [(100 + s, 125, 0.15) for s in range(8)])
        effects = list(pool.map(effect, range(400), chunksize=20))
        result = {
            "pause": pause(),
            "recovery": list(recovered),
            "no_effect": np.sum(list(same), axis=0).tolist(),
            "effect_15_points": np.sum(list(differs), axis=0).tolist(),
            "accounts_needed": {str(e): accounts_needed(0.2, e) for e in (0.05, 0.1, 0.15)},
            "estimate": {
                "runs": len(effects),
                "mean": float(np.mean([e["value"] for e in effects])),
                "covered": int(sum(bool(e["covered"]) for e in effects)),
                "naive_mean": float(np.mean([e["naive"] for e in effects])),
            },
            "models": models(),
        }
    path = Path(__file__).with_name("measurements.json")
    path.write_text(json.dumps(result, indent=1, default=float) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
