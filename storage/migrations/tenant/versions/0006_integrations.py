"""Messages to other systems, and the controlled comparison (ADR 0013)."""

from __future__ import annotations

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add integration settings, deliveries and experiments."""
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE integration_settings (
            only_row              BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (only_row),
            slack_channel         TEXT,
            slack_alerts_since    TIMESTAMPTZ,
            slack_summary         BOOLEAN NOT NULL DEFAULT FALSE,
            summary_user_ids      UUID[] NOT NULL DEFAULT '{}',
            hubspot_tasks_since   TIMESTAMPTZ,
            hubspot_state_since   TIMESTAMPTZ,
            updated_by            TEXT NOT NULL,
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        COMMENT ON TABLE integration_settings IS
            'NULL means off. A time means on, for what happens after it';

        CREATE TABLE action_deliveries (
            id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            destination      TEXT NOT NULL CHECK (destination IN
                                 ('HUBSPOT_TASK', 'SLACK_ALERT', 'SLACK_SUMMARY', 'EMAIL_SUMMARY')),
            key              TEXT NOT NULL,
            state            TEXT NOT NULL DEFAULT 'PENDING'
                                 CHECK (state IN ('PENDING', 'SENT', 'FAILED')),
            attempts         INTEGER NOT NULL DEFAULT 0,
            next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            external_id      TEXT,
            error            TEXT,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            sent_at          TIMESTAMPTZ,
            UNIQUE (destination, key)
        );
        CREATE INDEX idx_deliveries_due ON action_deliveries (next_attempt_at)
            WHERE state = 'PENDING';

        CREATE TABLE hubspot_company_state (
            account_id  UUID PRIMARY KEY REFERENCES accounts (id) ON DELETE CASCADE,
            properties  JSONB NOT NULL,
            companies   INTEGER NOT NULL,
            pushed_at   TIMESTAMPTZ NOT NULL
        );
        COMMENT ON TABLE hubspot_company_state IS
            'What HubSpot shows now, so only changes are sent';

        CREATE TABLE experiments (
            id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            name           TEXT NOT NULL,
            kind           TEXT NOT NULL,
            control_share  NUMERIC(3, 2) NOT NULL CHECK (control_share BETWEEN 0.1 AND 0.5),
            seed           TEXT NOT NULL,
            created_by     TEXT NOT NULL,
            started_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            ended_at       TIMESTAMPTZ
        );
        CREATE UNIQUE INDEX uq_experiment_running ON experiments (kind) WHERE ended_at IS NULL;

        CREATE TABLE experiment_assignments (
            experiment_id  UUID NOT NULL REFERENCES experiments (id) ON DELETE CASCADE,
            account_id     UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            arm            TEXT NOT NULL CHECK (arm IN ('TREATMENT', 'CONTROL')),
            stratum        TEXT NOT NULL,
            assigned_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (experiment_id, account_id)
        );
        COMMENT ON TABLE experiment_assignments IS
            'Append-only. An account never changes group, or the comparison would be biased';
        """
    )


def downgrade() -> None:
    """Remove the tables."""
    op.get_bind().exec_driver_sql(
        "DROP TABLE experiment_assignments, experiments, hubspot_company_state, "
        "action_deliveries, integration_settings"
    )
