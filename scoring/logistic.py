"""Logistic regression that knows how sure it is, stored as readable JSON.

Used by the intent, churn and time-to-loss models. The probabilities are calibrated: classes
are not reweighted, and a second small regression on later data corrects what remains.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from scoring.models import FEATURE_NAMES

#: Middle part of the probability that a range holds
_Z80 = 1.2816
#: Counts of events. A small count can be a coincidence, which widens the range
_COUNTS = frozenset(n for n in FEATURE_NAMES if "signals" in n and not n.startswith("days"))
_MIN_CLASS = 10
_BINS = 10


@dataclass
class LogisticModel:
    """A fitted model with what is needed to explain, check and monitor it."""

    names: list[str]
    mean: np.ndarray
    scale: np.ndarray
    coef: np.ndarray
    intercept: float
    covariance: np.ndarray
    #: Middle 98% of each feature in training. Values outside are moved to the edge, because
    #: nothing was learned there. An account without any signal has 999 days since the last
    bounds: np.ndarray
    calibration: tuple[float, float] = (0.0, 1.0)
    #: How well the two calibration values are known
    calibration_covariance: np.ndarray = field(default_factory=lambda: np.zeros((2, 2)))
    #: Bin edges of each feature in training and the share of rows per bin, for drift
    reference: dict[str, dict[str, list[float]]] = field(default_factory=dict)

    @staticmethod
    def fit(X: np.ndarray, y: np.ndarray, C: float = 1.0, names: list[str] | None = None) -> Any:
        """Fit on all rows, without calibration.

        Raises:
            ValueError: If there is only one class.
        """
        from sklearn.linear_model import LogisticRegression

        names = names or FEATURE_NAMES[: X.shape[1]]
        raw = X
        bounds = np.quantile(X, [0.01, 0.99], axis=0)
        X = np.clip(X, *bounds)
        mean, scale = X.mean(axis=0), X.std(axis=0)
        scale = np.where(scale > 1e-9, scale, 1.0)
        Z = (X - mean) / scale
        fitted = LogisticRegression(max_iter=1000, C=C).fit(Z, y)
        p = fitted.predict_proba(Z)[:, 1]
        design = np.column_stack([np.ones(len(Z)), Z])
        ridge = np.diag([1e-6, *[1 / C] * Z.shape[1]])
        information = design.T @ ((p * (1 - p))[:, None] * design) + ridge
        return LogisticModel(
            names=list(names),
            mean=mean,
            scale=scale,
            coef=fitted.coef_[0],
            intercept=float(fitted.intercept_[0]),
            covariance=np.linalg.inv(information),
            bounds=bounds,
            reference=_reference(raw, list(names)),
        )

    @staticmethod
    def train(X: np.ndarray, y: np.ndarray, C: float = 1.0, names: list[str] | None = None) -> Any:
        """Fit on the first three quarters and calibrate on the rest. Rows are in time order."""
        cut = int(len(y) * 0.75)
        early, late = y[:cut], y[cut:]
        if min(early.sum(), cut - early.sum()) < 1:
            return LogisticModel.fit(X, y, C, names)
        model = LogisticModel.fit(X[:cut], early, C, names)
        if min(late.sum(), len(late) - late.sum()) >= _MIN_CLASS:
            from sklearn.linear_model import LogisticRegression

            raw = model.logit(X[cut:])
            platt = LogisticRegression(C=10.0).fit(raw[:, None], late)
            # A negative slope would turn the ranking around, so it is not a correction
            if platt.coef_[0, 0] > 0:
                model.calibration = (float(platt.intercept_[0]), float(platt.coef_[0, 0]))
                p = platt.predict_proba(raw[:, None])[:, 1]
                design = np.column_stack([np.ones(len(raw)), raw])
                information = design.T @ ((p * (1 - p))[:, None] * design)
                model.calibration_covariance = np.linalg.inv(information + np.diag([1e-6, 0.1]))
        return model

    def _scaled(self, X: np.ndarray) -> np.ndarray:
        return np.asarray((np.clip(X, *self.bounds) - self.mean) / self.scale)

    def logit(self, X: np.ndarray) -> np.ndarray:
        """Return the calibrated log odds."""
        offset, slope = self.calibration
        raw = self.intercept + self._scaled(X) @ self.coef
        return np.asarray(offset + slope * raw)

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        """Return the probabilities of both classes, as scikit-learn does."""
        p = _sigmoid(self.logit(np.asarray(X, dtype=float)))
        return np.column_stack([1 - p, p])

    def predict(self, X: np.ndarray) -> np.ndarray:
        """Return the more probable class."""
        return np.asarray((self.predict_proba(X)[:, 1] >= 0.5).astype(int))

    def predict_range(self, X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Return an approximate 80% range of each probability.

        It includes how well the weights and the calibration are known, and how much small
        counts vary by chance. It does not include that the future can differ from the data.
        """
        X = np.asarray(X, dtype=float)
        Z = self._scaled(X)
        design = np.column_stack([np.ones(len(Z)), Z])
        variance = np.einsum("ij,jk,ik->i", design, self.covariance, design)
        is_count = np.array([n in _COUNTS for n in self.names])
        # Variance of a count is about its size. No events can still mean a low rate
        counts = np.where(is_count, np.maximum(X, 1.0), 0.0)
        variance = variance + (counts * (self.coef / self.scale) ** 2).sum(axis=1)
        raw = np.column_stack([np.ones(len(Z)), self.intercept + Z @ self.coef])
        variance = self.calibration[1] ** 2 * variance
        variance += np.einsum("ij,jk,ik->i", raw, self.calibration_covariance, raw)
        spread = _Z80 * np.sqrt(variance)
        middle = self.logit(X)
        return _sigmoid(middle - spread), _sigmoid(middle + spread)

    def drift(self, X: np.ndarray) -> dict[str, float]:
        """Return the population stability index of each feature. Above 0.25 is a large change."""
        result = {}
        for j, name in enumerate(self.names):
            expected = np.array(self.reference[name]["shares"])
            found = _shares(X[:, j], np.array(self.reference[name]["edges"]))
            # Half a row per bin, so that an empty bin does not give an infinite value
            floor = 0.5 / max(len(X), 1)
            e, f = np.maximum(expected, floor), np.maximum(found, floor)
            result[name] = round(float(((f - e) * np.log(f / e)).sum()), 4)
        return result

    def to_dict(self) -> dict[str, Any]:
        """Return a form that can be stored as JSON."""
        return {
            "names": self.names,
            "mean": self.mean.tolist(),
            "scale": self.scale.tolist(),
            "coef": self.coef.tolist(),
            "intercept": self.intercept,
            "covariance": self.covariance.tolist(),
            "bounds": self.bounds.tolist(),
            "calibration": list(self.calibration),
            "calibration_covariance": self.calibration_covariance.tolist(),
            "reference": self.reference,
        }

    @staticmethod
    def from_dict(data: dict[str, Any]) -> LogisticModel:
        """Read the stored form."""
        arrays = {
            k: np.array(data[k])
            for k in ("mean", "scale", "coef", "covariance", "bounds", "calibration_covariance")
        }
        offset, slope = data["calibration"]
        return LogisticModel(
            names=data["names"],
            intercept=data["intercept"],
            calibration=(offset, slope),
            reference=data["reference"],
            **arrays,
        )

    def save(self, path: str) -> None:
        """Write the model to a file."""
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            json.dump(self.to_dict(), file)

    @staticmethod
    def load(path: str, names: list[str]) -> LogisticModel:
        """Read a model from a file.

        Raises:
            ValueError: If the model was trained with other features.
        """
        with open(path, encoding="utf-8") as file:
            model = LogisticModel.from_dict(json.load(file))
        if model.names != names:
            raise ValueError(f"The model at {path} uses other features. Train it again")
        return model


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return np.asarray(1 / (1 + np.exp(-np.clip(z, -30, 30))))


def _shares(values: np.ndarray, edges: np.ndarray) -> np.ndarray:
    bins = np.searchsorted(edges, values, side="right")
    return np.bincount(bins, minlength=len(edges) + 1) / max(len(values), 1)


def _reference(X: np.ndarray, names: list[str]) -> dict[str, dict[str, list[float]]]:
    result = {}
    for j, name in enumerate(names):
        edges = np.unique(np.quantile(X[:, j], np.linspace(0, 1, _BINS + 1)[1:-1]))
        result[name] = {"edges": edges.tolist(), "shares": _shares(X[:, j], edges).tolist()}
    return result
