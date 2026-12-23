"""Alembic environment shared by the ``public`` and ``tenant`` histories.

``storage.migrate`` passes an open connection and the target schema. Each schema
records its own version.
"""

from __future__ import annotations

from alembic import context

connection = context.config.attributes["connection"]
schema = context.config.attributes["schema"]

context.configure(
    connection=connection,
    version_table="alembic_version",
    version_table_schema=schema,
    transactional_ddl=True,
)
with context.begin_transaction():
    context.run_migrations()
