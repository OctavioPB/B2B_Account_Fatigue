# API and webhooks

> Technical reference for [harmoni · B2B Account Fatigue](../README.md).

## API Overview

All endpoints are under `/v1/`. A token is required, except for `/health`, sign-in and requests from HubSpot and Slack, which carry their own signature.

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
| `GET` | `/v1/accounts` | Accounts with their current scores and action, by page. `action_response` is null while the action waits for a person |
| `GET` | `/v1/accounts/{domain}` | Profile, scores, current action and evidence |
| `GET` | `/v1/accounts/{domain}/fatigue` | Fatigue score and its components |
| `GET` | `/v1/accounts/{domain}/intent` | Intent score and its signals |
| `GET` | `/v1/accounts/{domain}/committee-map` | Known people by department and role, and how the contact stands. No names |
| `GET` | `/v1/accounts/{domain}/recovery` | Contact load, expected date with its range, and a curve. `503` if `FEATURE_RECOVERY_MODEL` is off |
| `POST` | `/v1/accounts/{domain}/recovery/what-if` | The same with planned contacts: `{"contacts": [{"at": "2027-01-10T09:00:00Z", "channel": "EMAIL"}]}`. Up to 20, within 45 days. Stores nothing |
| `GET` | `/v1/accounts/{domain}/nba` | Current next best action |
| `GET` | `/v1/accounts/{domain}/timeline` | Recent contacts and responses, by role |
| `GET` | `/v1/accounts/{domain}/committee` | Activity per role and channel |
| `POST` | `/v1/accounts/{domain}/signals` | Send one signal |
| `GET` | `/v1/accounts/{domain}/benchmark` | Contact volume next to similar accounts. `null` for fewer than five |
| `GET` | `/v1/actions/{id}` | Full record of an action: inputs, eligible actions, responses and outcomes |
| `POST` | `/v1/actions/{id}/events` | Record a response. Only people can accept, change or reject |
| `GET` | `/v1/reports/coordination-gap` | Patterns in the last 90 days of contact history |
| `GET` | `/v1/reports/value/{month}` | Value Ledger of a month (`2026-12`) |
| `GET` | `/v1/reports/value/{month}/{figure}` | The records behind one figure |
| `POST` | `/v1/webhooks` | Register a webhook. The signing secret is returned only here |
| `GET` | `/v1/webhooks` | Registered webhooks |
| `GET` | `/v1/webhooks/deliveries` | Recent deliveries and their results |
| `DELETE` | `/v1/webhooks/{id}` | Remove a webhook |
| `GET` | `/v1/connections/hubspot` | Connection state and import progress |
| `GET` | `/v1/connections/hubspot/authorize` | URL where the customer approves the connection |
| `POST` | `/v1/connections/hubspot` | Finish the connection |
| `DELETE` | `/v1/connections/hubspot` | Disconnect and delete the stored tokens |
| `POST` | `/v1/integrations/hubspot/webhooks` | Change notifications from HubSpot |
| `GET` | `/v1/integrations/hubspot/card` | Data for the card in HubSpot, signed by HubSpot |
| `GET`, `POST`, `DELETE` | `/v1/connections/slack` | Slack connection. `/authorize` returns the approval page (`admin`) |
| `POST` | `/v1/integrations/slack/interactions` | Buttons in Slack, signed by Slack |
| `GET`, `PUT` | `/v1/connections/settings` | What is sent to HubSpot, Slack and email (`admin`) |
| `GET`, `POST` | `/v1/agents/authorization` | An agent's request for access, and the answer (`admin`) |
| `POST` | `/v1/governor/check` | Would a contact be allowed now? Holds nothing |
| `POST` | `/v1/governor/reservations` | Ask, and hold budget if the answer is `ALLOW` |
| `POST` | `/v1/governor/reservations/{id}/confirm`, `/release` | The contact happened, or will not happen |
| `GET` | `/v1/governor/accounts/{domain}` | Budget, next available date and current action |
| `POST` | `/v1/governor/overrides` | Contact against a limit, with a reason. People only |
| `GET` | `/v1/governor/overview` | Budgets, conflicts, overrides and bypasses of the last 7 days |
| `PUT` | `/v1/governor/mode` | `observe`, `warn` or `enforce` (`admin`) |
| `GET`, `POST`, `DELETE` | `/v1/governor/comparison` | Controlled comparison of a pilot. Changes need `admin` |
| `GET`, `POST` | `/v1/governor/senders` | Registered agents and tools. Adding one needs `admin` |
| `PATCH` | `/v1/governor/senders/{id}` | Revoke or restore a sender (`admin`) |
| `POST` | `/v1/governor/senders/{id}/credential` | Replace a credential (`admin`) |
| `GET` | `/v1/setup` | Steps until the scores and reports are useful, computed from the data |
| `GET` | `/v1/priority` | Accounts by net value within the weekly hours, accounts to leave alone, and each part of the formula |
| `GET`, `POST`, `DELETE` | `/v1/experiments` | Test of one action. Changes need `admin`. `503` if `FEATURE_EXPLORATION` is off |
| `GET` | `/v1/playbook` | Current thresholds, weights and pause lengths, with their limits |
| `GET` | `/v1/playbook/versions` | Every version |
| `POST` | `/v1/playbook/preview` | Accounts that a change would affect |
| `PUT` | `/v1/playbook` | Save a new version |
| `POST` | `/v1/auth/token` | Sign in |
| `POST` | `/v1/auth/password` | Set a password with a one-time token |
| `GET` | `/v1/users/me` | Who the token belongs to |
| `GET`, `POST` | `/v1/users` | People with access, and invitations |
| `GET`, `POST` | `/v1/users/reviews` | Access review, and its confirmation (`admin`) |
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

## Outreach Governor

Needs `FEATURE_GOVERNOR=true`. The rules and limits are in [ADR 0009](adr/0009-outreach-governor.md). An administrator registers each agent or tool under **Governor → Agents and tools** and gives it the credential, which is shown once and works only for the Governor.

```bash
curl -X POST https://api.harmoni.io/v1/governor/reservations \
  -H "Authorization: Bearer ${SENDER_CREDENTIAL}" -H "Content-Type: application/json" \
  -d '{"account": "acme.com", "recipient": "cfo@acme.com", "channel": "EMAIL",
       "purpose": "DEAL", "idempotency_key": "message-81"}'
```

```json
{"id": "…", "decision": "DELAY", "evaluated": "DELAY", "mode": "enforce",
 "rule_id": "account_limit", "reason": "The account's limit of 10 units in 7 days would be exceeded",
 "retry_at": "2026-12-24T09:12:00Z", "recipient_known": true, "expires_at": null}
```

What a sender must do:

1. Contact the account only if `decision` is `ALLOW`. Otherwise wait until `retry_at`, or stop if it is `null`.
2. Send `recipient` whenever possible. Without it, opt-outs cannot be checked and `recipient_known` is `false`.
3. Confirm after the contact, or release. A reservation ends after `hold_minutes` (15 by default, up to 1440).
4. Repeat a failed request with the same `idempotency_key`.
5. **Wait if there is no answer.**

`governor/client.py` does this for Python, and keeps people's overrides in a file until the service returns. Purposes: `PROSPECTING`, `MARKETING`, `DEAL`, `CUSTOMER_SUCCESS`, `REPLY`, and the essential `SUPPORT`, `SECURITY`, `BILLING`, `LEGAL`.

### Agents (MCP)

Needs `FEATURE_MCP_SERVER=true`. The address is `<MCP_PUBLIC_URL>/mcp` (Streamable HTTP, OAuth 2.1 with PKCE and dynamic client registration).

| Tool | Permission |
|---|---|
| `check_contact`, `get_account_state` | `governor:read` |
| `reserve_contact`, `confirm_contact`, `release_contact` | `governor:reserve` |

An administrator approves each agent in the dashboard. Set-up: [runbook](runbooks/integrations.md#agents).

## Certainty of Scores

Intent and churn scores include `evidence` and `trained_on`. Both are `null` for scores from before this existed.

```json
{"evidence": {"low": 0.21, "high": 0.78, "status": "insufficient", "missing": ["FEW_SIGNALS"]}, "trained_on": "SYNTHETIC"}
```

- `low` and `high` hold about 80% of the probability, in the unit of the score
- `status`: `enough`, `borderline` (the range crosses a limit) or `insufficient` (it crosses a limit and data is missing). Do not act on the number of an `insufficient` score
- `missing`: `NO_RECENT_SIGNALS`, `FEW_SIGNALS`, `FEW_ACTIVE_PEOPLE`, `ROLES_UNKNOWN`
- `trained_on`: `SYNTHETIC` or `TENANT`
- Churn also has `time_to_loss` for accounts with an open deal, after that model was learned and activated

## Agent Workflows

Needs `FEATURE_AGENT_WORKFLOWS=true` and the switch in Settings. Rules: [ADR 0010](adr/0010-agent-boundaries.md) and [ADR 0014](adr/0014-approvals-and-autonomy.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/v1/accounts/{domain}/brief` | Request a brief (`seller`). Returns the open request if there is one. `409` if agents are off |
| `GET` | `/v1/accounts/{domain}/brief` | The latest finished brief with its evidence. `state` belongs to the latest request |
| `POST` | `/v1/agents/runs/{id}/feedback` | `{"is_useful": false, "reason": "WRONG"}`. Reasons: `WRONG`, `NOTHING_NEW`, `MISSING`, `UNCLEAR` |
| `GET`, `PUT` | `/v1/agents/settings` | Switch, monthly budget, `levels` per kind of proposal and `auto_deal_review`. Only `admin` can change them |
| `GET`, `POST` | `/v1/accounts/{domain}/agents/{workflow}` | `deal-review`, `committee-coverage`, `re-engagement` or `consensus-kit`. A draft accepts `{"member_id": "..."}`. `409` if the level is 0 |
| `POST` | `/v1/agents/runs/{id}/conclusion` | What a deal review meeting decided: `{"decision": "CLOSE_LOST", "cause": "SPONSOR_SILENT", "loss_reason": "NO_BUDGET"}`. `loss_reason` only for `CLOSE_LOST` |
| `GET`, `POST` | `/v1/agents/data-quality` | Check of the data sources. Starting one needs `admin` |
| `GET`, `POST`, `DELETE` | `/v1/agents/content` | Text for consensus kits. Changes need `revops` |

An attempt ends after 3 minutes at most. Ask again every few seconds while `state` is `queued` or `running`.

### Approvals

Only a signed-in person with the role `seller` can decide. A data correction needs `admin`. Every decision sends the `content_hash` from the list, and `409` means that the content changed, the proposal is closed or the Governor blocked the contact.

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/v1/agents/proposals` | What waits, with its evidence. `?history=true` returns the latest 200 |
| `PUT` | `/v1/agents/proposals/{id}` | `{"content_hash": "...", "changes": {"subject": "..."}}`. Returns the new hash |
| `POST` | `/v1/agents/proposals/{id}/approve` | Approve and carry out |
| `POST` | `/v1/agents/proposals/{id}/reject` | `reason`: `WRONG_TIMING`, `ALREADY_DONE`, `MISSING_CONTEXT`, `WRONG_DATA`, `DISAGREE` |
| `POST` | `/v1/agents/proposals/{id}/sent`, `/withdraw` | The approved email was sent, or was not. Only for the person who approved it |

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
