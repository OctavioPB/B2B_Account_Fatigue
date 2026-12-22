# Architecture

> Technical reference for [harmoni · B2B Account Fatigue](../README.md).

## How It Works

```
CRM events ──┐
Web signals ──┤  Kafka CEP  ──▶  Account Identity  ──▶  Scoring Engine  ──▶  NBA Orchestrator
Email data ──┤  (schema-      (domain resolution,      (Fatigue Score,       (rules engine →
Webinar ──────┘   validated)    committee linking)      Intent Score,          action dispatch)
                                                        Churn Probability)
                                                              │
                                                        ┌─────▼─────┐
                                                        │  harmoni  │
                                                        │    API    │──▶ Partner webhooks
                                                        └─────▲─────┘
                                                              │
                                                        RevOps Dashboard
```

**Account Fatigue Score** (0–100, refreshed every 30 min): measures collective outreach frequency, engagement decay, unsubscribe signals, and contact concentration across the committee. A HIGH or CRITICAL score triggers an automatic cooldown.

**Intent Score** (0–100, refreshed every 4 hr): aggregates weak signals from multiple committee members, weighted by role and recency, into a single account-level intent reading using the Intent Network Model.

**Next Best Action**: the system selects one recommended action per account — `COOLDOWN`, `NURTURE`, `RE_ENGAGE`, `ACCELERATE`, `EXEC_ESCALATION`, `PRICING_TRIGGER`, or `DEAL_REVIEW` — based on the intersection of all three scores. Actions are dispatched to CRM systems and partner webhooks in real time.

## Tech Stack

| Layer | Technology |
|---|---|
| Event streaming | Apache Kafka + Confluent Schema Registry |
| Workflow orchestration | Apache Airflow 2.9 |
| Data transformation | dbt (staging → intermediate → mart, SCD Type 2) |
| Operational database | PostgreSQL 15 |
| Analytics store | ClickHouse |
| Real-time state | Redis 7 (cooldown locks, rate limiting) |
| ML / scoring | Python 3.11 + scikit-learn |
| Backend API | FastAPI + Pydantic v2 (multi-tenant, JWT auth) |
| Connection pooling | PgBouncer (transaction mode) |
| Frontend dashboard | Next.js 14 (App Router, TypeScript strict) |
| Infrastructure | Terraform + Docker Compose |
| Observability | Prometheus alert rules, Grafana dashboards |

## Project Structure

```
harmoni/
├── api/                    # FastAPI multi-tenant REST API
│   ├── routers/            # accounts, webhooks, tenants, health
│   ├── middleware/         # auth, audit, rate limiting, security headers
│   ├── migrations/         # SQL migration files
│   └── tests/
├── ingestion/              # Kafka CEP layer
│   ├── kafka/              # producers, consumers, schema registry client
│   ├── connectors/         # CRM, web, email, webinar source connectors
│   └── schemas/            # Avro schemas for all event types
├── identity/               # Account identity resolution engine
├── scoring/
│   ├── fatigue/            # Account Fatigue Score engine
│   ├── intent/             # Intent Network Model
│   └── churn/              # Churn Predictor
├── orchestrator/
│   ├── rules/              # Deterministic NBA rules engine (production)
│   ├── actions/            # CRM + webhook action dispatchers
│   └── rl/                 # RL experiments — isolated, never in prod paths
├── pipelines/
│   ├── dags/               # Airflow DAG definitions
│   └── dbt/                # dbt project (SCD Type 2 models)
├── dashboard/              # Next.js 14 RevOps / CMO dashboard
├── infra/
│   ├── terraform/          # Cloud infrastructure (VPC, Kafka, PostgreSQL)
│   ├── docker/             # PgBouncer config, Postgres init SQL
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
