"""Tests that both training scripts run end to end and save a usable model."""

from __future__ import annotations

from pathlib import Path

import pytest

from scoring.churn import train as churn_train
from scoring.churn.model import ChurnPredictor
from scoring.intent import train as intent_train
from scoring.intent.model import IntentNetworkModel


@pytest.mark.parametrize(
    "train_module,model_class",
    [(intent_train, IntentNetworkModel), (churn_train, ChurnPredictor)],
)
def test_train_saves_loadable_model(train_module, model_class, tmp_path: Path, capsys) -> None:
    path = tmp_path / "model.joblib"

    _, auc = train_module.train(n_samples=500, random_state=0, model_path=str(path))

    # The default Windows code page must be able to print the report.
    capsys.readouterr().out.encode("cp1252")
    assert auc >= 0.70
    assert path.exists()
    model_class().load(str(path))
