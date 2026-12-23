"""Intent Network Model — account-level intent scoring.

IntentNetworkModel wraps a scikit-learn Pipeline (StandardScaler +
LogisticRegression) trained on a labeled dataset of deal won/lost outcomes.

The model outputs an IntentScore (0–100) and a confidence value derived
from the predicted probability. Channel diversity and signal volume are
already encoded as features in the AccountFeatureVector; no manual bonus
is applied here.

Artifact lifecycle:
    - ``train.py`` trains and saves the model to ``artifacts/intent_model.json``
    - ``IntentNetworkModel.load(path)`` restores it at runtime
    - ``IntentNetworkModel.predict(fv)`` requires the model to be loaded
    - Tests use ``IntentNetworkModel.from_training_run(X, y)`` to build
      an ephemeral model without touching the filesystem

MODEL_VERSION must be bumped whenever training data or feature set changes.
"""

from __future__ import annotations

import logging
import os
from typing import Any, ClassVar

import numpy as np

from scoring.logistic import LogisticModel
from scoring.models import FEATURE_NAMES, AccountFeatureVector, IntentScore
from scoring.uncertainty import assess

logger = logging.getLogger(__name__)

MODEL_VERSION = "2.0.0"

_ARTIFACTS_DIR = os.path.join(os.path.dirname(__file__), "artifacts")
_DEFAULT_MODEL_PATH = os.path.join(_ARTIFACTS_DIR, "intent_model.json")


class IntentNetworkModel:
    """Logistic-regression intent classifier for B2B buying-committee signals.

    Usage::

        model = IntentNetworkModel()
        model.load()                    # load pre-trained artifact
        score = model.predict(fv)       # fv: AccountFeatureVector

        # Or for one-shot training + prediction (tests):
        model = IntentNetworkModel.from_training_run(X_train, y_train)
        scores = model.predict_batch(feature_vectors)
    """

    MODEL_VERSION: ClassVar[str] = MODEL_VERSION

    def __init__(self) -> None:
        self._pipeline: Any = None  # a LogisticModel once fitted or loaded
        self.version = MODEL_VERSION
        self.data_source = "SYNTHETIC"

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def from_training_run(
        cls,
        X: np.ndarray,
        y: np.ndarray,
    ) -> IntentNetworkModel:
        """Construct and immediately fit a model (used by train.py and tests)."""
        instance = cls()
        instance._fit(X, y)
        return instance

    @classmethod
    def from_model(cls, model: LogisticModel, version: str, data_source: str) -> IntentNetworkModel:
        """Wrap a model from the registry."""
        instance = cls()
        instance._pipeline, instance.version, instance.data_source = model, version, data_source
        return instance

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def save(self, path: str = _DEFAULT_MODEL_PATH) -> None:
        """Serialise the fitted pipeline to disk."""
        self._require_fitted()
        self._pipeline.save(path)
        logger.info("IntentNetworkModel saved to %s", path)

    def load(self, path: str = _DEFAULT_MODEL_PATH) -> None:
        """Load a pre-fitted pipeline from disk."""
        if not os.path.exists(path):
            raise FileNotFoundError(
                f"Intent model artifact not found at {path}. "
                "Run scoring/intent/train.py to generate it."
            )
        self._pipeline = LogisticModel.load(path, FEATURE_NAMES)
        logger.info("IntentNetworkModel loaded from %s", path)

    # ------------------------------------------------------------------
    # Prediction
    # ------------------------------------------------------------------

    def predict(self, fv: AccountFeatureVector) -> IntentScore:
        """Predict intent score for a single account.

        Args:
            fv: Computed feature vector for the account.

        Returns:
            IntentScore with score ∈ [0, 100] and confidence ∈ [0, 1].

        Raises:
            RuntimeError: If the model has not been loaded or trained.
        """
        return self.predict_batch([fv])[0]

    def predict_batch(
        self, feature_vectors: list[AccountFeatureVector], high_intent: float = 70.0
    ) -> list[IntentScore]:
        """Predict intent scores for a batch of accounts.

        Args:
            feature_vectors: List of feature vectors (one per account).
            high_intent: Lowest score that counts as high intent.

        Returns:
            List of IntentScore objects in the same order.
        """
        self._require_fitted()
        if not feature_vectors:
            return []
        X = np.array([fv.to_feature_array() for fv in feature_vectors])
        probs = self._pipeline.predict_proba(X)[:, 1]
        lows, highs = self._pipeline.predict_range(X)
        return [
            IntentScore(
                account_id=fv.account_id,
                account_domain=fv.account_domain,
                score=_probability_to_score(float(prob)),
                confidence=_compute_confidence(fv),
                signal_breakdown=_build_intent_breakdown(fv, float(prob))
                | {
                    "evidence": assess(
                        fv, float(low) * 100, float(high) * 100, lambda s: s >= high_intent
                    ),
                    "trained_on": self.data_source,
                },
                model_version=self.version,
            )
            for fv, prob, low, high in zip(feature_vectors, probs, lows, highs, strict=True)
        ]

    # ------------------------------------------------------------------
    # Training (internal)
    # ------------------------------------------------------------------

    def _fit(self, X: np.ndarray, y: np.ndarray) -> None:
        # Rows must be in time order: the last quarter calibrates the probabilities
        self._pipeline = LogisticModel.train(X, y, C=1.0)

    def _require_fitted(self) -> None:
        if self._pipeline is None:
            raise RuntimeError(
                "IntentNetworkModel is not fitted. Call load() or "
                "IntentNetworkModel.from_training_run(X, y) first."
            )


# ---------------------------------------------------------------------------
# Scoring helpers
# ---------------------------------------------------------------------------


def _probability_to_score(prob: float) -> float:
    """Map logistic probability [0, 1] → IntentScore [0, 100]."""
    return round(min(100.0, max(0.0, prob * 100.0)), 2)


def _compute_confidence(fv: AccountFeatureVector) -> float:
    """Derive model confidence from signal volume and recency.

    Low signal volume → low confidence even if the score is extreme.
    Caps at 1.0. Formula: sigmoid of (log(total_30d + 1) + channel_bonus).
    """
    import math

    volume_factor = math.log1p(fv.total_signals_30d)
    channel_bonus = fv.channel_count_7d * 0.2
    raw = volume_factor + channel_bonus
    # Normalise: sigmoid centred at ~4 (≈ 55 signals over 30d)
    confidence = 1.0 / (1.0 + math.exp(-0.5 * (raw - 4.0)))
    return round(min(1.0, max(0.0, confidence)), 3)


def _build_intent_breakdown(fv: AccountFeatureVector, raw_prob: float) -> dict[str, Any]:
    return {
        "raw_probability": round(raw_prob, 4),
        "total_signals_7d": fv.total_signals_7d,
        "high_intent_signals_7d": fv.high_intent_signals_7d,
        "c_suite_vp_signals_7d": fv.c_suite_vp_signals_7d,
        "channel_count_7d": fv.channel_count_7d,
        "velocity_7d": round(fv.velocity_7d, 3),
        "decayed_score_7d": round(fv.decayed_score_7d, 3),
        "committee_coverage_pct_30d": round(fv.committee_coverage_pct_30d, 3),
        "days_since_last_signal": round(fv.days_since_last_signal, 1),
    }
