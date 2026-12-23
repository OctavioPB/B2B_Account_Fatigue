"""Intent and churn job: signals to model scores."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pipelines.transforms.accounts import AccountRow, CoverageError, fetch_active_accounts
from scoring.churn.hazard import time_to_loss
from scoring.churn.model import ChurnPredictor
from scoring.intent.features import FeatureEngineer
from scoring.intent.model import IntentNetworkModel
from scoring.logistic import LogisticModel
from scoring.models import AccountFeatureVector, MemberEngagementRow, SignalRow
from scoring.playbook import DEFAULT_PLAYBOOK, Playbook, load_playbook
from scoring.registry import active
from storage.tenancy import TenantDatabase

logger = logging.getLogger(__name__)

LOOKBACK = timedelta(days=30)
_SCORING = Path(__file__).resolve().parents[2] / "scoring"

_STRENGTH = "CASE signal_strength WHEN 'STRONG' THEN 3 WHEN 'MEDIUM' THEN 2 ELSE 1 END"

_SIGNALS_SQL = f"""
    SELECT account_domain, date_trunc('day', occurred_at, 'UTC') AS signal_date, source_system,
           COUNT(*) AS signals,
           COUNT(*) FILTER (WHERE signal_strength = 'STRONG') AS strong,
           COUNT(*) FILTER (WHERE is_high_intent) AS high_intent,
           COUNT(*) FILTER (WHERE is_negative) AS negative,
           COUNT(DISTINCT contact_email) AS members,
           SUM({_STRENGTH}) AS strength
    FROM v_account_signals
    WHERE occurred_at >= $1 AND occurred_at <= $2
    GROUP BY 1, 2, 3
"""  # noqa: S608 - built from the constant above

_MEMBERS_SQL = f"""
    SELECT s.account_domain, date_trunc('day', s.occurred_at, 'UTC') AS signal_date,
           m.id::text AS member_id, m.seniority_level::text AS seniority_level,
           ($3::jsonb ->> m.seniority_level::text)::numeric AS role_weight,
           COUNT(*) AS signals,
           SUM({_STRENGTH} * ($3::jsonb ->> m.seniority_level::text)::numeric) AS weighted,
           COUNT(*) FILTER (WHERE s.is_high_intent) AS high_intent,
           COUNT(*) FILTER (WHERE s.is_negative) AS negative
    FROM v_account_signals s
    JOIN accounts a ON a.domain = s.account_domain
    JOIN committee_members m ON m.account_id = a.id AND m.email = s.contact_email
    WHERE s.occurred_at >= $1 AND s.occurred_at <= $2
    GROUP BY 1, 2, 3, 4, 5
"""  # noqa: S608 - built from the constant above


def model_path(name: str) -> Path:
    """Return the model file for ``intent`` or ``churn``."""
    configured = os.getenv(f"{name.upper()}_MODEL_PATH")
    return Path(configured or _SCORING / name / "artifacts" / f"{name}_model.json")


async def fetch_features(
    conn: Any,
    accounts: list[AccountRow],
    as_of: datetime,
    playbook: Playbook = DEFAULT_PLAYBOOK,
) -> list[AccountFeatureVector]:
    """Compute the model features of every account."""
    window = (as_of - LOOKBACK, as_of)
    signals: dict[str, list[SignalRow]] = {}
    for r in await conn.fetch(_SIGNALS_SQL, *window):
        signals.setdefault(r["account_domain"], []).append(
            SignalRow(
                signal_date=r["signal_date"],
                source_system=r["source_system"],
                signal_count=r["signals"],
                strong_signal_count=r["strong"],
                high_intent_signal_count=r["high_intent"],
                negative_signal_count=r["negative"],
                unique_member_count=r["members"],
                total_strength_score=float(r["strength"]),
            )
        )
    members: dict[str, list[MemberEngagementRow]] = {}
    for r in await conn.fetch(_MEMBERS_SQL, *window, json.dumps(playbook.role_weights)):
        members.setdefault(r["account_domain"], []).append(
            MemberEngagementRow(
                signal_date=r["signal_date"],
                member_id=r["member_id"],
                seniority_level=r["seniority_level"],
                role_weight=float(r["role_weight"]),
                signal_count=r["signals"],
                weighted_signal_score=float(r["weighted"]),
                high_intent_count=r["high_intent"],
                negative_count=r["negative"],
            )
        )
    engineer = FeatureEngineer()
    return [
        engineer.compute(
            account_id=a.account_id,
            account_domain=a.domain,
            signals=signals.get(a.domain, []),
            member_signals=members.get(a.domain, []),
            committee_size=a.committee_size,
            as_of=as_of,
            seniorities=a.seniorities,
        )
        for a in accounts
    ]


async def _intent_model(conn: Any) -> IntentNetworkModel:
    if stored := await active(conn, "INTENT"):
        model = LogisticModel.from_dict(stored.parameters)
        return IntentNetworkModel.from_model(model, stored.label, stored.data_source)
    built_in = IntentNetworkModel()
    built_in.load(str(model_path("intent")))
    return built_in


async def _churn_model(conn: Any) -> ChurnPredictor:
    if stored := await active(conn, "CHURN"):
        model = LogisticModel.from_dict(stored.parameters)
        return ChurnPredictor.from_model(model, stored.label, stored.data_source)
    built_in = ChurnPredictor()
    built_in.load(str(model_path("churn")))
    return built_in


async def _time_to_loss(
    conn: Any, vectors: list[AccountFeatureVector], as_of: datetime
) -> dict[str, dict[str, Any]]:
    """Return when an open deal may be lost, if the tenant has a model for that."""
    stored = await active(conn, "TIME_TO_LOSS")
    if stored is None:
        return {}
    model = LogisticModel.from_dict(stored.parameters)
    opened = await conn.fetch(
        """
        SELECT c.account_id::text AS account_id, MIN(d.occurred_at) AS opened_at
        FROM v_current_deals c JOIN deals d USING (crm_source, external_id)
        WHERE c.result = 'OPEN' AND d.occurred_at <= $1 GROUP BY 1
        """,
        as_of,
    )
    weeks = {r["account_id"]: (as_of - r["opened_at"]).days / 7 for r in opened}
    return {
        v.account_id: {
            "time_to_loss": time_to_loss(model, v.to_feature_array(), weeks[v.account_id])
        }
        for v in vectors
        if v.account_id in weeks
    }


async def run_intent(
    db: TenantDatabase,
    as_of: datetime | None = None,
    intent_model: IntentNetworkModel | None = None,
    churn_model: ChurnPredictor | None = None,
) -> dict[str, int]:
    """Score intent and churn risk for every active account.

    Args:
        db: The tenant's database.
        as_of: Time of the run. Repeating a run with the same time adds nothing.
        intent_model: Loaded model. The tenant's active one if not given.
        churn_model: Loaded model. The tenant's active one if not given.

    Returns:
        Number of accounts scored.
    """
    as_of = as_of or datetime.now(UTC)
    async with db.transaction() as conn:
        intent_model = intent_model or await _intent_model(conn)
        churn_model = churn_model or await _churn_model(conn)
        accounts = await fetch_active_accounts(conn)
        if not accounts:
            return {"scored": 0}
        current = await load_playbook(conn)
        vectors = await fetch_features(conn, accounts, as_of, current.playbook)
        features = {v.account_id: json.dumps(v.to_dict()) for v in vectors}

        losses = await _time_to_loss(conn, vectors, as_of)

        rows: list[tuple[Any, ...]] = [
            (i.account_id, i.account_domain, "INTENT", i.score, i.confidence, None)
            + (json.dumps(i.signal_breakdown), features[i.account_id], i.model_version, as_of)
            + (current.version,)
            for i in intent_model.predict_batch(vectors, current.playbook.high_intent_score)
        ]
        rows += [
            (c.account_id, c.account_domain, "CHURN", c.churn_probability, None)
            + (c.risk_level.value,)
            + (
                json.dumps(c.signal_breakdown | losses.get(c.account_id, {})),
                features[c.account_id],
            )
            + (c.model_version, as_of, current.version)
            for c in churn_model.predict_batch(vectors, current.playbook.churn_risk)
        ]
        await conn.executemany(
            """
            INSERT INTO account_scores (
                account_id, account_domain, score_type, score, confidence, risk_level,
                signal_breakdown, feature_vector, model_version, computed_at,
                playbook_version
            ) VALUES ($1::uuid, $2, $3::score_type, $4::float8::numeric, $5::float8::numeric,
                      $6::churn_risk_level, $7::jsonb, $8::jsonb, $9, $10, $11)
            ON CONFLICT (account_id, score_type, computed_at) DO NOTHING
            """,
            rows,
        )
        stored = await conn.fetchval(
            "SELECT COUNT(*) FROM account_scores WHERE computed_at = $1", as_of
        )
        if stored < 2 * len(accounts):
            raise CoverageError(f"{2 * len(accounts) - stored} intent or churn scores are missing")
    logger.info("tenant=%s intent and churn: %d accounts scored", db.tenant.slug, len(accounts))
    return {"scored": len(accounts)}
