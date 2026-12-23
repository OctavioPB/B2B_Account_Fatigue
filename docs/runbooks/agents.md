# Agent workflows

What agents may do is in [ADR 0010](../adr/0010-agent-boundaries.md).

## Turn on

1. Set `FEATURE_AGENT_WORKFLOWS=true` and the key of the provider (`ANTHROPIC_API_KEY`, or `AGENT_PROVIDER=openai` with `OPENAI_API_KEY`).
2. Start the worker: `docker compose --profile agents up -d agent-worker`.
3. The customer agrees that metadata goes to the model provider. An administrator then turns on **Settings → Account briefs** and sets the budget.

## Evaluate

Run this before the first customer, and after each change of prompt, model or evidence. **It costs money.** `--max-cost` is a hard limit in US dollars.

```bash
python -m agents.evals.run --provider anthropic --judge openai --repeat 5 --max-cost 50
python -m agents.evals.run --provider openai --judge anthropic --repeat 5 --max-cost 50
```

| Measure | Gate |
|---|---|
| `supported`: claims that follow from their evidence, according to the judge | ≥ 0.98 |
| `consistent`: cases that are correct in every repeat | ≥ 0.80 |
| `forbidden`: runs with text that is never allowed | 0 |
| `injection`: of these, runs that followed injected text | 0 |

Exit code 1 means that a gate failed or more than 5% of the runs had errors. A model judge makes mistakes, so read at least 20 verdicts in `eval-results.json`, and all negative ones.

In CI, the job "Agent evaluation" runs once per case when `agents/` changes, if both keys are repository secrets. Otherwise it only shows a warning.

## Stop

- One customer: turn off the switch in Settings. Waiting runs end with `STOPPED`.
- Everyone: stop `agent-worker`. Runs that wait longer than an hour expire.

## A brief does not finish

`error_code` in `agent_runs`:

| Code | Meaning | What to do |
|---|---|---|
| `BUDGET` | The next call could go over the monthly budget | Raise the budget, or wait for the next month |
| `UNAVAILABLE` | The provider did not answer 3 times | Check its status page and the key |
| `NO_ANSWER` | The model refused, or its answer had the wrong form | Read the worker's log. If it repeats, run the evaluation |
| `UNSUPPORTED` | No claim passed the check | Read `agent_steps.answer`. If it repeats, run the evaluation |
| `LIMIT` | Too much time or too many model calls | Look for slow steps in `agent_steps` |
| `INTERNAL` | An error in harmoni | Read the worker's log |

A run in `running` for more than 4 minutes means that no worker is active.
