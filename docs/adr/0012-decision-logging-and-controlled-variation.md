# 0012: Decision logging and controlled variation
**Status**: Accepted
**Date**: 2026-12-22

## Context

To learn which actions help, harmoni must know what it knew at the time, what else it could have recommended, what people did and what happened next. The rules always choose the same action in the same state. Past data alone therefore cannot show what an alternative would have achieved.

## Decision

**Record every new action** in three append-only tables per tenant:

| Table | Content |
|---|---|
| `nba_decisions` | Inputs, model and playbook versions, eligible actions, chosen action and its selection probability |
| `nba_events` | Shown, accepted, changed, rejected with a reason, executed, expired, and the person |
| `account_outcomes` | Reply, meeting, stage change, opt-out, won and lost at 7, 30 and 90 days |

- An action stays active until it expires or a different one replaces it. An hourly run that reaches the same conclusion does not create a new action, so each response belongs to one decision.
- Reasons for a rejection come from a short list. There is no free text, which could contain personal data.
- Outcomes are computed two days after the period ends, so late CRM updates are included.

**Controlled variation** is off by default (`FEATURE_EXPLORATION`, Sprint 20). When it is on:

- It chooses only among actions that the rules already consider acceptable for that state, and records the real probability.
- `COOLDOWN`, `DEAL_REVIEW` and `EXEC_ESCALATION` never vary.

- Each tenant sets the share in its playbook, from 0 (the default) to 20%.
- `NURTURE` becomes `RE_ENGAGE` only when the fatigue score is known and low, because that adds contact.
- A chosen action stays until it expires. Drawing again each hour would make the recorded probability wrong.
- The first eligible action is always the choice of the rules. Replays compare with it.

**A test of one action** gives half of the accounts the alternative. An account keeps its group. The measure, the smallest difference that matters and the number of accounts are fixed before the start. Results use a confidence sequence, which stays valid no matter how often someone looks. The job ends a test when the alternative is clearly worse or causes more opt-outs.

**Effects** come only from decisions made at random. There is no estimate below 50 accounts per action or 10 events, or when the groups differ by more than 0.25 standard deviations.

Without variation or a test, every probability is 1.

## Consequences

- Every action can be traced from its inputs to the response and the outcome.
- Outcomes show association. Only assignment at random, by account, supports a claim of cause.
- Past decisions can be replayed with another playbook (`python -m pipelines.replay`). The replay shows which decisions would differ, not what would have happened.
- Deleting an account deletes its log, which data deletion requests require.
