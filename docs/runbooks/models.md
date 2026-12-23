# Models

Rules for the recovery model: [ADR 0011](../adr/0011-recovery-model.md). Model cards: [intent](../../scoring/intent/MODEL_CARD.md), [churn](../../scoring/churn/MODEL_CARD.md).

| Model | Without a learned version | With one |
|---|---|---|
| `RECOVERY` | Hand-set half-lives, shown only | Learned half-lives, which also set the length of pauses |
| `INTENT`, `CHURN` | Trained on synthetic data | Trained on the tenant's deals |
| `TIME_TO_LOSS` | Not shown | Probability that an open deal is lost within 4, 8 and 12 weeks |

## Show recovery forecasts

Set `FEATURE_RECOVERY_MODEL=true` for the API and for the fatigue job (Airflow or `pipelines.jobs`).

## Learn

The DAG `dag_model_learning` runs on Sundays at 03:00. To run it by hand:

```bash
python -m pipelines.jobs learn --tenant acme
```

It trains on the first 70% of the tenant's history, tests on the rest and stores each version with its results. It also compares today's features with the training data. **It never changes a score or a pause.**

## Activate

```bash
python -m pipelines.models list --tenant acme
python -m pipelines.models activate CHURN 3 --tenant acme --actor "Ana Ruiz" --note "Brier 0.14, was 0.19"
```

1. Read `metrics.problems`. A version with problems was not accepted and cannot be activated.
2. Read the results per segment. A model can be better on average and worse for enterprise accounts.
3. Activate one model at a time. The next run of the job uses it.
4. Compare the number of actions and pauses with the week before.

## Roll back

```bash
python -m pipelines.models rollback CHURN --tenant acme --actor "Ana Ruiz" --note "Too many reviews"
```

It returns to the version that was active before, and then to the built-in one. Pauses that already started keep their length. Every change is stored in `model_activations`.

## Drift

`list` shows the highest drift per model. Above 0.25, a feature looks very different from the training data. Usual causes, in this order: a source was connected or stopped, tracking changed, or the market changed. Check the sources first. Train again only if the data is right.
