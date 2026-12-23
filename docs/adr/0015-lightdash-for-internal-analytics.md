# 0015: Lightdash for internal analytics
**Status**: Accepted
**Date**: 2026-12-23

## Context

The dashboard answers "what should I do with this account?". It does not answer questions across accounts and time, such as whether pauses are becoming more frequent, which recommendations people reject, or which rule stops the most contact. Today each of these needs a new API route and a new page.

The transformations are already in dbt ([0006](0006-dbt-scd-type-2-and-data-lineage.md)). A tool that reads dbt can reuse the models, tests and descriptions.

| Option | Why it was or was not chosen |
|---|---|
| **Lightdash** | Reads metrics from the dbt project, so they are reviewed and tested with the models. The core has an MIT licence and can be self-hosted |
| Metabase or Superset | Both are mature, but their metrics would be defined in the tool, outside the dbt project |
| More dashboard pages | Best for customers, but every new question needs code in two languages |
| A hosted BI service | Customer data would leave harmoni's infrastructure |

## Decision

Use self-hosted Lightdash for **internal** analytics. The readers are the people who operate harmoni, not its customers.

- **Customers keep using the dashboard.** Lightdash is not embedded in it and is not linked from it.
- **It only reads.** Scores, limits and recommendations never depend on it. If Lightdash stops, nothing else changes.
- **It is optional.** The services start only with `docker compose --profile lightdash up`, like `agents` and `mcp`.
- **It uses only the open-source core.** Embedding, custom roles, service accounts and pre-aggregates need an [enterprise licence](https://docs.lightdash.com/self-host/enterprise-features), so the design does not depend on them.
- **Images have fixed versions**, never `latest`.
- **Product telemetry is off.** Lightdash sends it by [default](https://docs.lightdash.com/self-host/production-deployment-checklist).

### Services

| Service | Purpose |
|---|---|
| Lightdash | The application |
| PostgreSQL, separate from harmoni's | Its users, charts and encrypted connections |
| S3-compatible storage (MinIO) | Required to start. Holds query results and exports. A rule on the storage deletes them after one day |

The headless browser of the official setup is left out. It only makes images for exports and scheduled messages, and its licence (SSPL) needs a review before use.

Separate storage keeps Lightdash's extensions, migrations and restores away from customer data.

### Charts are code

Dashboards and charts are stored in the repository as YAML and deployed with the Lightdash CLI. A change made in the browser is a draft until it is in the repository. A new installation can therefore be rebuilt from the code.

### Demonstration data

harmoni has no customers yet. The demonstration uses its own tenant with synthetic accounts:

- Synthetic events pass through the event schemas and the event processor, without Kafka, and the real jobs compute the scores and recommendations. The charts then show what the engine does, not numbers written by hand.
- Every dashboard title includes "synthetic data".
- Only screenshots are published. The instance is not open to the internet.

How accounts reply is an assumption of the generator (`scripts/seed_demo.py`), so these charts are not evidence of results.

### Tenant selection

`lightdash deploy` accepts `--vars`, so the dbt variable `tenant_schema` chooses the tenant, as in the hourly run. The steps are in the [runbook](../runbooks/lightdash.md).

## Consequences

- New questions about existing metrics need no code.
- Three more services must be updated and backed up. Lightdash's database and its encryption key are needed to restore the connections.
- There are two places with charts. The rule is simple: if a customer needs it, it belongs in the dashboard.
- Metrics are written in Lightdash's own dbt syntax. Changing tools means rewriting them, but not the models.
- Showing Lightdash to customers needs a new decision about licence, isolation and personal data.

What a metric means is in [0016](0016-metrics-in-dbt.md), and who can read what is in [0017](0017-analytics-access-and-personal-data.md).
