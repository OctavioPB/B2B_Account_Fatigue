# Backup and restore

The `backup` service writes one backup per day to `/backups` and keeps the last 14. Each one is a `.dump` archive and a `.json` file with its checksum and row counts. In AWS, RDS also keeps 7 days of its own backups.

**Keep `ENCRYPTION_KEY` somewhere else.** It is not in the backup. Without it, customers must connect their CRM again and webhook secrets must be replaced.

## Back up now

```bash
docker compose exec backup python -m storage.backup create /backups
```

## Restore

Restore into a new, empty database. The command refuses to write over existing data.

```bash
docker compose exec postgres createdb -U harmoni harmoni_restored
docker compose exec backup python -m storage.backup restore \
  /backups/harmoni-<time>.dump \
  --into postgresql://harmoni:harmoni@postgres:5432/harmoni_restored
```

It checks the archive, restores it, compares the rows of every table, renews each tenant's permissions and applies newer migrations. Any difference is an error.

Then:

1. Stop `api`, `consumer`, `webhook-worker`, `crm-sync` and Airflow.
2. Point `DATABASE_URL` to the restored database and start them again.
3. The next jobs restore the pause locks in Redis from the database.
4. For each tenant that uses Lightdash, run `python -m storage.analytics create --tenant <slug>`. The analytics layer and its role are not in the backup, and the next dbt run rebuilds the tables.

HubSpot data that arrived after the backup is read again by the next sync.

## "out of shared memory"

A backup locks every table of every tenant at the same time. Increase `max_locks_per_transaction` and restart PostgreSQL. Compose and Terraform set it to 1024.

## Practice

`storage/tests/test_backup.py` runs a full restore in CI. Practice with a production backup every quarter and write down how long it took.
