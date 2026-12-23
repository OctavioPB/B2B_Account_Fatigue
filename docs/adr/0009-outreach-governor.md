# 0009: Outreach Governor
**Status**: Accepted
**Date**: 2026-12-22

## Context

People, sequences and agents contact the same buying committee without knowing about each other. Limits inside each tool cannot prevent this. harmoni needs one place that every sender asks first, with an answer that stays correct when many ask at the same moment.

## Decision

Code decides, never a language model. A sender **checks** (no effect), **reserves** (holds part of the budget), and then **confirms** or **releases**. A reservation ends after 15 minutes, or up to 24 hours if requested.

### Budget

One unit is one email or message to one person.

| | Units |
|---|---|
| Email, LinkedIn message, webinar invitation, meeting request | 1 |
| Phone call | 2 |
| Answer to something the person asked (`REPLY`) | Half |
| Essential message | 0 |

The playbook sets two limits for any 7 days: 10 units per account and 3 per person. At medium fatigue or above, or if fatigue is unknown, the account limit is halved. Contacts that arrive from the CRM without a reservation use the budget too.

### Rules, in order

| Rule ID | Result | Override |
|---|---|---|
| `sender_not_permitted` | `DENY`. The channel or purpose is not registered for this sender | Never |
| `essential_purpose` | `ALLOW` for support, security, billing and legal. Every use is recorded | – |
| `opted_out` | `DENY`. The person unsubscribed or reported spam | Never |
| `sender_limit` | `DELAY`. The sender reached its own daily limit | Yes |
| `account_paused` | `DELAY` to the end of the pause | Yes |
| `over_limit` | `DENY`. The contact is larger than the whole limit | Yes |
| `account_limit`, `person_limit` | `DELAY` to the date with enough budget | Yes |
| `within_limits` | `ALLOW` | – |

### Modes

`observe` records and always allows, `warn` allows and returns the reason, `enforce` applies the result. New tenants begin in `observe`. `opted_out` and `sender_not_permitted` apply in every mode.

### PostgreSQL decides, not Redis

The plan was an atomic Redis operation with a ledger in PostgreSQL. We use only PostgreSQL:

- Each approval must be in the ledger before the sender receives it, so Redis would not save a write.
- With two stores, a Redis restart between the two writes can approve one contact twice. Preventing that needs a fencing protocol.
- A transaction lock per account gives the same guarantee. Requests for different accounts do not wait for each other.
- The Governor continues to work while Redis is down.

### Failure

If the Governor does not answer, automated senders wait. A person can continue with an override and a reason, and the client records it when the service returns. Override reasons come from a short list.

### Credentials

Each sender has its own signed credential, bound to one tenant, with its own request limit. It works only for the Governor. Renewing or revoking it takes effect on the next request.

## Consequences

- Simultaneous requests cannot exceed a limit, and the ledger is the only state.
- Simultaneous requests for one account wait for each other for a few milliseconds each.
- **The Governor controls only senders that ask.** Reconciliation compares CRM activity with reservations and lists the contacts that bypassed it.
- The purpose is declared by the sender. Essential use is recorded and shown, so misuse is visible.
