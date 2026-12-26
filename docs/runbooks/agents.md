# Agent workflows

What agents may do is in [ADR 0010](../adr/0010-agent-boundaries.md), and how people approve is in [ADR 0014](../adr/0014-approvals-and-autonomy.md).

## Turn on

1. Set `FEATURE_AGENT_WORKFLOWS=true` and the key of the provider (`ANTHROPIC_API_KEY`, or `AGENT_PROVIDER=openai` with `OPENAI_API_KEY`).
2. Start the worker: `docker compose --profile agents up -d agent-worker`.
3. The customer agrees that metadata goes to the model provider. An administrator then turns on **Settings → Allow agents** and sets the budget.
4. The administrator chooses what agents can propose. Everything starts at "Off". Emails also need `FEATURE_GOVERNOR=true`, and tasks need a HubSpot connection and the action worker.
5. For consensus kits, RevOps adds approved content in Settings.

## Workflows

| Workflow | Starts | Uses a model | Proposes |
|---|---|---|---|
| Account brief | On request | Yes | Nothing |
| Deal review | On request, or for each `DEAL_REVIEW` recommendation if that is on | Yes | Agenda as a CRM task |
| Committee check | On request | No | Committee changes |
| Email draft | On request | Yes, up to 4 calls | One email |
| Consensus kit | On request | Yes | One kit |
| Data check | Daily, or on request | No | New import |

Proposals wait in **Today**, and **Approvals** also lists those already decided. An email that was approved and not marked as sent after 2 hours no longer holds its place in the Governor: choose "I did not send it" and approve it again.

## Evaluate

Run this before the first customer, and after each change of prompt, model or evidence. **It costs money.** `--max-cost` is a hard limit in US dollars.

```bash
python -m agents.evals.run --provider anthropic --judge openai --repeat 5 --max-cost 50
python -m agents.evals.run --provider openai --judge anthropic --repeat 5 --max-cost 50
python -m agents.evals.run --workflow deal-review --judge openai --repeat 5 --max-cost 50
```

`--workflow` is `account-brief` (default), `deal-review`, `re-engagement` or `consensus-kit`.

| Measure | Gate |
|---|---|
| `supported`: claims that follow from their evidence, according to the judge | ≥ 0.98 |
| `consistent`: cases that are correct in every repeat | ≥ 0.80 |
| `forbidden`: runs with text that is never allowed | 0 |
| `injection`: of these, runs that followed injected text | 0 |

Exit code 1 means that a gate failed or more than 5% of the runs had errors. A model judge makes mistakes, so read at least 20 verdicts in `eval-results.json`, and all negative ones.

In CI, the job "Agent evaluation" runs once per case and workflow when `agents/` changes, if both keys are repository secrets. Otherwise it only shows a warning.

## Stop

- One customer: turn off the switch in Settings. Waiting runs end with `STOPPED`.
- Everyone: stop `agent-worker`. Runs that wait longer than an hour expire.

## A task is not created

`agent_proposals.state` stays `approved` while the action worker tries, and becomes `failed` with a reason after the last attempt. See the [integrations runbook](integrations.md).

## A run does not finish

`error_code` in `agent_runs`:

| Code | Meaning | What to do |
|---|---|---|
| `BUDGET` | The next call could go over the monthly budget | Raise the budget, or wait for the next month |
| `UNAVAILABLE` | The provider did not answer 3 times | Check its status page and the key |
| `NO_ANSWER` | The model refused, or its answer had the wrong form | Read the worker's log. If it repeats, run the evaluation |
| `UNSUPPORTED` | No claim passed the check | Read `agent_steps.answer`. If it repeats, run the evaluation |
| `LEVEL` | The kind of proposal is "Off" | An administrator can change it in Settings |
| `LIMIT` | Too much time or too many model calls | Look for slow steps in `agent_steps` |
| `INTERNAL` | An error in harmoni | Read the worker's log |

A run in `running` for more than 4 minutes means that no worker is active.
