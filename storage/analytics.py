"""Gives Lightdash read access to one tenant's analytics layer (ADR 0017).

    python -m storage.analytics create --tenant acme   # prints the password once
    python -m storage.analytics rotate --tenant acme
    python -m storage.analytics remove --tenant acme

The role can read ``dbt_<tenant>_analytics`` and nothing else. It is not a member
of the tenant's role. Run ``create`` again after restoring a backup, because the
backup has neither the role nor the layer.
"""

from __future__ import annotations

import argparse
import logging
import secrets

import psycopg2.extensions
from sqlalchemy import Connection, text

from storage.config import get_storage_settings
from storage.migrate import _engine
from storage.tenancy import schema_for_slug, validate_schema_name

logger = logging.getLogger(__name__)

MAX_CONNECTIONS = 5
STATEMENT_TIMEOUT = "30s"


class AnalyticsError(RuntimeError):
    """The access could not be changed."""


def role_name(tenant_schema: str) -> str:
    """Return the login role that Lightdash uses for a tenant."""
    return "bi_" + validate_schema_name(tenant_schema).removeprefix("tenant_")


def layer_name(tenant_schema: str) -> str:
    """Return the schema that dbt builds the analytics layer in."""
    name = f"dbt_{validate_schema_name(tenant_schema).removeprefix('tenant_')}_analytics"
    if len(name) > 63:
        raise AnalyticsError(f"Schema name is too long for PostgreSQL: {name}")
    return name


def _exists(connection: Connection, role: str) -> bool:
    query = text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :role)")
    return bool(connection.execute(query, {"role": role}).scalar())


def _set_password(connection: Connection, role: str) -> str:
    password = secrets.token_urlsafe(32)
    raw = connection.connection.driver_connection
    # Hashed here, so the password never reaches the server's log
    hashed = psycopg2.extensions.encrypt_password(password, role, raw, "scram-sha-256")
    # The hash has only base64 characters and separators, so it needs no escaping
    connection.exec_driver_sql(f"ALTER ROLE \"{role}\" PASSWORD '{hashed}'")
    return password


def create_access(dsn: str, tenant_schema: str) -> str:
    """Create the role, or repair it if it exists. Returns its new password.

    Raises:
        AnalyticsError: If the tenant does not exist.
    """
    role, layer = role_name(tenant_schema), layer_name(tenant_schema)
    with _engine(dsn).begin() as connection:
        known = connection.execute(
            text("SELECT 1 FROM public.tenants WHERE schema_name = :schema"),
            {"schema": tenant_schema},
        ).scalar()
        if not known:
            raise AnalyticsError(f"Unknown tenant: {tenant_schema}")
        if not _exists(connection, role):
            connection.execute(text(f'CREATE ROLE "{role}"'))
        connection.execute(
            text(
                f"""
                ALTER ROLE "{role}" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS
                    CONNECTION LIMIT {MAX_CONNECTIONS};
                ALTER ROLE "{role}" SET default_transaction_read_only = on;
                ALTER ROLE "{role}" SET statement_timeout = '{STATEMENT_TIMEOUT}';
                ALTER ROLE "{role}" SET search_path = "{layer}";
                CREATE SCHEMA IF NOT EXISTS "{layer}";
                GRANT USAGE ON SCHEMA "{layer}" TO "{role}";
                GRANT SELECT ON ALL TABLES IN SCHEMA "{layer}" TO "{role}";
                -- dbt replaces the tables on each run, so new ones need the grant too.
                -- It applies to tables of the current user, who must also run dbt
                ALTER DEFAULT PRIVILEGES IN SCHEMA "{layer}" GRANT SELECT ON TABLES TO "{role}";
                """
            )
        )
        return _set_password(connection, role)


def rotate_password(dsn: str, tenant_schema: str) -> str:
    """Replace the password and return the new one.

    Raises:
        AnalyticsError: If the tenant has no access to rotate.
    """
    role = role_name(tenant_schema)
    with _engine(dsn).begin() as connection:
        if not _exists(connection, role):
            raise AnalyticsError(f"Analytics is off for {tenant_schema}")
        return _set_password(connection, role)


def remove_access(dsn: str, tenant_schema: str) -> bool:
    """Close the connections of the role and delete it. Returns False if there was none."""
    role = role_name(tenant_schema)
    with _engine(dsn).begin() as connection:
        if not _exists(connection, role):
            return False
        connection.execute(text(f'ALTER ROLE "{role}" NOLOGIN'))
    with _engine(dsn).begin() as connection:
        connection.execute(
            text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = :role"),
            {"role": role},
        )
        connection.execute(
            text(f'GRANT "{role}" TO CURRENT_USER; DROP OWNED BY "{role}"; DROP ROLE "{role}"')
        )
    return True


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["create", "rotate", "remove"])
    parser.add_argument("--tenant", required=True, help="Tenant slug")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)

    dsn, schema = get_storage_settings().database_url, schema_for_slug(args.tenant)
    try:
        if args.command == "remove":
            logger.info("Removed" if remove_access(dsn, schema) else "Analytics was already off")
            return 0
        change = create_access if args.command == "create" else rotate_password
        password = change(dsn, schema)
    except AnalyticsError as exc:
        logger.error("%s", exc)
        return 1
    print(f"user:     {role_name(schema)}\npassword: {password}\nschema:   {layer_name(schema)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
