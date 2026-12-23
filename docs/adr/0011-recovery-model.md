# 0011: Contact load that accumulates and recovers
**Status**: Accepted. Version 1 is shown, version 2 waits for real data
**Date**: 2026-12-23

## Context

The fatigue score says how loaded an account is today. It does not say when the account can take contact again, so pauses have fixed lengths: 7 days for HIGH and 30 days for CRITICAL. The same length for an account with four contacts a week and one with two is a guess.

## Decision

### Load

Each contact adds load, and load halves every *h* days. The load is divided by the level that the usual contact rate of the segment settles at, so 1 is an account at its usual rate. People see `level = 100 · (1 − 2^−load)`, which is 50 at the usual rate.

| Event | Load |
|---|---|
| Email, LinkedIn and other outbound contact | 1 |
| Phone call | 2 |
| Meeting, bounce | 0 |
| Unsubscribe | One week of usual contact |
| Spam report | Two weeks of usual contact |

An account is ready when its level falls below the MEDIUM threshold of the playbook. Without new contact the level can only fall.

### Version 1: values set by hand

The half-life is 7 days for SMB, 10 for mid-market and unknown, and 14 for enterprise. Nobody measured these values, and neither the loads in the table above. The range shown to people comes from the uncertainty we assign to the half-life: 80% between about 0.6 and 1.6 times the value. Version 1 is shown beside the score and changes no decision.

### Version 2: learned per tenant

The model learns from one relation: a loaded account answers less often within 7 days. Each segment starts at the value of version 1. Each account starts at its segment and moves away only as far as its own replies support. Data of different tenants is never combined (D6).

The values of version 1 stay if there are fewer than 150 contact days or 20 replies, or if replies do not clearly fall with load.

### Acceptance

The model is learned on the first 70% of the time and tested on the rest. The current score gets the same regression on the same rows, so only the measure of load differs. A version is accepted only if all of these are true on later data:

- At least 200 contact days, 30 accounts, 30 replies and 10 opt-outs
- It predicts replies better, and the 80% range of the gain does not include zero
- It predicts opt-outs better
- Its 80% ranges contain the real result 75% to 85% of the time

### What acceptance changes

A person activates an accepted version ([runbook](../runbooks/models.md)). It then sets the length of pauses to the expected date, within the limits of the playbook: 3 to 30 days for HIGH, 14 to 90 for CRITICAL. It does not decide whether a pause starts. That stays with the fatigue score and its thresholds.

The code refuses to activate a version that was not accepted. A rollback goes to the version before, or to the built-in values.

## What we know about it

**No real customer data has been used.** On simulated accounts that behave as the model assumes, with true half-lives of 6, 14 and 30 days and three runs each:

- Learned medians were near the truth for 14 days (10.9, 13.8 and 15.3) and too short for 30 days (21.7 to 26.3), because the starting value pulls them back.
- Replies and opt-outs were ranked better than with the current score in all nine runs. Seven passed the acceptance test.

This shows that the method finds the pattern when it exists. It does not show that real accounts recover like this.

## Consequences

- The forecast assumes that nobody contacts the account from now on, unless planned contacts are given.
- Replies are used as the sign of recovery. A reply also depends on the content and the timing, and people choose whom to contact, so the relation is not proof of cause. [ADR 0012](0012-decision-logging-and-controlled-variation.md) describes the variation that would be.
- Contacts older than 180 days are ignored.
- The level and the fatigue score measure different things and can disagree. The score also uses falling engagement and concentration on few people.
- Most tenants need months of history before a version can pass. Until then learning runs weekly and changes nothing.
