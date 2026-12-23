"""Weekly learning: trains on a tenant's own data, tests on later data and stores versions.

Nothing here changes a score or a pause. A person activates a version that passed
(``python -m pipelines.models``).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

import numpy as np

from pipelines.transforms.accounts import fetch_active_accounts
from pipelines.transforms.intent import fetch_features, model_path
from pipelines.transforms.recovery import fetch_observations
from pipelines.transforms.training import HORIZON, Table, fetch_tables
from scoring.churn.hazard import HAZARD_NAMES
from scoring.evaluation.harness import EvaluationHarness
from scoring.logistic import LogisticModel
from scoring.models import FEATURE_NAMES
from scoring.playbook import load_playbook
from scoring.recovery.evaluate import learn_and_evaluate, log_loss, mean_gain
from scoring.registry import active, register
from storage.tenancy import TenantDatabase

logger = logging.getLogger(__name__)

#: Rows with the label, before and after the split date
MIN_EVENTS = {"early": 30, "later": 15}
MIN_ACCOUNTS = 30
_SPLIT = 0.7
#: Above this, a feature looks very different from the training data
HIGH_DRIFT = 0.25


def train_and_test(
    name: str, table: Table, built_in: LogisticModel | None
) -> tuple[LogisticModel | None, dict[str, Any]]:
    """Train one model and test the method on later data.

    Args:
        name: Name of the model.
        table: Rows of one tenant.
        built_in: The model in use without learning. Without one, the average rate is used.

    Returns:
        The model trained on all rows, or None with too little data, and the metrics.
    """
    metrics: dict[str, Any] = {"data_source": "TENANT", "rows": len(table.y), "problems": []}
    problems: list[str] = metrics["problems"]
    if not len(table.y):
        problems.append("no data")
        return None, metrics
    cut = np.quantile(table.day, _SPLIT)
    # The label of an early row must be known before the cut
    early = table.where(table.day < cut - HORIZON.days)
    later = table.where(table.day >= cut)
    counts = {"early": int(early.y.sum()), "later": int(later.y.sum())}
    metrics["events"] = counts
    metrics["accounts"] = len(np.unique(later.account.astype(str)))
    problems += [
        f"{counts[part]} {part} events, {needed} needed"
        for part, needed in MIN_EVENTS.items()
        if counts[part] < needed
    ]
    if metrics["accounts"] < MIN_ACCOUNTS:
        problems.append(f"{metrics['accounts']} accounts, {MIN_ACCOUNTS} needed")
    if problems or counts["early"] == len(early.y) or counts["later"] == len(later.y):
        problems[:] = problems or ["the label never varies"]
        return None, metrics

    names = HAZARD_NAMES if name == "TIME_TO_LOSS" else FEATURE_NAMES
    model = LogisticModel.train(early.X, early.y, C=0.1, names=names)
    harness = EvaluationHarness(name, data_source="TENANT")
    result = harness.evaluate(model, later.X, later.y, later.segment)
    reference = (
        built_in.predict_proba(later.X)[:, 1] if built_in else np.full(len(later.y), early.y.mean())
    )
    p = model.predict_proba(later.X)[:, 1]
    gain, low = mean_gain(log_loss(later.y, reference) - log_loss(later.y, p), later.account)
    metrics |= {
        "auc_roc": round(result.auc_roc, 4),
        "brier": round(result.brier, 4),
        "brier_before": round(float(np.mean((reference - later.y) ** 2)), 4),
        "calibration_error": round(result.calibration_error, 4),
        "calibration_curve": result.calibration_curve,
        "segments": result.segments,
        "gain": round(gain, 5),
        "gain_low": round(low, 5),
    }
    if low <= 0:
        problems.append("not clearly better than the model in use without learning")
    if result.calibration_error > 0.1:
        problems.append("the probabilities are not calibrated")
    return LogisticModel.train(table.X, table.y, C=0.1, names=names), metrics


async def run_learning(db: TenantDatabase, as_of: datetime | None = None) -> dict[str, int]:
    """Train and test every model of a tenant, and measure drift.

    Returns:
        Number of versions stored and accepted, and of features with high drift.
    """
    as_of = as_of or datetime.now(UTC)
    async with db.transaction() as conn:
        observations = await fetch_observations(conn, as_of)
        tables = await fetch_tables(conn, as_of)
    stored = accepted = 0
    learned, evaluation = learn_and_evaluate(observations, "TENANT", "candidate")
    results: list[tuple[str, dict[str, Any], dict[str, Any], bool]] = []
    if learned.model.accounts:  # at least one segment had enough data
        metrics = evaluation.to_dict() | {"notes": learned.notes}
        results.append(("RECOVERY", learned.model.to_dict(), metrics, evaluation.is_accepted))
    else:
        logger.info("tenant=%s RECOVERY not learned: %s", db.tenant.slug, learned.notes)
    for name, table in tables.items():
        built_in = None
        if name != "TIME_TO_LOSS":
            built_in = LogisticModel.load(str(model_path(name.lower())), FEATURE_NAMES)
        model, metrics = train_and_test(name, table, built_in)
        if model is None:
            logger.info("tenant=%s %s not learned: %s", db.tenant.slug, name, metrics["problems"])
        else:
            results.append((name, model.to_dict(), metrics, not metrics["problems"]))
    async with db.transaction() as conn:
        for name, parameters, metrics, is_accepted in results:
            version = await register(conn, name, "TENANT", parameters, metrics, is_accepted, as_of)
            stored += 1
            accepted += is_accepted
            logger.info(
                "tenant=%s %s version %d: accepted=%s %s",
                db.tenant.slug,
                name,
                version,
                is_accepted,
                metrics["problems"],
            )
        drifted = await measure_drift(conn, as_of)
    return {"stored": stored, "accepted": accepted, "drifted_features": drifted}


async def measure_drift(conn: Any, as_of: datetime) -> int:
    """Compare today's features with the training data of the models in use."""
    accounts = await fetch_active_accounts(conn)
    if not accounts:
        return 0
    vectors = await fetch_features(conn, accounts, as_of, (await load_playbook(conn)).playbook)
    rows = np.array([v.to_feature_array() for v in vectors])
    drifted = 0
    for name in ("CHURN", "INTENT"):
        current = await active(conn, name)
        model = (
            LogisticModel.from_dict(current.parameters)
            if current
            else LogisticModel.load(str(model_path(name.lower())), FEATURE_NAMES)
        )
        features = model.drift(rows)
        high = {k: v for k, v in features.items() if v > HIGH_DRIFT}
        drifted += len(high)
        await conn.execute(
            """
            INSERT INTO model_drift (model, version, computed_at, features, highest)
            VALUES ($1, $2, $3, $4::jsonb, $5::float8::numeric) ON CONFLICT DO NOTHING
            """,
            name,
            current.version if current else 0,
            as_of,
            json.dumps(features),
            max(features.values()),
        )
        if high and current:
            # Built-in models learned from synthetic data, so a difference is expected there
            logger.warning("%s version %d: high drift in %s", name, current.version, high)
    return drifted
