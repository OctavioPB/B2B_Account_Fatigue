# 0018: Incremental facts are rebuilt by load time, in whole periods
**Status**: Accepted
**Date**: 2026-12-26

## Context

`fct_account_signal_hourly` and `fct_committee_engagement` are incremental, with `delete+insert`. Each run read the signals with `occurred_at > now() - 3 days`, grouped them by hour or day, and replaced the rows with the same key. That lost data in two ways, without an error:

- **Periods cut in two.** The limit almost never falls at the start of an hour or a day. The run read only the last part of that period, then replaced the complete row with a partial count.
- **Late signals.** A signal that occurred ten days ago and arrives today enters `int_account_signals`, which filters by `ingested_at`. The facts filtered by `occurred_at`, so they never read it.

Only a full refresh corrected the counts. No dbt test compared the facts with their source.

## Decision

- **The filter uses the load time.** A run looks for signals in `int_account_signals` with `_dbt_loaded_at` later than the last `_refreshed_at` of the fact table, minus `incremental_lookback_days`.
- **Each period is rebuilt complete.** The run then reads every signal of each hour or day that contains one of those signals.
- **The watermark is the table's own last refresh**, not `now()`. After an outage longer than the lookback, the next run still finds what is missing.

`int_committee_composition` had a related error. It read the versions of each person with `dbt_updated_at > now() - 3 days`. When someone's title or role changes, the snapshot closes the previous version but does not change its `dbt_updated_at`. If that version was older than 3 days, the model never read that it had closed. The person then had two current versions, and `fct_committee_engagement` counted their signals twice.

- **`int_committee_composition` is a table, rebuilt completely on each run.** It has one row for each version of each person, so the cost is small.

| Alternative | Why not |
|---|---|
| Round the limit down with `date_trunc` | Corrects the periods cut in two, but not the late signals |
| A longer lookback | Moves both problems further back and reads more on each run |
| Rebuild the tables completely, as in [0016](0016-metrics-in-dbt.md) | Correct and simpler, but the cost grows with all the history |

## Checks in CI

`test_incremental_facts_match_a_full_rebuild` in `pipelines/tests/test_jobs.py` loads signals on both sides of the limit and one late signal, runs dbt twice, and requires the same counts as a full refresh. It fails with the previous filter.

`test_a_new_title_leaves_one_current_version` changes the title of a person whose first version is ten days old, and requires one current version and one counted signal. In every run, a dbt test also requires one current version per person.

## Consequences

- **Rows that are already wrong stay wrong** until a full refresh of the two facts. Run it once for each tenant, as described in the [dbt README](../../pipelines/dbt/README.md#incremental-facts).
- A late signal makes the run read its whole hour or day again. The cost depends on how many periods received signals, not on the length of the history.
- **Not covered:** if a contact joins the committee after its signals were processed, `fct_committee_engagement` can lack the older ones until a full refresh.
