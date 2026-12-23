# 0014: Approvals are tied to exact content, and autonomy stops at level 2
**Status**: Accepted
**Date**: 2026-12-23

## Context

[ADR 0010](0010-agent-boundaries.md) lets agents read and propose. Sprint 18 adds proposals that have an effect: a task in the CRM, a change in the committee, an email, a kit for the customer and a new import. A person must decide, and the decision must apply to what the person read, not to what the text became later.

## Decision

### An approval holds a fingerprint

`agent_proposals` keeps the current content and its SHA-256 fingerprint. The fingerprint includes the proposal's id and kind, so it cannot be used for another proposal. The page sends it back with each decision.

- If someone edited the text in the meantime, the approval is refused.
- Before anything is carried out, code computes the fingerprint again and compares it with the latest approval.
- `agent_approvals` is append-only. It keeps the approved text, the person, the time and the reason for a rejection.
- Only text can be edited. The recipient, the person in a committee change and the imported objects cannot.
- A proposal expires. A new result of the same workflow replaces older open ones.

### Agents cannot carry out anything

`agents/` stores proposals. `orchestrator/approvals.py` decides and executes, and `agents/` cannot import it.

| Proposal | After approval | Highest level |
|---|---|---|
| `CRM_TASK` | The action worker creates one task in HubSpot | 2 |
| `COMMITTEE_UPDATE` | `is_active` changes. The next dbt snapshot adds an SCD Type 2 version | 1 |
| `MESSAGE_DRAFT` | A person copies and sends it | 1 |
| `CONTENT_KIT` | A person copies it | 1 |
| `DATA_FIX` | The next sync reads the import period again. Needs `admin` | 1 |
| `PLAYBOOK_CHANGE` | A new version of the playbook, if nobody saved another one since. Needs `revops` | 1 |

### Levels per tenant and kind

| Level | Meaning |
|---|---|
| 0 | No proposals. The default |
| 1 | A person approves each one |
| 2 | Carried out without asking. Internal and reversible only, so only `CRM_TASK` |

Level 3, external contact without approval, does not exist in the code. It needs its own ADR and a controlled test (Gate D).

### The Playbook Analyst uses no model

Once a month a job runs past decisions again with other settings, one small step at a time. It proposes the change that would have avoided the most rejections, if there are at least 5 and at least 3 for each accepted recommendation that would also be different. All numbers can be computed exactly, so a language model would only add errors. A change that a person rejected is not proposed again for 180 days.

### An email needs a person and the Governor

Approving an email reserves the contact with the Governor for 2 hours. A denial blocks the approval, and an opt-out blocks it also in the observe and warn modes. harmoni does not send email. The person who approved marks it as sent, which counts as a contact, or as not sent. An email that was not sent needs a new approval, because limits can change.

### Drafts use only what the customer already knows

The model that writes an email sees shared history: meetings, replies and webinars. It does not see scores, opens, contact counts or deal data. Code then refuses internal terms, pressure and commercial promises, and a second model step looks for other problems. A consensus kit cites only content that the company approved for customers.

## Consequences

- harmoni cannot check that a person sent the approved text, or sent it at all. It records what they say.
- Undoing a level 2 task means deleting it in HubSpot.
- Mark as unreachable depends on a bounce event. A temporary bounce that the source reports as final gives a wrong proposal, which is one reason for the approval.
- The text rules are lists of expressions in English. Drafts in another language are not supported.
- **Quality is not measured yet.** The evaluation cases exist, but no real model has run them, and no pilot user has rated a deal review.
