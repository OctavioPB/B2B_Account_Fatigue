# 0016: Metrics are defined once, in dbt
**Status**: Accepted
**Date**: 2026-12-23

## Context

Lightdash ([0015](0015-lightdash-for-internal-analytics.md)) lets people combine metrics freely. That creates three risks:

- **Missing data.** The dbt marts cover signals and committees. Fatigue scores, recommendations, responses and Governor decisions are only in operational tables.
- **Two answers to one question.** The Value Ledger (`pipelines/reports/value.py`) already defines figures such as accepted recommendations and overrides. A second definition would drift.
- **False claims.** A chart of replies next to recommendations looks like proof of effect. [0013](0013-integrations-agents-and-comparison.md) allows that claim only for the random comparison.

## Decision

### A new `analytics` layer

New dbt models go to `dbt_<tenant>_analytics`. Lightdash sees only this layer, through the dbt tag `lightdash`.

| Model | One row per | Source |
|---|---|---|
| `rpt_account` | Account | `accounts` |
| `rpt_fatigue_daily` | Account and day, with the last score of the day | `account_fatigue_scores` |
| `rpt_recommendation` | Recommendation, with its last response and its result at 30 days | `nba_decisions`, `nba_events`, `account_outcomes` |
| `rpt_governor_request` | Reservation or override | `governor_decisions` |
| `rpt_contact_daily` | Account, day, channel, direction and sender type | `fct_outreach_touch` |
| `rpt_pause` | Pause of an account | `account_cooldowns` |

- `rpt_account` does not use `dim_account`, because that view reads a snapshot that keeps deleted accounts.
- Models are **tables rebuilt completely on each hourly run**, for the last 13 months. When an account is deleted, its rows disappear on the next run. An incremental model would keep them.
- They stay in PostgreSQL. ClickHouse is not used, because no current volume needs it.

### Metrics live beside the models

Metrics, descriptions and hidden columns are in the dbt YAML files, under `config.meta`. This needs dbt 1.10 or later, so the minimum version in `pyproject.toml`, CI and the Airflow image rises from 1.8 and 1.9 to 1.10. People can filter and group metrics in Lightdash. SQL written in the browser is for exploring, and never for a shared dashboard.

| Metric | Definition | Evidence |
|---|---|---|
| Accounts with high fatigue | Accounts whose last score of the day is `HIGH` or `CRITICAL` | Activity |
| Pauses | Pauses that started | Activity |
| Acceptance rate | Accepted or changed ÷ all with a response | Activity |
| Held-back requests | Reservations answered with wait or deny | Activity |
| Overrides per 100 held-back requests | Overrides ÷ held-back requests × 100 | Activity |
| Outbound contacts per account | Outbound contacts ÷ accounts contacted | Activity |
| Reply rate after a recommendation | Results with a reply ÷ results at 30 days | **Association** |

- Every metric's description starts with its kind of evidence.
- **The random comparison is not in Lightdash.** Its result needs a fixed measure, a minimum group size and an interval. Free filters would break all three. It stays in the Value Ledger.
- No metric is in currency.
- Metrics about model quality say that the current models were trained on synthetic data.

### The Value Ledger decides

When Lightdash and the Value Ledger count the same thing, the Value Ledger is right. A test loads one month of data and requires equal counts for contacts, recommendations, accepted, rejected, pauses, held-back requests and overrides.

One difference is intended. If a person answers the same recommendation twice, the Value Ledger counts both answers in the month they were given, and Lightdash counts the last one.

### Checks in CI

- dbt builds and tests the `analytics` layer for a test tenant, as it does for the other layers.
- Every metric has a description that starts with an evidence label.
- `lightdash validate` finds charts that use a metric or column that no longer exists. It needs a running instance, so it runs before each deployment.

## Consequences

- A metric changes in one pull request, together with its model and tests.
- The Value Ledger keeps its own SQL. The duplication is accepted, because its figures must open their records one by one, and the test finds differences.
- Data can be up to one hour old. The dashboard remains the place for the current state.
- A full rebuild costs more each hour as history grows. If it becomes slow, a model may become incremental only if it also removes deleted accounts.
- Raising dbt to 1.10 affects every model, so it goes first and in its own change.
