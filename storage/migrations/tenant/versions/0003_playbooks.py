"""Playbook versions, and the version behind each score and action."""

from __future__ import annotations

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_TABLES = ("account_fatigue_scores", "account_scores", "next_best_actions")


def upgrade() -> None:
    """Add playbook versions."""
    bind = op.get_bind()
    bind.exec_driver_sql(
        """
        CREATE TABLE tenant_playbooks (
            version     INTEGER PRIMARY KEY CHECK (version > 0),
            settings    JSONB NOT NULL,
            note        TEXT,
            created_by  TEXT NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        COMMENT ON TABLE tenant_playbooks IS
            'Append-only. The highest version is current. Without rows, the built-in default is';
        """
    )
    for table in _TABLES:
        bind.exec_driver_sql(
            f"ALTER TABLE {table} ADD COLUMN playbook_version INTEGER NOT NULL DEFAULT 0"
        )


def downgrade() -> None:
    """Remove playbook versions."""
    bind = op.get_bind()
    for table in _TABLES:
        bind.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN playbook_version")
    bind.exec_driver_sql("DROP TABLE tenant_playbooks")
