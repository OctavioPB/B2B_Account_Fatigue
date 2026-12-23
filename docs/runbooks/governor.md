# Outreach Governor

Rules and reasons: [ADR 0009](../adr/0009-outreach-governor.md).

## Switch it on for a customer

1. Set `FEATURE_GOVERNOR=true` and restart the API. Every tenant begins in `observe`, which stops nothing.
2. Register each sender under **Governor → Agents and tools**. Allow only the channels and purposes it needs. Do not allow `SUPPORT`, `SECURITY`, `BILLING` or `LEGAL` for sales or marketing tools, because these have no limit.
3. Observe for two weeks. Review **Requests over a limit** with the customer. If many of them were good contacts, raise the limits in the playbook.
4. Change to `warn`, and to `enforce` when fewer than 30% of conflicts would need an override.

To stop enforcing at once, change the mode back to `observe`.

## Alerts

| Alert | Check |
|---|---|
| `GovernorUnavailable` | API and PostgreSQL. Automated senders wait. People can override. Redis is not needed |
| `GovernorLatencyHigh` | Many requests for one account wait for each other. Look for `pg_advisory_xact_lock` in `pg_stat_activity`. Then check the connection pool (`DATABASE_POOL_MAX`) |
| `GovernorOverrideRateHigh` | The limits are probably wrong. Compare override reasons on the page |

The metrics come from `/metrics`, which needs `METRICS_TOKEN`.

## Credential lost or leaked

**Governor → Agents and tools → New credential**. The old one stops working on the next request.

## Measure response time

```bash
python -m infra.load_tests.governor_latency
```

It starts its own database and API, and sends requests for 200 accounts from 20 clients. The target is a p99 below 100 ms.
