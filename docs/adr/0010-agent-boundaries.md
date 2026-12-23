# 0010: Agents read and propose, code decides and executes
**Status**: Accepted
**Date**: 2026-12-22

## Context

Language models can summarize an account better than fixed text. They can also invent facts, follow instructions hidden in the data they read, and cost money without a limit. The [evaluation gates](../RESEARCH.md#67-evaluation) require zero actions caused by injection and zero access to another tenant.

Accounts contain text that outsiders write: job titles, names, deal stages and page titles.

## Decision

### The model has no tools

Each workflow is a fixed sequence in code: collect evidence, ask the model for fields in a schema, check them, store them. The model cannot choose an account, run a query or call a service. Even a fully successful injection can only change the text of one draft.

- `agents/evidence.py` reads one account in a read-only transaction. The tenant comes from the database connection.
- `agents/` cannot import dispatchers, Governor writes, `orchestrator` or anything else that acts. A test follows every import, also through other modules.

### Text from outside does not reach the model

Titles become general roles from a fixed list ("finance executive"). Names, addresses, deal stages, page titles and the company's name are left out. The model receives counts, dates, scores, amounts and fixed words. This also follows decision D3: metadata only, no email or note content.

### Every claim is checked by code

A claim is shown only if it cites evidence that exists in this account and uses only numbers from that evidence. The model gets one chance to correct refused claims. The rest is left out, and a brief without any valid claim fails.

Code cannot check whether a sentence without numbers follows from its evidence. The evaluation measures that, and the page shows the evidence next to the claims.

### Runs are rows in PostgreSQL

| Rule | Value |
|---|---|
| One open run per account and workflow | Unique index |
| Finished steps are stored and not repeated after a restart | `agent_steps` |
| A worker that stops loses its run | After 4 minutes. A late worker cannot write |
| Time and model calls per run | 3 minutes, 4 calls |
| Attempts | 3, for temporary failures only |
| Monthly budget per tenant | 20 USD by default. The highest possible cost is reserved before each call |
| Prompts and answers | Deleted after 30 days. Costs stay |

### Off by default, twice

`FEATURE_AGENT_WORKFLOWS` turns the feature on for the installation. An administrator must also turn it on for the tenant, because data goes to a model provider. Turning it off stops waiting runs.

### Two providers behind one interface

Anthropic (`claude-opus-5-6`) is the default and OpenAI (`gpt-6.3-astra`) the alternative. **The choice is provisional**: it depends on running the evaluation with both (decision D4), which needs API keys.

## Consequences

- **Quality is not measured yet.** The 60 cases, the runner and the CI job exist, but no real model has run them. Keep the feature off for customers until the gates pass.
- The brief can miss something that is visible only in a title or a deal stage.
- `claude-opus-5-6` requires that Anthropic keeps requests for 30 days. A customer that needs zero retention must use `AGENT_MODEL=claude-opus-5-5`. The provider must be listed as a subprocessor.
- If Anthropic's safety system declines a request, Anthropic runs it again on another Claude model. The page shows the model that answered.
- A call that ends without an answer counts at its highest cost, so the shown amount can be higher than the invoice.
- `api` installs both SDKs, because it shares the run code.
- A workflow that executes anything needs approval by a person first (Sprint 18), and external actions without approval need a new ADR.
