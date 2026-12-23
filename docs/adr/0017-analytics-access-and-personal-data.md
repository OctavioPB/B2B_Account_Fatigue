# 0017: Access to analytics and personal data
**Status**: Accepted
**Date**: 2026-12-23

## Context

[0008](0008-tenant-isolation.md) isolates tenants inside the application: each transaction takes the tenant's role. Lightdash ([0015](0015-lightdash-for-internal-analytics.md)) connects to PostgreSQL by itself, so this protection does not apply to it. It also lets people write queries, so hiding a field on a page protects nothing.

Personal data is close. `dim_committee_member` has names and emails, and `governor_decisions` and `nba_events` name the person who acted. harmoni reports on accounts and never ranks people.

| Option for isolation | Why it was or was not chosen |
|---|---|
| **One project and one database role per tenant** | PostgreSQL refuses a wrong query, as in 0008 |
| One project with a filter per tenant | Depends on every model having the right filter. In Lightdash, a model's [`sql_filter`](https://docs.lightdash.com/semantic-layer/tables) does not apply when it is joined to another model |
| One database copy per tenant | Strongest, but adds a copy process with little benefit for internal use |

## Decision

### One project and one role per tenant

Each tenant that uses analytics has its own Lightdash project, with its own database role, `bi_<tenant>`.

- The role can log in, and has `USAGE` and `SELECT` only on `dbt_<tenant>_analytics`. It has no access to `public`'s tables, to the tenant's operational schema or to other dbt layers.
- It is not a member of the tenant's role and does not own anything.
- Default privileges on the schema give it `SELECT` on new tables, because dbt replaces them every hour.
- Its transactions are read-only by default. It has at most 5 connections and 30 seconds per query, so a heavy chart cannot stop the application.
- It connects directly to PostgreSQL with TLS, not through PgBouncer.
- A command creates the role, changes its password and removes it. Analytics is off for a tenant until someone runs it.

Grants are the protection. The read-only and time settings only prevent accidents, because a session can change them.

There is no project that combines tenants. Totals across customers need their agreement and a new decision.

Backups leave out the `analytics` layer. dbt can rebuild it, and its permissions name roles that a new server does not have, which would stop the restore.

### No personal data in the `analytics` layer

| Left out | Used instead |
|---|---|
| Names, emails, person identifiers and keys of committee members | Counts per account |
| The employee who accepted, rejected or overrode | The response and its reason from the list |
| The name of the sender | Sender type: person, automation or agent |
| JSON columns such as `inputs`, `components` and `raw_firmographic` | The few fields that a metric needs, as named columns |

Company names and domains stay, because the account is the unit of analysis. Counts can still describe one person when a committee has a single member, so access stays internal.

### People

- Accounts are personal. Lightdash documents no switch that closes registration, so only the internal network or VPN can reach it, and a new user has no project until an administrator grants one.
- Most people get a role that can view and explore. Only the developer and admin roles can [write SQL](https://docs.lightdash.com/explore/sql-runner).
- Access to Lightdash is part of the access review every 90 days.
- Deployments use the personal token of an administrator, because service accounts need an enterprise licence. The token is a CI secret and is replaced when that person leaves.

### Tests

`pipelines/tests/test_analytics.py` builds two tenants and checks:

1. For every schema in the database, the role of tenant A can read only `dbt_<A>_analytics`. The test lists the schemas, so a new one is covered automatically.
2. The role cannot insert, update, delete or create.
3. After dbt rebuilds the tables, the role can still read them.
4. The columns of the `analytics` layer match an approved list. A new column fails the test until someone reviews it.
5. Known emails and names from the test data do not appear in any row.
6. Deleting an account removes it from every table after the next run.

## Consequences

- An error in a metric or a chart cannot show another tenant's rows. The database refuses.
- The role can still see the *names* of other schemas in PostgreSQL's catalogue, and so which tenants exist. This is acceptable for internal use, and one more reason not to open Lightdash to customers.
- Charts are deployed once per project. With many tenants this needs automation.
- Lightdash holds one password per tenant, encrypted with its own key. Whoever has both its database and its key can read the analytics of every connected tenant.
- Query results are copied to Lightdash's storage. A deleted account can remain there until the storage rule deletes the results, one day later.
- Questions about individual people cannot be answered in Lightdash. This is intended.
