# Architecture

> Technical reference for [harmoni · B2B Account Fatigue](../README.md).

## How It Works

```mermaid
flowchart LR
    H[HubSpot] --> K[Kafka<br/>validated events]
    A[API signals] --> K
    K --> C[Consumer<br/>finds the account]
    C --> P[(PostgreSQL<br/>one schema per tenant)]
    P --> J[Hourly jobs<br/>scores and actions]
    J --> P
    P --> API[API] --> D[Dashboard]
    P --> W[Webhook worker] --> S[Customer systems]
    P --> X[Action worker] --> Y[HubSpot, Slack, email]
    Z[Agents] --> M[MCP server] --> P
```

- **No lost or repeated events.** The consumer confirms a message to Kafka only after the database write succeeds, and `event_id` is unique.
- **All channels.** Emails, calls, meetings, webinar invitations and social messages are stored in one contact history with direction and sender type.
- **HubSpot.** The first import covers 90 days and resumes after an interruption. Notifications from HubSpot start a sync, and the sync reads the data. harmoni reads metadata, not message content.
- **Settings per customer.** Thresholds, weights and pause lengths are a versioned playbook. Every score and action records its version.
- **One tenant's failure does not stop the others.** Jobs run separately for each tenant.

**Account Fatigue Score** (0–100, refreshed every 30 min): measures collective outreach frequency, engagement decay, unsubscribe signals, and contact concentration across the committee. A HIGH or CRITICAL score recommends a pause of 7 or 30 days. The Outreach Governor applies it to senders that ask, and HubSpot workflows can read it from the company.

**Intent Score** (0–100, refreshed every 4 hr): aggregates weak signals from multiple committee members, weighted by role and recency, into a single account-level intent reading using the Intent Network Model.

**Next Best Action**: the system selects one recommended action per account — `COOLDOWN`, `NURTURE`, `RE_ENGAGE`, `ACCELERATE`, `EXEC_ESCALATION`, `PRICING_TRIGGER`, or `DEAL_REVIEW` — based on the intersection of all three scores. New actions are sent to registered webhooks.

## Tech Stack

| Layer | Technology |
|---|---|
| Event streaming | Apache Kafka + Confluent Schema Registry |
| Workflow orchestration | Apache Airflow 2.9 |
| Data transformation | dbt (staging → intermediate → mart, SCD Type 2) |
| Operational database | PostgreSQL 15 |
| Analytics store | PostgreSQL. ClickHouse is provisioned but not used yet |
| Internal analytics | Lightdash, optional. Reads one dbt layer per tenant, without personal data |
| Real-time state | Redis 7 (cooldown locks, rate limiting) |
| ML / scoring | Python 3.11 + scikit-learn |
| Agent workflows | Anthropic or OpenAI models, runs in PostgreSQL |
| Backend API | FastAPI + Pydantic v2 (multi-tenant, JWT auth) |
| Connection pooling | PgBouncer (transaction mode) |
| Frontend dashboard | Next.js 16 (App Router, TypeScript strict) |
| Infrastructure | Terraform + Docker Compose |
| Observability | Prometheus alert rules, Grafana dashboards |

## Project Structure

```
harmoni/
├── api/                    # FastAPI multi-tenant REST API
│   ├── routers/            # accounts, webhooks, tenants, health
│   ├── middleware/         # auth, audit, rate limiting, security headers
│   ├── db/                 # Read queries
│   ├── webhooks/           # Outbox and delivery
│   ├── migrations/         # SQL used by the baseline migration
│   └── tests/
├── ingestion/              # Kafka CEP layer
│   ├── kafka/              # producers, consumers, schema registry client
│   ├── hubspot/            # OAuth, import and incremental sync
│   ├── connectors/         # CRM, web, email, webinar source connectors
│   └── schemas/            # Avro schemas for all event types
├── storage/                # Connection pool, tenant schemas, encryption, migrations
├── identity/               # Account identity resolution engine
├── scoring/
│   ├── fatigue/            # Account Fatigue Score engine
│   ├── intent/             # Intent Network Model
│   ├── churn/              # Churn Predictor and time to loss
│   ├── recovery/           # Contact load and when it falls
│   ├── logistic.py         # Calibrated model with ranges, used by intent and churn
│   └── registry.py         # Versions, activation and rollback
├── governor/               # Contact limits for every sender
├── orchestrator/
│   ├── rules/              # Deterministic NBA rules engine (production)
│   ├── decision_log.py     # Decisions, responses and outcomes
│   ├── experiments/        # Controlled variation, tests by account, estimates of effects
│   ├── actions/            # HubSpot, Slack and email messages, and their worker
│   └── rl/                 # Bandit in shadow mode — isolated, never in prod paths
├── agents/                 # Workflows that prepare work: evidence, model providers, runs, evaluation
├── mcp_server/             # The Governor as tools for agents
├── pipelines/
│   ├── jobs.py             # Score, action and dbt jobs, per tenant
│   ├── models.py           # Command to activate or roll back a model
│   ├── reports/            # Coordination Gap Report, Value Ledger, priority list, weekly summary
│   ├── replay.py           # Past decisions under another playbook
│   ├── dags/               # Airflow DAG definitions
│   └── dbt/                # dbt project (SCD Type 2 models, analytics layer and metrics)
├── dashboard/              # Next.js 16 RevOps / CMO dashboard
├── integrations/hubspot/   # Card for HubSpot companies
├── infra/
│   ├── terraform/          # Cloud infrastructure (VPC, Kafka, PostgreSQL)
│   ├── docker/             # PgBouncer config, Postgres init SQL
│   ├── lightdash/          # Charts and dashboards as code
│   ├── alerting/           # Prometheus alert rules
│   └── load_tests/         # Locust + Kafka load test scripts
└── docs/
    ├── adr/                # Architecture Decision Records
    ├── runbooks/           # Incident response, partner onboarding
    └── backlog/            # Post-beta roadmap
```

## Key Architecture Decisions

| ADR | Decision |
|-----|----------|
| [0001](adr/0001-account-key-is-normalized-domain.md) | Account key is the normalized email domain |
| [0002](adr/0002-scd-type-2-for-account-history.md) | SCD Type 2 for immutable account history |
| [0003](adr/0003-kafka-avro-schema-registry.md) | All Kafka messages require a registered Avro schema |
| [0004](adr/0004-rl-orchestrator-behind-feature-flag.md) | RL orchestrator is feature-flagged and isolated |
| [0007](adr/0007-owasp-security-hardening.md) | OWASP ASVS v4.0 Level 2 security hardening |
| [0008](adr/0008-tenant-isolation.md) | One schema and database role per tenant |
| [0009](adr/0009-outreach-governor.md) | Every sender asks the Outreach Governor, and PostgreSQL decides |
| [0010](adr/0010-agent-boundaries.md) | Agents read and propose, code decides and executes |
| [0011](adr/0011-recovery-model.md) | Contact load halves over time. A learned model sets pause lengths only after a test |
| [0012](adr/0012-decision-logging-and-controlled-variation.md) | Every action, response and outcome is recorded |
| [0013](adr/0013-integrations-agents-and-comparison.md) | Messages leave through one queue, agents use MCP, and pilots compare accounts at random |
| [0014](adr/0014-approvals-and-autonomy.md) | Approvals are tied to exact content, and autonomy stops at level 2 |
| [0015](adr/0015-lightdash-for-internal-analytics.md) | Lightdash for internal analytics |
| [0016](adr/0016-metrics-in-dbt.md) | Metrics are defined once, in dbt, with their kind of evidence |
| [0017](adr/0017-analytics-access-and-personal-data.md) | Analytics uses one read-only role per tenant and no personal data |
