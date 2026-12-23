# API and webhooks

> Technical reference for [harmoni · B2B Account Fatigue](../README.md).

## API Overview

All endpoints are under `/v1/`. A token is required, except for `/health`, sign-in and the HubSpot notifications, which carry their own signature.

People sign in with email and password. Systems use a token from `scripts/issue_jwt.py`. Each role includes the ones before it:

| Role | Can |
|---|---|
| `viewer` | Read |
| `seller` | Send signals and respond to actions |
| `revops` | Change the playbook and webhooks |
| `admin` | Manage people and CRM connections. Never given to a system |

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/health` | Liveness probe with circuit breaker status |
| `GET` | `/v1/accounts` | Accounts with their current scores, by page |
| `GET` | `/v1/accounts/{domain}` | Profile, scores, current action and evidence |
| `GET` | `/v1/accounts/{domain}/fatigue` | Fatigue score and its components |
| `GET` | `/v1/accounts/{domain}/intent` | Intent score and its signals |
| `GET` | `/v1/accounts/{domain}/nba` | Current next best action |
| `GET` | `/v1/accounts/{domain}/timeline` | Recent contacts and responses, by role |
| `GET` | `/v1/accounts/{domain}/committee` | Activity per role and channel |
| `POST` | `/v1/accounts/{domain}/signals` | Send one signal |
| `GET` | `/v1/accounts/{domain}/benchmark` | Contact volume next to similar accounts. `null` for fewer than five |
| `GET` | `/v1/actions/{id}` | Full record of an action: inputs, eligible actions, responses and outcomes |
| `POST` | `/v1/actions/{id}/events` | Record a response. Only people can accept, change or reject |
| `GET` | `/v1/reports/coordination-gap` | Patterns in the last 90 days of contact history |
| `POST` | `/v1/webhooks` | Register a webhook. The signing secret is returned only here |
| `GET` | `/v1/webhooks` | Registered webhooks |
| `GET` | `/v1/webhooks/deliveries` | Recent deliveries and their results |
| `DELETE` | `/v1/webhooks/{id}` | Remove a webhook |
| `GET` | `/v1/connections/hubspot` | Connection state and import progress |
| `GET` | `/v1/connections/hubspot/authorize` | URL where the customer approves the connection |
| `POST` | `/v1/connections/hubspot` | Finish the connection |
| `DELETE` | `/v1/connections/hubspot` | Disconnect and delete the stored tokens |
| `POST` | `/v1/integrations/hubspot/webhooks` | Change notifications from HubSpot |
| `GET` | `/v1/playbook` | Current thresholds, weights and pause lengths, with their limits |
| `GET` | `/v1/playbook/versions` | Every version |
| `POST` | `/v1/playbook/preview` | Accounts that a change would affect |
| `PUT` | `/v1/playbook` | Save a new version |
| `POST` | `/v1/auth/token` | Sign in |
| `POST` | `/v1/auth/password` | Set a password with a one-time token |
| `GET` | `/v1/users/me` | Who the token belongs to |
| `GET`, `POST` | `/v1/users` | People with access, and invitations |
| `PATCH` | `/v1/users/{id}` | Change a role or remove access |
| `POST` | `/v1/users/{id}/invite` | New one-time token |
| `POST` | `/v1/tenants` | Create a tenant (admin token) |

A score that has not been computed is `null` in the account profile and a `404` on its own endpoint. `data_as_of` is the time of the latest event, and `signal_coverage` lists connected and missing sources.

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
    "member_email": "cto@acme.com",
    "signal_type": "pricing_page_view",
    "channel": "web",
    "occurred_at": "2026-12-22T14:05:00Z",
    "metadata": {"page": "/pricing", "duration_seconds": 142}
  }'
```

**Example — reject an action:**

```bash
curl -X POST https://api.harmoni.io/v1/actions/${ACTION_ID}/events \
  -H "Authorization: Bearer ${USER_TOKEN}" -H "Content-Type: application/json" \
  -d '{"event_type": "REJECTED", "reason": "WRONG_TIMING"}'
```

Reasons: `WRONG_TIMING`, `ALREADY_DONE`, `MISSING_CONTEXT`, `WRONG_DATA`, `DISAGREE`. `CHANGED` needs `changed_to`. Rejecting a pause does not end it.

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

Events: `nba.created`, `nba.superseded`, `cooldown.set`, `cooldown.cleared`, `fatigue.high`, `fatigue.critical`, `churn.high`, `churn.critical`.

Each delivery has an `X-Harmoni-Signature: sha256={hmac}` header, computed over the body with the webhook's signing secret. Verify it before processing. A failed delivery is tried up to 8 times with increasing waits, so the same event can arrive more than once.
