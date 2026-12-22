# API and webhooks

> Technical reference for [harmoni · B2B Account Fatigue](../README.md).

## API Overview

All endpoints are under `/v1/`. JWT authentication is required (except `/health`).

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/health` | Liveness probe with circuit breaker status |
| `GET` | `/v1/accounts` | Paginated account list with score filters |
| `GET` | `/v1/accounts/{domain}` | Full account profile: scores, committee, active NBA |
| `GET` | `/v1/accounts/{domain}/fatigue` | Fatigue score + component breakdown |
| `GET` | `/v1/accounts/{domain}/intent` | Intent score + signal breakdown |
| `GET` | `/v1/accounts/{domain}/nba` | Current Next Best Action |
| `POST` | `/v1/accounts/{domain}/signals` | Ingest an ad-hoc signal |
| `POST` | `/v1/webhooks` | Register a partner webhook URL |
| `GET` | `/v1/webhooks` | List registered webhooks |
| `DELETE` | `/v1/webhooks/{id}` | Deregister a webhook |
| `POST` | `/v1/tenants` | Provision a new tenant (admin only) |

**Example — get an account profile:**

```bash
curl https://api.harmoni.io/v1/accounts/acme.com \
  -H "Authorization: Bearer ${PARTNER_JWT}" | jq '{
    fatigue: .fatigue.score,
    severity: .fatigue.severity,
    intent: .intent.intent_score,
    churn: .churn.churn_probability,
    nba: .current_nba.action_type
  }'
```

**Example — ingest a signal:**

```bash
curl -X POST https://api.harmoni.io/v1/accounts/acme.com/signals \
  -H "Authorization: Bearer ${PARTNER_JWT}" \
  -H "Content-Type: application/json" \
  -d '{
    "contact_email": "cto@acme.com",
    "signal_type": "pricing_page_view",
    "channel": "web",
    "metadata": {"page": "/pricing", "duration_seconds": 142}
  }'
```

## Webhook Events

Register a callback URL to receive real-time NBA events:

```bash
curl -X POST https://api.harmoni.io/v1/webhooks \
  -H "Authorization: Bearer ${PARTNER_JWT}" \
  -H "Content-Type: application/json" \
  -d '{
    "target_url": "https://hooks.your-app.com/harmoni",
    "event_types": ["nba.created", "fatigue.critical", "cooldown.set"]
  }'
```

All deliveries are signed with `X-Harmoni-Signature: sha256={hmac}` using your webhook's `signing_secret`. Verify signatures before processing.
