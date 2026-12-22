# Observability

> Technical reference for [harmoni · B2B Account Fatigue](../README.md).

## Observability

- **Grafana dashboard**: `infra/grafana/dashboards/harmoni_overview.json` — import into Grafana pointed at your Prometheus datasource.
- **Alert rules**: `infra/alerting/rules.yml` — four Sev-1 PagerDuty triggers: Kafka consumer lag, Airflow DAG failure, API error rate, CRITICAL NBA dispatch failure.
- **Structured logs**: all services emit JSON logs. Ship to Loki or Datadog via Docker logging driver.
- **Health endpoint**: `GET /health` returns circuit breaker state for all external integrations.
