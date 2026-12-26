# Setup and configuration

> Technical reference for [harmoni · B2B Account Fatigue](../README.md).

## Prerequisites

- **Docker Desktop** 4.x+ (for the full local stack)
- **Python 3.11+** with [`uv`](https://github.com/astral-sh/uv)
- **Node.js 24+** and npm (for the dashboard)
- **Git**

## Setup

### 1. Clone and configure environment

```bash
git clone https://github.com/OctavioPB/B2B_Account_Fatigue.git
cd B2B_Account_Fatigue

cp .env.example .env
# Edit .env and set at least:
#   API_SECRET_KEY, HARMONI_ADMIN_TOKEN   openssl rand -hex 32
#   ENCRYPTION_KEY                        command in .env.example
```

### 2. Start the services

```bash
docker compose up -d --build
docker compose ps
```

This starts the databases, Kafka, Schema Registry, Airflow and the harmoni services: migrations, API, event consumer, webhook worker, action worker, CRM sync and dashboard. The API answers on port 8000 and the dashboard on port 3000.

To run the API and dashboard from source instead, start only what they need:

```bash
docker compose up -d postgres redis kafka schema-registry
```

### 3. Install Python dependencies

```bash
# API + ingestion + scoring (recommended for local development)
uv pip install -e ".[api,ingestion,scoring,dev]"

# Or install everything:
uv pip install -e ".[all,dev]"
```

### 4. Apply migrations and create a tenant

Compose applies migrations when it starts. From source, or to add a tenant:

```bash
python -m storage.migrate                                   # shared schema and every tenant
python -m storage.migrate --create-tenant acme --name Acme  # adds a tenant with its own schema
python scripts/create_user.py --tenant acme --email you@example.com --name You --role admin
```

The last command prints a link where you set your password. Then sign in at [localhost:3000](http://localhost:3000). The first page is **Today**. It stays empty until the first scores and actions exist.

### 5. Install dashboard dependencies

```bash
cd dashboard
npm install
cd ..
```

## Quick Start

### Run the API

```bash
uvicorn api.main:app --reload --host 0.0.0.0 --port 8000
```

OpenAPI docs: [http://localhost:8000/docs](http://localhost:8000/docs)  
Health check: [http://localhost:8000/health](http://localhost:8000/health)

### Run the dashboard

```bash
cd dashboard
npm run dev
```

Dashboard: [http://localhost:3000](http://localhost:3000)

**Try live demo** on the sign-in page needs no API and no account. It shows sample data.

To check a change:

```bash
npx tsc --noEmit
npx eslint .
npm test
```

### Run the test suite

```bash
# Unit tests only (no Docker required)
pytest -m "not integration and not smoke"

# Integration tests (requires docker-compose up)
pytest -m integration

# All tests with coverage
pytest --cov --cov-report=term-missing
```

### Refresh the scores

Airflow runs these jobs on a schedule. To run them now:

```bash
python -m pipelines.jobs all --tenant acme
```

### Produce test events

```bash
# Start the mock CRM signal generator
python -m ingestion.connectors.crm --mode mock --rate 10  # 10 events/sec

# Watch them land in Kafka
docker exec harmoni-kafka kafka-console-consumer \
  --bootstrap-server localhost:9092 \
  --topic harmoni.crm.contact_activity \
  --from-beginning
```

## Environment Variables

Full reference in [`.env.example`](../.env.example). Key variables:

| Variable | Description |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string |
| `REDIS_URL` | Redis connection string |
| `KAFKA_BOOTSTRAP_SERVERS` | Kafka broker address(es) |
| `API_SECRET_KEY` | JWT signing key (generate with `openssl rand -hex 32`) |
| `HARMONI_ADMIN_TOKEN` | Admin-only endpoint token |
| `ENCRYPTION_KEY` | Encrypts CRM tokens and webhook signing secrets |
| `HUBSPOT_CLIENT_ID`, `HUBSPOT_CLIENT_SECRET` | HubSpot app, needed to connect a CRM |
| `FEATURE_AGENT_WORKFLOWS` | `false`. Agent workflows, see the [runbook](runbooks/agents.md) |
| `FEATURE_RECOVERY_MODEL` | `false`. Recovery forecasts, see the [runbook](runbooks/models.md) |
| `FEATURE_EXPLORATION` | `false`. Controlled variation and tests, see the [runbook](runbooks/decisions.md) |
| `FEATURE_RL_ORCHESTRATOR` | Must remain `false` in production (see ADR 0004) |
| `LIGHTDASH_SECRET` | Needed only for internal analytics, see the [runbook](runbooks/lightdash.md) |
| `CLEARBIT_API_KEY` | Optional: account enrichment |
| `OPENAI_API_KEY` | Optional: auxiliary signal embeddings |
