# Priority, Tests and Learned Decisions

Rules: [ADR 0012](../adr/0012-decision-logging-and-controlled-variation.md) for variation and tests, [ADR 0004](../adr/0004-rl-orchestrator-behind-feature-flag.md) for the bandit, [ADR 0014](../adr/0014-approvals-and-autonomy.md) for playbook proposals.

## Priority list

Always available under **Today → Priority** and at `GET /v1/priority`. It changes nothing.

```
net value = open deals × risk that the action removes
          − hours × cost of an hour
          − open deals × 1% × fatigue score / 100   (not for a deal review)
```

- The team's weekly hours and the cost of an hour are in the playbook.
- Hours, removed risk and the 1% are **set by hand** in `pipelines/reports/priority.py`. They have not been measured. A measured effect on lost deals replaces the removed risk when one is published.
- An unknown fatigue score counts as 60.
- "Not ranked" means that the open deal has no amount or the churn risk is missing. Add the amount in the CRM.

## Turn on variation

1. Set `FEATURE_EXPLORATION=true` for the API and for the decision job.
2. Tell the sales team. Some recommendations then differ from the rules, and the text of each one says so.
3. Set "Share chosen at random" in the playbook. 10% is a cautious start.

Set the share to 0 to stop. Actions that are already active stay until they expire.

## Test one action

An admin starts it under **Today → Priority**. One test runs at a time.

| Status | Meaning | What to do |
|---|---|---|
| Too early | Fewer than 50 accounts with a result in a group | Wait |
| No clear difference yet | The interval includes zero | Wait |
| No clear difference | The same, with all planned accounts | End it and keep the rules |
| The alternative does better | The interval is above zero | End it. A change to the rules is a code change with a review |
| Worse, or more opt-outs | The interval shows harm | Nothing. The hourly decision job ended it |

The planned number of accounts is often in the hundreds or more. A small customer cannot finish a test for a small difference. Choose a larger one or do not start.

## Effects per action

The weekly job `learn` compares each action with `NURTURE`. Without variation or a test, the result is always "No estimate: too few accounts".

## Bandit in shadow mode

Run it in a separate process. The decision job refuses to start with this flag, so **never set it for Airflow or the API**.

```bash
FEATURE_RL_ORCHESTRATOR=true python -m orchestrator.rl.shadow run --tenant acme
FEATURE_RL_ORCHESTRATOR=true python -m orchestrator.rl.shadow report --tenant acme
```

`run` stores what the bandit would have chosen, week by week, from 200 decisions with an outcome. `report` checks three of the criteria. If all are met, the next step is a controlled test and a new ADR, not a switch.

## Playbook Analyst

The DAG `dag_playbook_analyst` runs on the first day of each month. By hand:

```bash
python -m pipelines.jobs analyze --tenant acme
```

It needs "Allow agents" and the level "People approve each one" for "Playbook change" in Settings. It does nothing if it ran in the last 25 days. The result is in `agent_runs`, also when there is no clear change. To undo an approved change, load the version before it in the playbook and save it.
