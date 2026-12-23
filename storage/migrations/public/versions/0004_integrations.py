"""Slack workspaces and the agents that people allow to connect (ADR 0013)."""

from __future__ import annotations

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add Slack connections and OAuth records for the MCP server."""
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE slack_connections (
            tenant_id     UUID PRIMARY KEY REFERENCES tenants (id) ON DELETE CASCADE,
            team_id       TEXT NOT NULL,
            team_name     TEXT NOT NULL,
            bot_token     TEXT NOT NULL,
            status        TEXT NOT NULL DEFAULT 'ACTIVE'
                              CHECK (status IN ('ACTIVE', 'NEEDS_RECONNECT', 'DISCONNECTED')),
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        -- A button press names only the Slack workspace, so it must have one owner
        CREATE UNIQUE INDEX uq_slack_team ON slack_connections (team_id)
            WHERE status <> 'DISCONNECTED';
        COMMENT ON COLUMN slack_connections.bot_token IS 'Encrypted with ENCRYPTION_KEY';

        CREATE TABLE oauth_clients (
            client_id   TEXT PRIMARY KEY,
            metadata    TEXT NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        COMMENT ON COLUMN oauth_clients.metadata IS 'Encrypted, because it can contain a secret';

        -- One row per authorization: first the code, then the refresh token that replaces it
        CREATE TABLE oauth_grants (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            token_hash      TEXT NOT NULL UNIQUE,
            kind            TEXT NOT NULL CHECK (kind IN ('CODE', 'REFRESH')),
            client_id       TEXT NOT NULL REFERENCES oauth_clients (client_id) ON DELETE CASCADE,
            tenant_id       UUID NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            sender_id       UUID NOT NULL,
            sender_version  INTEGER NOT NULL,
            scopes          TEXT[] NOT NULL,
            resource        TEXT NOT NULL,
            code_challenge  TEXT,
            redirect_uri    TEXT,
            redirect_explicit BOOLEAN NOT NULL DEFAULT TRUE,
            expires_at      TIMESTAMPTZ NOT NULL,
            used_at         TIMESTAMPTZ,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        COMMENT ON COLUMN oauth_grants.token_hash IS 'SHA-256. The code or token is not stored';
        """
    )


def downgrade() -> None:
    """Remove the tables."""
    op.get_bind().exec_driver_sql("DROP TABLE oauth_grants, oauth_clients, slack_connections")
