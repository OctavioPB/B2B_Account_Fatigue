# Setup and configuration

> Technical reference for [harmoni · B2B Account Fatigue](../README.md).

## Prerequisites

- **Docker Desktop** 4.x+ (for the full local stack)
- **Python 3.11+** with [`uv`](https://github.com/astral-sh/uv)
- **Node.js 20+** and npm (for the dashboard)
- **Git**

## Setup

### 1. Clone and configure environment

```bash
git clone https://github.com/OctavioPB/B2B_Account_Fatigue.git
cd B2B_Account_Fatigue

cp .env.example .env
# Edit .env — set API_SECRET_KEY and WEBHOOK_SIGNING_SECRET at minimum.
# Use `openssl rand -hex 32` to generate each secret.
```

### 2. Start the infrastructure stack

```bash
docker-compose up -d
```

This starts PostgreSQL, ClickHouse, Redis, Kafka, Zookeeper, Schema Registry, and Airflow (webserver + scheduler). Wait ~60 seconds for all health checks to pass:

```bash
docker-compose ps   # all services should show "healthy"
```

Airflow UI is available at [http://localhost:8080](http://localhost:8080) (user: `airflow`, password: `airflow`).

### 3. Install Python dependencies

```bash
# API + ingestion + scoring (recommended for local development)
uv pip install -e ".[api,ingestion,scoring,dev]"

# Or install everything:
uv pip install -e ".[all,dev]"
```

### 4. Run database migrations

`psql` is not required locally — run migrations through the Docker container:

```bash
# 1. Tenants + webhooks (API layer)
docker exec -i harmoni-postgres psql -U harmoni -d harmoni < api/migrations/001_tenants_webhooks.sql

# 2. Account identity schema (accounts, committee_members, aliases)
docker exec -i harmoni-postgres psql -U harmoni -d harmoni < identity/migrations/001_initial_accounts.sql
docker exec -i harmoni-postgres psql -U harmoni -d harmoni < identity/migrations/002_raw_event_tables.sql

# 3. Scoring tables (account_scores, account_fatigue_scores)
docker exec -i harmoni-postgres psql -U harmoni -d harmoni < scoring/migrations/001_account_scores.sql
docker exec -i harmoni-postgres psql -U harmoni -d harmoni < scoring/migrations/002_account_fatigue_scores.sql

# 4. NBA actions (next_best_actions)
docker exec -i harmoni-postgres psql -U harmoni -d harmoni < orchestrator/migrations/001_nba_actions.sql

# 5. Performance indexes + audit log (depends on all tables above)
docker exec -i harmoni-postgres psql -U harmoni -d harmoni < api/migrations/002_indexes.sql
docker exec -i harmoni-postgres psql -U harmoni -d harmoni < api/migrations/003_audit_log.sql
```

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

### Run the test suite

```bash
# Unit tests only (no Docker required)
pytest -m "not integration and not smoke"

# Integration tests (requires docker-compose up)
pytest -m integration

# All tests with coverage
pytest --cov --cov-report=term-missing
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
| `WEBHOOK_SIGNING_SECRET` | HMAC key for outbound webhook signatures |
| `FEATURE_RL_ORCHESTRATOR` | Must remain `false` in production (see ADR 0004) |
| `CLEARBIT_API_KEY` | Optional: account enrichment |
| `OPENAI_API_KEY` | Optional: auxiliary signal embeddings |
