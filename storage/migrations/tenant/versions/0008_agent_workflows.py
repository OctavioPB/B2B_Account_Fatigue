"""Proposals, approvals, autonomy levels, approved content and review conclusions (ADR 0014)."""

from __future__ import annotations

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_DESTINATIONS = "'HUBSPOT_TASK', 'SLACK_ALERT', 'SLACK_SUMMARY', 'EMAIL_SUMMARY'"


def upgrade() -> None:
    """Add the tables."""
    op.get_bind().exec_driver_sql(
        f"""
        ALTER TABLE agent_settings
            ADD COLUMN auto_deal_review BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN levels JSONB NOT NULL DEFAULT '{{}}';
        COMMENT ON COLUMN agent_settings.levels IS
            'Autonomy per kind of proposal: 0 observe, 1 propose, 2 act on internal tasks';

        ALTER TABLE agent_runs
            ALTER COLUMN account_id DROP NOT NULL,
            ADD COLUMN action_id UUID REFERENCES next_best_actions (id) ON DELETE SET NULL,
            ADD COLUMN input JSONB NOT NULL DEFAULT '{{}}',
            DROP CONSTRAINT agent_runs_state_check,
            -- Approval belongs to a proposal, because one run can have several
            ADD CONSTRAINT agent_runs_state_check
                CHECK (state IN ('queued', 'running', 'completed', 'failed', 'expired'));
        COMMENT ON COLUMN agent_runs.account_id IS 'NULL for runs about the whole tenant';
        DROP INDEX uq_agent_run_open;
        CREATE UNIQUE INDEX uq_agent_run_open ON agent_runs
            (workflow, COALESCE(account_id, '00000000-0000-0000-0000-000000000000'::uuid))
            WHERE state IN ('queued', 'running');
        CREATE INDEX idx_agent_runs_action ON agent_runs (action_id) WHERE action_id IS NOT NULL;

        CREATE TABLE agent_proposals (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            run_id        UUID NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
            account_id    UUID REFERENCES accounts (id) ON DELETE CASCADE,
            kind          TEXT NOT NULL CHECK (kind IN ('CRM_TASK', 'COMMITTEE_UPDATE',
                              'MESSAGE_DRAFT', 'CONTENT_KIT', 'DATA_FIX')),
            content       JSONB NOT NULL,
            version       INTEGER NOT NULL DEFAULT 1,
            content_hash  TEXT NOT NULL,
            state         TEXT NOT NULL DEFAULT 'waiting_approval' CHECK (state IN
                              ('waiting_approval', 'approved', 'done', 'rejected', 'expired',
                               'failed')),
            edited_by     TEXT,
            result        JSONB NOT NULL DEFAULT '{{}}',
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            expires_at    TIMESTAMPTZ NOT NULL
        );
        CREATE INDEX idx_agent_proposals_state ON agent_proposals (state, created_at DESC);
        CREATE INDEX idx_agent_proposals_run ON agent_proposals (run_id);

        CREATE TABLE agent_approvals (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            proposal_id   UUID NOT NULL REFERENCES agent_proposals (id) ON DELETE CASCADE,
            version       INTEGER NOT NULL,
            content_hash  TEXT NOT NULL,
            content       JSONB NOT NULL,
            decision      TEXT NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED', 'WITHDRAWN')),
            reason        TEXT,
            user_id       UUID,
            actor         TEXT NOT NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CHECK ((decision = 'REJECTED') = (reason IS NOT NULL))
        );
        COMMENT ON TABLE agent_approvals IS
            'Append-only. Exactly which content was approved, and by whom. '
            'user_id is NULL only when autonomy level 2 approved an internal task';
        CREATE INDEX idx_agent_approvals ON agent_approvals (proposal_id, created_at DESC);

        CREATE TABLE deal_review_conclusions (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            run_id       UUID NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
            decision     TEXT NOT NULL CHECK (decision IN
                             ('CONTINUE', 'CHANGE_APPROACH', 'PAUSE', 'CLOSE_LOST')),
            cause        TEXT NOT NULL,
            loss_reason  TEXT,
            user_id      UUID NOT NULL,
            actor        TEXT NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CHECK ((decision = 'CLOSE_LOST') = (loss_reason IS NOT NULL))
        );
        COMMENT ON TABLE deal_review_conclusions IS 'Append-only. The last one of a review counts';
        CREATE INDEX idx_conclusions_run ON deal_review_conclusions (run_id, created_at DESC);

        CREATE TABLE approved_content (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            title        TEXT NOT NULL,
            body         TEXT NOT NULL,
            departments  TEXT[] NOT NULL DEFAULT '{{}}',
            is_active    BOOLEAN NOT NULL DEFAULT TRUE,
            created_by   TEXT NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        COMMENT ON TABLE approved_content IS
            'Text that the company approved for customers. A change is a new row';

        ALTER TABLE action_deliveries DROP CONSTRAINT action_deliveries_destination_check,
            ADD CONSTRAINT action_deliveries_destination_check
                CHECK (destination IN ({_DESTINATIONS}, 'HUBSPOT_AGENT_TASK'));
        """  # noqa: S608
    )


def downgrade() -> None:
    """Remove the tables. Runs about the whole tenant cannot exist without them."""
    op.get_bind().exec_driver_sql(
        f"""
        DELETE FROM action_deliveries WHERE destination = 'HUBSPOT_AGENT_TASK';
        ALTER TABLE action_deliveries DROP CONSTRAINT action_deliveries_destination_check,
            ADD CONSTRAINT action_deliveries_destination_check
                CHECK (destination IN ({_DESTINATIONS}));
        DROP TABLE approved_content, deal_review_conclusions, agent_approvals, agent_proposals;
        DELETE FROM agent_runs WHERE account_id IS NULL;
        DROP INDEX uq_agent_run_open;
        ALTER TABLE agent_runs
            DROP CONSTRAINT agent_runs_state_check,
            ADD CONSTRAINT agent_runs_state_check CHECK (state IN
                ('queued', 'running', 'completed', 'waiting_approval', 'approved', 'rejected',
                 'failed', 'expired')),
            DROP COLUMN input, DROP COLUMN action_id,
            ALTER COLUMN account_id SET NOT NULL;
        CREATE UNIQUE INDEX uq_agent_run_open ON agent_runs (workflow, account_id)
            WHERE state IN ('queued', 'running');
        ALTER TABLE agent_settings DROP COLUMN levels, DROP COLUMN auto_deal_review;
        """  # noqa: S608
    )
