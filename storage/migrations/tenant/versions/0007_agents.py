"""Agent runs, their steps, settings and feedback (ADR 0010)."""

from __future__ import annotations

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the tables."""
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE agent_settings (
            only_row            BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (only_row),
            is_enabled          BOOLEAN NOT NULL,
            monthly_budget_usd  NUMERIC(10, 2) NOT NULL CHECK (monthly_budget_usd >= 0),
            updated_by          TEXT NOT NULL,
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE TABLE agent_runs (
            id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            workflow         TEXT NOT NULL,
            account_id       UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            version          TEXT NOT NULL,
            state            TEXT NOT NULL DEFAULT 'queued' CHECK (state IN
                                 ('queued', 'running', 'completed', 'waiting_approval',
                                  'approved', 'rejected', 'failed', 'expired')),
            requested_by     TEXT NOT NULL,
            output           JSONB,
            error_code       TEXT,
            error            TEXT,
            attempts         INTEGER NOT NULL DEFAULT 0,
            next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            locked_by        UUID,
            locked_until     TIMESTAMPTZ,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            expires_at       TIMESTAMPTZ NOT NULL,
            started_at       TIMESTAMPTZ,
            finished_at      TIMESTAMPTZ
        );
        CREATE UNIQUE INDEX uq_agent_run_open ON agent_runs (workflow, account_id)
            WHERE state IN ('queued', 'running');
        CREATE INDEX idx_agent_runs_account ON agent_runs (account_id, workflow, created_at DESC);

        CREATE TABLE agent_steps (
            id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id         UUID NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
            name           TEXT NOT NULL,
            state          TEXT NOT NULL CHECK (state IN ('started', 'done', 'failed')),
            output         JSONB,
            model          TEXT,
            input_tokens   INTEGER,
            output_tokens  INTEGER,
            cost_usd       NUMERIC(12, 6) NOT NULL DEFAULT 0,
            prompt         TEXT,
            answer         TEXT,
            error          TEXT,
            started_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            finished_at    TIMESTAMPTZ
        );
        COMMENT ON COLUMN agent_steps.cost_usd IS
            'The highest possible cost until the provider reports the real one';
        CREATE UNIQUE INDEX uq_agent_step_done ON agent_steps (run_id, name) WHERE state = 'done';
        CREATE INDEX idx_agent_steps_time ON agent_steps (started_at);

        CREATE TABLE agent_feedback (
            run_id      UUID NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
            user_id     UUID NOT NULL,
            actor       TEXT NOT NULL,
            is_useful   BOOLEAN NOT NULL,
            reason      TEXT CHECK (reason IN ('WRONG', 'NOTHING_NEW', 'MISSING', 'UNCLEAR')),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (run_id, user_id)
        );
        """
    )


def downgrade() -> None:
    """Remove the tables."""
    op.get_bind().exec_driver_sql(
        "DROP TABLE agent_feedback, agent_steps, agent_runs, agent_settings"
    )
