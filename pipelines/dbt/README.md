# harmoni dbt Project

Data transformation layer for the harmoni Revenue Intelligence platform.

## Model Architecture

```
sources (raw PostgreSQL tables)
    └── staging/   (stg_*)    — cast, rename, light filter       → PostgreSQL views
         └── intermediate/ (int_*) — cross-source joins, signal unification → PostgreSQL incremental
              └── marts/
                   ├── dimensions/ (dim_*) — current-state views over SCD snapshots → PostgreSQL views
                   └── facts/      (fct_*) — hourly aggregations                   → PostgreSQL incremental

snapshots/ (snap_*)  — SCD Type 2 via dbt snapshot                 → PostgreSQL snapshots schema
```

## Quick Start

The jobs run dbt once per tenant, with the right schema and connection:

```bash
python -m pipelines.jobs dbt --tenant acme
```

Each tenant's models go to `dbt_<tenant>_<layer>` schemas.

## Source Systems

| Source table | Source system | dbt staging model |
|---|---|---|
| `raw_web_pageviews` | Web pixel / server logs | `stg_web_pageviews` |
| `raw_email_engagements` | HubSpot / Outreach / Mailchimp | `stg_email_engagements` |
| `raw_crm_contact_activities` | HubSpot / Salesforce / Pipedrive | `stg_crm_contact_activities` |
| `raw_webinar_attendances` | Zoom / GoToWebinar | `stg_webinar_attendances` |
| `accounts` | Identity resolution (Sprint 3) | `stg_accounts` |
| `committee_members` | Identity resolution (Sprint 3) | `stg_committee_members` |

## SCD Type 2 Snapshots

`snap_accounts` and `snap_committee_members` track every change to the
corresponding operational tables using `strategy=timestamp` on `updated_at`.

**Immutability hard rule (ADR 0002, CLAUDE.md Section 10)**: Never `UPDATE`
or `DELETE` rows in the `snapshots` schema. Historical rows are immutable.
The `assert_no_scd_mutations` singular test enforces this on every DAG run.

## Incremental Facts

`fct_account_signal_hourly` and `fct_committee_engagement` rebuild every hour or day
that received a signal since the last refresh, even if the signal occurred long ago.
The reasons are in [ADR 0018](../../docs/adr/0018-incremental-facts-by-load-time.md).
`int_committee_composition` is not incremental: each run rebuilds it.

Tables built before these changes can hold partial or double counts. Rebuild them once per tenant,
with the `DBT_PG_*` variables of `profiles.yml.example` set:

```bash
dbt run --full-refresh --select fct_account_signal_hourly fct_committee_engagement --vars '{tenant_schema: tenant_acme}'
```

## dbt Tests

- `test_incremental_facts_match_a_full_rebuild` (pytest, in `pipelines/tests/test_jobs.py`) — compares the incremental facts with a full refresh
- `test_a_new_title_leaves_one_current_version` (pytest, same file) — a change of title must not count signals twice
- `not_null` and `unique` on all surrogate and natural keys
- `accepted_values` on all enum columns (source_system, signal_strength, etc.)
- `assert_no_scd_mutations` — custom: verifies no historical snapshot rows were mutated
- `assert_snapshot_has_current_row` — custom: verifies every entity has exactly one current row

## Meta Tag Requirements

All models must carry:
```yaml
meta:
  owner: "data-engineering"
  source: "<source_system>"
  refresh_cadence: "hourly"   # realtime | hourly | daily
```

## Naming Conventions

| Layer | Prefix | Example |
|---|---|---|
| Staging | `stg_` | `stg_web_pageviews` |
| Snapshot | `snap_` | `snap_accounts` |
| Intermediate | `int_` | `int_account_signals` |
| Fact | `fct_` | `fct_account_signal_hourly` |
| Dimension | `dim_` | `dim_account` |
