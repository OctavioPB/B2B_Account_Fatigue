# Lightdash

Internal analytics. Why it exists is in [ADR 0015](../adr/0015-lightdash-for-internal-analytics.md), what each metric means is in [0016](../adr/0016-metrics-in-dbt.md), and who can read what is in [0017](../adr/0017-analytics-access-and-personal-data.md).

Run the commands from the root of the repository, in Bash. They need Node.js 24, dbt 1.10 or later and the Python installation of the project.

## Start

1. Set `LIGHTDASH_SECRET` in `.env` with `openssl rand -hex 32`, and change the two passwords below it. Keep the secret with the other production secrets: without it, a backup of Lightdash cannot be used.
2. `docker compose --profile lightdash up -d lightdash`. The first download is about 3 GB.
3. Open <http://localhost:8085> and create the first account. It is the administrator.

Only this computer can reach the port, because anyone who opens the page can register.

## Give Lightdash access to a tenant

```bash
export DATABASE_URL=postgresql://harmoni:harmoni@localhost:5432/harmoni
export DBT_PROFILES_DIR=$(mktemp -d)
cp pipelines/dbt/profiles.yml.example "$DBT_PROFILES_DIR/profiles.yml"
python -m storage.analytics create --tenant demo   # prints the password once
python -m pipelines.jobs dbt --tenant demo         # builds the tables, as the hourly run does
```

`rotate` changes the password and `remove` deletes the role. A second `create` also changes the password. After a change, enter the new one in Lightdash (**Settings → Project settings → Connection settings**): a deployment does not update it, and the charts show "password authentication failed" until then. Run `create` with the same database user that runs dbt, because the permission for new tables belongs to that user.

## Deploy metrics and charts

Create a personal access token in Lightdash (**Settings → Personal access tokens**).

```bash
export LIGHTDASH_URL=http://localhost:8085 LIGHTDASH_API_KEY=<token>
export LIGHTDASH_PG_USER=bi_demo LIGHTDASH_PG_PASSWORD=<password> LIGHTDASH_PG_SCHEMA=dbt_demo_analytics
export LIGHTDASH_PG_SSLMODE=disable   # only on a development computer
export RUDDERSTACK_ANALYTICS_DISABLED=true

lightdash() { npx --yes @lightdash/cli@3.554.0 "$@"; }
PROJECT=(--project-dir pipelines/dbt --profiles-dir infra/lightdash --select tag:lightdash
         --skip-warehouse-catalog --vars '{"tenant_schema": "tenant_demo"}')

lightdash login "$LIGHTDASH_URL" --token "$LIGHTDASH_API_KEY"
lightdash deploy "${PROJECT[@]}" --create "harmoni demo"      # the first time, and confirm that it can store the login
lightdash deploy "${PROJECT[@]}"                              # after that
lightdash upload --force --path infra/lightdash/content
lightdash validate "${PROJECT[@]}"
```

The CLI and the image must have the same version. To change it, edit `docker-compose.yml` and this page.

## Change a metric or a chart

- **Metric or column**: edit `pipelines/dbt/models/analytics/analytics.yml`. A new column must also be in the approved list of `pipelines/tests/test_analytics.py`. Check first that it is not personal data.
- **Chart**: change it in the browser, then run `lightdash download --path infra/lightdash/content` and commit the files. Until then it is a draft.

Before opening a pull request:

```bash
lightdash lint --path infra/lightdash/content
pytest pipelines/tests/test_analytics.py
```

## Demonstration data

```bash
python scripts/seed_demo.py --tenant demo
```

It takes a few minutes, and creates a new tenant with 48 invented companies and 150 days of history. It refuses a tenant that already has accounts. The behaviour of people is an assumption in the script, so its charts show how harmoni works and not what it achieves.

This is what the dashboards show with it, on 23 December 2026:

![Contact pressure dashboard with synthetic data](../images/lightdash-contact-pressure.png)

![Recommendations dashboard with synthetic data](../images/lightdash-recommendations.png)

Use a database without customers. The script writes only to its own tenant, but its tenant also appears in the list of tenants and in the hourly jobs.

## Problems

| Symptom | Cause |
|---|---|
| Lightdash stops at the start | `LIGHTDASH_SECRET` is empty, or the storage is not ready. See `docker compose logs lightdash` |
| "permission denied for table" | dbt ran with a different database user than `storage.analytics create`. Run `create` again with that user |
| "canceling statement due to statement timeout" | A query took more than 30 seconds. Add a filter |
| "too many connections for role" | More than 5 queries at the same time. Wait, or reduce the tiles of the dashboard |
| A chart is empty after a restore | The analytics layer is not in the backup. Run `create` and the dbt job |
