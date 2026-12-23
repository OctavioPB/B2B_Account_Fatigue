"""Creates tenants and upgrades every schema.

Usage:
    python -m storage.migrate                       # upgrade shared and tenant schemas
    python -m storage.migrate --create-tenant acme --name "Acme"
"""

from __future__ import annotations

import argparse
import logging
import uuid
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.pool import NullPool

from storage.config import get_storage_settings
from storage.tenancy import schema_for_slug, validate_schema_name

logger = logging.getLogger(__name__)

_MIGRATIONS = Path(__file__).parent / "migrations"
# History that no service may change
_APPEND_ONLY = (
    "tenant_playbooks",
    "nba_decisions",
    "nba_events",
    "account_outcomes",
    "governor_mode_changes",
    "governor_decisions",
    "experiment_assignments",
    "account_load_state",
    "model_registry",
    "model_activations",
    "policy_shadow",
    "action_effects",
)
_LOCK_ID = 7_215_001  # one migration at a time per database


def _engine(dsn: str) -> Engine:
    url = dsn.replace("postgres://", "postgresql://", 1)
    return create_engine(
        url.replace("postgresql://", "postgresql+psycopg2://", 1), poolclass=NullPool
    )


def _run(connection: Connection, history: str, schema: str, revision: str) -> None:
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS / history).replace("%", "%%"))
    config.attributes.update(connection=connection, schema=schema)
    connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
    if revision == "head":
        command.upgrade(config, "head")
    else:
        command.downgrade(config, revision)


def _grant(connection: Connection, schema: str) -> None:
    """Give the tenant's role access to its own schema and nothing else."""
    exists = connection.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": schema}
    ).scalar()
    if not exists:
        connection.execute(text(f'CREATE ROLE "{schema}" NOLOGIN'))
    connection.execute(
        text(
            f"""
            GRANT "{schema}" TO CURRENT_USER;
            GRANT USAGE ON SCHEMA "{schema}" TO "{schema}";
            GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO "{schema}";
            GRANT USAGE ON ALL SEQUENCES IN SCHEMA "{schema}" TO "{schema}";
            GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA "{schema}" TO "{schema}";
            REVOKE ALL ON "{schema}".alembic_version FROM "{schema}";
            """
        )
    )
    for table in _APPEND_ONLY:
        if connection.execute(
            text("SELECT to_regclass(:name)"), {"name": f"{schema}.{table}"}
        ).scalar():
            connection.execute(text(f'REVOKE UPDATE, DELETE ON "{schema}".{table} FROM "{schema}"'))


def migrate_public(dsn: str, revision: str = "head") -> None:
    """Upgrade the shared schema, or downgrade it to a revision."""
    with _engine(dsn).begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": _LOCK_ID})
        _run(connection, "public", "public", revision)
        connection.execute(text("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC"))


def migrate_tenant(dsn: str, schema: str, revision: str = "head") -> None:
    """Upgrade one tenant schema, or downgrade it to a revision."""
    validate_schema_name(schema)
    with _engine(dsn).begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": _LOCK_ID})
        connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
        _run(connection, "tenant", schema, revision)
        _grant(connection, schema)


def create_tenant(
    dsn: str,
    slug: str,
    display_name: str,
    plan: str = "starter",
    rate_limit_rpm: int = 60,
) -> dict[str, Any]:
    """Create a tenant and its schema. Returns the existing record if the slug is taken."""
    schema = schema_for_slug(slug)
    with _engine(dsn).begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO public.tenants
                    (id, slug, display_name, schema_name, plan, rate_limit_rpm)
                VALUES (:id, :slug, :name, :schema, :plan, :rpm)
                ON CONFLICT (slug) DO NOTHING
                """
            ),
            {
                "id": str(uuid.uuid4()),
                "slug": slug,
                "name": display_name,
                "schema": schema,
                "plan": plan,
                "rpm": rate_limit_rpm,
            },
        )
        row = (
            connection.execute(
                text("SELECT * FROM public.tenants WHERE slug = :slug"), {"slug": slug}
            )
            .mappings()
            .one()
        )
    migrate_tenant(dsn, schema)
    return dict(row)


def migrate_all(dsn: str) -> list[str]:
    """Upgrade the shared schema and every tenant. Returns the schemas that failed."""
    migrate_public(dsn)
    with _engine(dsn).connect() as connection:
        schemas = list(
            connection.execute(text("SELECT schema_name FROM public.tenants ORDER BY slug"))
            .scalars()
            .all()
        )
    failed = []
    for schema in schemas:
        try:
            migrate_tenant(dsn, schema)
        except Exception:
            # One tenant must not stop the others.
            logger.exception("Migration failed for schema %s", schema)
            failed.append(schema)
    return failed


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--create-tenant", metavar="SLUG")
    parser.add_argument("--name", help="Display name for --create-tenant")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)

    dsn = get_storage_settings().database_url
    failed = migrate_all(dsn)
    if args.create_tenant:
        tenant = create_tenant(dsn, args.create_tenant, args.name or args.create_tenant)
        logger.info("Tenant ready: id=%s schema=%s", tenant["id"], tenant["schema_name"])
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
