# 0013: Integrations, agents and the controlled comparison
**Status**: Accepted
**Date**: 2026-12-22

## Context

Limits help only where people work: in HubSpot, in Slack and in the agents they use. harmoni must also show what the limits change, without claiming effects that the data cannot support.

## Decision

### Messages leave through one queue

Every message to HubSpot, Slack or email is a row in `action_deliveries`, with a unique key per action and destination. One worker (`orchestrator.actions.worker`) sends them, tries again up to 6 times, and shows failures in Settings.

- Everything is off until an administrator turns it on.
- Slack receives only actions that need a person: pause, deal review, executive escalation and pricing. The weekly summary covers the rest.
- A Slack response uses the same code as the dashboard. The person needs a harmoni account with the same email and a role that may respond.
- Messages contain companies, not contacts.

### HubSpot enforces pauses through its own workflows

harmoni writes `harmoni_outreach_status` (`AVAILABLE` or `PAUSED`) and four more properties to each company. The customer's workflows use the status to stop enrollment. harmoni does not change workflows or remove anyone from them.

Write permissions are optional when connecting. Without them the connection stays read-only.

### Agents use MCP and OAuth

`mcp_server` offers five tools: check, reserve, confirm, release and account state. It calls the same Governor as everyone else.

- The agent registers itself, and an administrator approves it in the dashboard. The page shows where the answer goes, because the agent's name is not verified.
- An approved agent is a Governor sender, with its own channels and daily limit. Revoking it takes effect on its next request.
- Permissions are separate: `governor:read` and `governor:reserve`. The tenant always comes from the token, never from an argument.
- Refresh tokens work once. A second use revokes the grant.
- Agents cannot override a limit.

### The comparison is by account and fixed before enforcement

| Rule | Reason |
|---|---|
| Accounts are assigned, not people | One contact affects the whole committee |
| Assignment is random within each company size | Both groups have a similar mix |
| It must start before `enforce` | Later, the limits have already changed the accounts |
| Assignments cannot be changed | Nobody can move an account that performs well |
| Comparison accounts are only observed, have no HubSpot status, and no tool shows a limit for them | Otherwise the group is affected by the limits |
| The main result is chosen in advance: accounts that replied | Choosing it later finds differences by chance |
| No result under 20 accounts per group | The interval would be too wide to use |

### The Value Ledger keeps three kinds of numbers apart

Activity counts what happened. Association compares groups that people chose. Only the comparison supports a statement about cause, with a 95% interval. Every figure is the row count of one query, and the same query returns its records. There is no currency figure.

## Consequences

- HubSpot, Slack or email failures do not affect scores or limits.
- **Pauses in HubSpot depend on the customer's workflows.** Without the set-up in the [runbook](../runbooks/integrations.md), the status is only information.
- Disconnecting HubSpot leaves the last status there. The runbook explains the order.
- Part of the pilot accounts continue without limits on purpose. The customer must agree first.
- If enforcement is interrupted, the comparison is weaker, because both groups were equal in that time.
- The MCP limit per minute is counted in each process. The Governor's budgets are not, so they hold with any number of processes.
- Only dynamic client registration is supported, not Client ID Metadata Documents.
