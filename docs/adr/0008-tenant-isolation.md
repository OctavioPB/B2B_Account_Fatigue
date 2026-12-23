# 0008: Tenant isolation by schema and database role
**Status**: Accepted
**Date**: 2026-12-22

## Context

Each customer's CRM data must stay out of reach of every other customer. Filtering rows by `tenant_id` depends on every query being right. PgBouncer uses transaction pooling, so a setting made for one session can reach the next customer's request.

## Decision

- Each tenant has its own PostgreSQL schema and a role that can use only that schema.
- Every tenant query runs in a transaction that starts with `SET LOCAL ROLE` and `SET LOCAL search_path` (`storage/tenancy.py`). Both settings end with the transaction.
- The access token only says which tenant it belongs to. The schema, plan and limits come from the tenant record.
- Shared tables (tenants, users, webhooks, connections, audit log) stay in `public`. Tenant roles cannot read them, and their queries always filter by tenant.
- Kafka messages carry `tenant_id` and are keyed by tenant and account. Redis keys start with the schema name. Access logs include the tenant.
- Jobs and dbt run once per tenant.

## Consequences

- A wrong query fails or returns nothing instead of showing another tenant's data.
- `api/tests/test_isolation.py` tries every route in the API description, so a new route is tested without changing the test. `storage/tests/test_pgbouncer.py` repeats the check with 800 parallel transactions over a pool of 3 connections.
- Migrations run once per tenant. This is slower with hundreds of tenants, and one failure does not stop the rest.
- Queries on `public` tables still depend on their tenant filter. Keep them in the few modules that have them now.
- A customer that needs physical separation needs its own database. `TENANT_ISOLATION_MODE=database` is not implemented.
