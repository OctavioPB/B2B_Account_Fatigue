"""Webhook outbox and encrypted CRM connections."""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Make the delivery log usable as an outbox and add CRM connections."""
    op.get_bind().exec_driver_sql(
        """
        COMMENT ON COLUMN webhook_registrations.secret IS
            'HMAC signing secret, encrypted with ENCRYPTION_KEY';

        ALTER TABLE webhook_delivery_log
            ADD COLUMN event_id        TEXT,
            ADD COLUMN next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
        CREATE UNIQUE INDEX uq_delivery_log_event
            ON webhook_delivery_log (webhook_id, event_id);
        CREATE INDEX idx_delivery_log_due
            ON webhook_delivery_log (next_attempt_at)
            WHERE status IN ('pending', 'retrying');

        ALTER TABLE audit_log ALTER COLUMN tenant_id DROP NOT NULL;

        CREATE TABLE crm_connections (
            id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id         UUID NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            provider          TEXT NOT NULL CHECK (provider IN ('HUBSPOT')),
            external_id       TEXT NOT NULL,
            access_token      TEXT NOT NULL,
            refresh_token     TEXT NOT NULL,
            token_expires_at  TIMESTAMPTZ NOT NULL,
            scopes            TEXT[] NOT NULL DEFAULT '{}',
            status            TEXT NOT NULL DEFAULT 'ACTIVE'
                                  CHECK (status IN ('ACTIVE', 'NEEDS_RECONNECT', 'DISCONNECTED')),
            sync_due_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            sync_lease_until  TIMESTAMPTZ,
            last_synced_at    TIMESTAMPTZ,
            last_sync_error   TEXT,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (tenant_id, provider)
        );
        -- One CRM account belongs to one tenant, so its webhooks have one owner.
        CREATE UNIQUE INDEX uq_crm_connection_owner
            ON crm_connections (provider, external_id) WHERE status <> 'DISCONNECTED';
        COMMENT ON COLUMN crm_connections.access_token IS 'Encrypted with ENCRYPTION_KEY';
        COMMENT ON COLUMN crm_connections.refresh_token IS 'Encrypted with ENCRYPTION_KEY';
        """
    )


def downgrade() -> None:
    """Remove the outbox columns and CRM connections."""
    op.get_bind().exec_driver_sql(
        """
        DROP TABLE crm_connections;
        DELETE FROM audit_log WHERE tenant_id IS NULL;
        ALTER TABLE audit_log ALTER COLUMN tenant_id SET NOT NULL;
        DROP INDEX uq_delivery_log_event;
        DROP INDEX idx_delivery_log_due;
        ALTER TABLE webhook_delivery_log
            DROP COLUMN event_id, DROP COLUMN next_attempt_at;
        """
    )
