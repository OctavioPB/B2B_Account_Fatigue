"""People who sign in, their roles, and who made each audited change."""

from __future__ import annotations

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add users."""
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE users (
            id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id          UUID NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            email              TEXT NOT NULL CHECK (email = lower(email)),
            name               TEXT NOT NULL,
            role               TEXT NOT NULL
                                   CHECK (role IN ('admin', 'revops', 'seller', 'viewer')),
            password_hash      TEXT,
            invite_hash        TEXT UNIQUE,
            invite_expires_at  TIMESTAMPTZ,
            -- Raised to end every session of the person
            session_version    INTEGER NOT NULL DEFAULT 1,
            failed_logins      INTEGER NOT NULL DEFAULT 0,
            locked_until       TIMESTAMPTZ,
            last_login_at      TIMESTAMPTZ,
            is_active          BOOLEAN NOT NULL DEFAULT TRUE,
            created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        -- One sign-in address belongs to one tenant
        CREATE UNIQUE INDEX uq_users_email ON users (email);
        CREATE INDEX idx_users_tenant ON users (tenant_id);
        COMMENT ON COLUMN users.invite_hash IS 'SHA-256 of a one-time token to set a password';

        ALTER TABLE audit_log ADD COLUMN user_id UUID;
        COMMENT ON COLUMN audit_log.user_id IS 'The person, if the request was not from a system';
        """
    )


def downgrade() -> None:
    """Remove users."""
    op.get_bind().exec_driver_sql(
        """
        ALTER TABLE audit_log DROP COLUMN user_id;
        DROP TABLE users;
        """
    )
