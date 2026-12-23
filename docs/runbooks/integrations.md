# HubSpot, Slack, email and agents

Reasons: [ADR 0013](../adr/0013-integrations-agents-and-comparison.md). The worker is `action-worker` in Compose. It must run for anything to be sent.

## HubSpot: stop enrollment during a pause

1. **Settings → CRM connection**: if the connection was made before write access existed, disconnect and connect again, and allow the changes.
2. **Settings → Messages → Outreach status in HubSpot**. harmoni creates the properties and updates companies within a few minutes.
3. In HubSpot, for each workflow that contacts people:
   - Create an active segment of contacts whose associated company has **Outreach status** *Paused*.
   - In the workflow's settings, add this segment to the unenrollment or suppression list. HubSpot removes its members and does not enroll them.
4. Test with one company: set the status by hand and check that a contact is not enrolled.

Manual sequences do not read this property. Sellers see it on the company, and the Governor lists contacts that were made anyway.

**Before disconnecting HubSpot**, turn the status off and wait until the companies show *Available*. After disconnecting, harmoni cannot change them.

## HubSpot: tasks

An accepted recommendation becomes a task for the company's owner. If HubSpot refuses with 403, connect again and allow the changes.

## HubSpot: card

See [integrations/hubspot](../../integrations/hubspot/README.md).

## Slack

Once per installation, create an app at `api.slack.com/apps`:

| Setting | Value |
|---|---|
| Bot scopes | `chat:write`, `users:read`, `users:read.email` |
| Redirect URL | `SLACK_REDIRECT_URI` |
| Interactivity request URL | `https://<api>/v1/integrations/slack/interactions` |

Set `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET` and `SLACK_SIGNING_SECRET`.

Per customer: **Settings → Messages → Connect Slack**, invite the app to a channel, and enter the channel ID. To respond, a person needs a harmoni account with the same email as in Slack and at least the seller role.

## Weekly summary by email

Set the `SMTP_*` variables. The server must support STARTTLS. Then choose the people in Settings. It is sent on Mondays from 08:00 UTC.

## Messages are not delivered

Settings shows the number and the last error. To see them all:

```sql
SELECT destination, key, attempts, error, created_at
FROM tenant_acme.action_deliveries WHERE state = 'FAILED' ORDER BY created_at DESC;
```

`GET /health` shows the circuit breakers of the API process. The worker has its own and logs them.

## Agents

1. Set `FEATURE_GOVERNOR=true`, `FEATURE_MCP_SERVER=true` and `MCP_PUBLIC_URL` (HTTPS outside a local computer).
2. `docker compose --profile mcp up -d mcp`
3. Add `<MCP_PUBLIC_URL>/mcp` to the agent. It opens a page where an administrator chooses channels and a daily limit.
4. Revoke it under **Governor → Agents and tools**.

## Comparison for a pilot

1. Explain to the customer that some accounts continue without limits, and agree on the share.
2. **Governor → Controlled comparison → Start**, while the mode is `observe` or `warn`.
3. Change to `enforce`. Counting starts then.
4. Read the result under **Value**. "No clear difference" is a result. Do not report the direction of a difference whose interval includes zero.
