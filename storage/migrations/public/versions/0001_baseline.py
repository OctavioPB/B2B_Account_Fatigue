"""Shared tables: tenants, webhooks and audit log."""

from __future__ import annotations

from alembic import op

from storage.sql import load_sql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the shared tables."""
    bind = op.get_bind()
    bind.exec_driver_sql(load_sql("api/migrations/001_tenants_webhooks.sql"))
    bind.exec_driver_sql(load_sql("api/migrations/003_audit_log.sql"))
    bind.exec_driver_sql(
        """
        CREATE INDEX IF NOT EXISTS idx_delivery_log_status_created
            ON webhook_delivery_log (status, created_at)
            WHERE status IN ('pending', 'retrying');
        CREATE INDEX IF NOT EXISTS idx_audit_log_tenant_occurred
            ON audit_log (tenant_id, occurred_at DESC);
        CREATE INDEX IF NOT EXISTS idx_audit_log_resource_type
            ON audit_log (resource_type, occurred_at DESC);
        """
    )


def downgrade() -> None:
    """Remove the shared tables."""
    op.get_bind().exec_driver_sql(
        """
        DROP VIEW IF EXISTS v_audit_log_recent, v_active_webhooks;
        DROP TABLE IF EXISTS audit_log, rate_limit_violations, webhook_delivery_log,
            webhook_registrations, tenants;
        DROP TYPE IF EXISTS http_method, webhook_delivery_status, webhook_event_type;
        DROP FUNCTION IF EXISTS set_updated_at();
        """
    )
