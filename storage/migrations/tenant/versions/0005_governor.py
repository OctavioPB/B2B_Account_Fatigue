"""Outreach Governor: senders, decisions and reservations (ADR 0009)."""

from __future__ import annotations

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the Governor."""
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE governor_mode_changes (
            id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            mode        TEXT NOT NULL CHECK (mode IN ('observe', 'warn', 'enforce')),
            changed_by  TEXT NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        );
        COMMENT ON TABLE governor_mode_changes IS 'Append-only. The last row is the current mode';

        CREATE TABLE governor_senders (
            id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            name                TEXT NOT NULL UNIQUE,
            kind                TEXT NOT NULL CHECK (kind IN ('AUTOMATION', 'AGENT', 'HUMAN_TOOL')),
            channels            TEXT[] NOT NULL,
            purposes            TEXT[] NOT NULL,
            daily_limit         INTEGER CHECK (daily_limit > 0),
            rate_limit_rpm      INTEGER NOT NULL DEFAULT 600 CHECK (rate_limit_rpm > 0),
            credential_version  INTEGER NOT NULL DEFAULT 1,
            is_active           BOOLEAN NOT NULL DEFAULT TRUE,
            created_by          TEXT NOT NULL,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        COMMENT ON TABLE governor_senders IS 'Agents and tools that may ask to contact accounts';

        CREATE TABLE governor_decisions (
            id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            operation         TEXT NOT NULL CHECK (operation IN ('CHECK', 'RESERVE', 'OVERRIDE')),
            sender_id         UUID REFERENCES governor_senders (id),
            user_id           UUID,
            actor             TEXT NOT NULL,
            account_id        UUID REFERENCES accounts (id) ON DELETE CASCADE,
            account_domain    VARCHAR(255) NOT NULL,
            person_key        TEXT,
            channel           TEXT NOT NULL,
            purpose           TEXT NOT NULL,
            units             NUMERIC(5, 2) NOT NULL,
            rule_id           TEXT NOT NULL,
            evaluated         TEXT NOT NULL CHECK (evaluated IN ('ALLOW', 'DELAY', 'DENY')),
            decision          TEXT NOT NULL CHECK (decision IN ('ALLOW', 'DELAY', 'DENY')),
            reason            TEXT NOT NULL,
            retry_at          TIMESTAMPTZ,
            mode              TEXT NOT NULL,
            playbook_version  INTEGER NOT NULL,
            usage             JSONB NOT NULL,
            override_reason   TEXT,
            idempotency_key   TEXT,
            created_at        TIMESTAMPTZ NOT NULL,
            CHECK ((operation = 'OVERRIDE') = (override_reason IS NOT NULL))
        );
        COMMENT ON TABLE governor_decisions IS 'Append-only. Every answer that the Governor gave';
        CREATE INDEX idx_governor_decisions_time ON governor_decisions (created_at DESC);
        CREATE INDEX idx_governor_decisions_sender ON governor_decisions (sender_id, created_at);
        CREATE UNIQUE INDEX uq_governor_idempotency
            ON governor_decisions (COALESCE(sender_id, user_id), idempotency_key)
            WHERE idempotency_key IS NOT NULL;

        CREATE TABLE governor_reservations (
            id           UUID PRIMARY KEY REFERENCES governor_decisions (id) ON DELETE CASCADE,
            account_id   UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            member_id    UUID REFERENCES committee_members (id) ON DELETE SET NULL,
            person_key   TEXT,
            channel      TEXT NOT NULL,
            units        NUMERIC(5, 2) NOT NULL,
            state        TEXT NOT NULL CHECK (state IN ('RESERVED', 'CONFIRMED', 'RELEASED')),
            created_at   TIMESTAMPTZ NOT NULL,
            expires_at   TIMESTAMPTZ NOT NULL,
            contact_at   TIMESTAMPTZ,
            event_id     VARCHAR(200) UNIQUE,
            CHECK ((state = 'CONFIRMED') = (contact_at IS NOT NULL))
        );
        COMMENT ON COLUMN governor_reservations.event_id IS
            'The contact in the CRM that this reservation was for';
        CREATE INDEX idx_governor_reservations_account
            ON governor_reservations (account_id, created_at DESC);
        """
    )


def downgrade() -> None:
    """Remove the Governor."""
    op.get_bind().exec_driver_sql(
        "DROP TABLE governor_reservations, governor_decisions, governor_senders, "
        "governor_mode_changes"
    )
