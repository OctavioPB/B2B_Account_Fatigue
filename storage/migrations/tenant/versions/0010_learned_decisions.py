"""Settings and results of action tests, shadow policies and playbook proposals (ADR 0004)."""

from __future__ import annotations

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

_KINDS = "'CRM_TASK', 'COMMITTEE_UPDATE', 'MESSAGE_DRAFT', 'CONTENT_KIT', 'DATA_FIX'"


def upgrade() -> None:
    """Add the columns and the table."""
    op.get_bind().exec_driver_sql(
        f"""
        ALTER TABLE experiments ADD COLUMN settings JSONB, ADD COLUMN result JSONB,
            ADD CONSTRAINT action_test_has_settings
                CHECK (kind <> 'ACTION' OR settings IS NOT NULL);
        COMMENT ON COLUMN experiments.settings IS
            'Measure, smallest effect and number of accounts, fixed before the start';

        CREATE TABLE policy_shadow (
            action_id      UUID NOT NULL REFERENCES nba_decisions (action_id) ON DELETE CASCADE,
            policy         TEXT NOT NULL,
            probabilities  JSONB NOT NULL,
            learned_until  TIMESTAMPTZ NOT NULL,
            computed_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (action_id, policy)
        );
        COMMENT ON TABLE policy_shadow IS
            'Append-only. What a learned policy would have chosen. Nobody acts on it';

        CREATE TABLE action_effects (
            action        TEXT NOT NULL,
            reference     TEXT NOT NULL,
            outcome       TEXT NOT NULL,
            horizon_days  SMALLINT NOT NULL,
            computed_at   TIMESTAMPTZ NOT NULL,
            decisions     INTEGER NOT NULL,
            accounts      INTEGER NOT NULL,
            estimate      DOUBLE PRECISION,
            low           DOUBLE PRECISION,
            high          DOUBLE PRECISION,
            problem       TEXT,
            PRIMARY KEY (action, reference, outcome, horizon_days, computed_at),
            CHECK ((estimate IS NULL) = (problem IS NOT NULL))
        );
        COMMENT ON TABLE action_effects IS
            'Append-only. Difference between two actions, or why there is no estimate';

        ALTER TABLE agent_proposals DROP CONSTRAINT agent_proposals_kind_check,
            ADD CONSTRAINT agent_proposals_kind_check
                CHECK (kind IN ({_KINDS}, 'PLAYBOOK_CHANGE'));
        """  # noqa: S608
    )


def downgrade() -> None:
    """Remove them. Action tests and playbook proposals are lost."""
    op.get_bind().exec_driver_sql(
        f"""
        DELETE FROM agent_proposals WHERE kind = 'PLAYBOOK_CHANGE';
        ALTER TABLE agent_proposals DROP CONSTRAINT agent_proposals_kind_check,
            ADD CONSTRAINT agent_proposals_kind_check CHECK (kind IN ({_KINDS}));
        DROP TABLE policy_shadow, action_effects;
        DELETE FROM experiments WHERE kind = 'ACTION';
        ALTER TABLE experiments DROP CONSTRAINT action_test_has_settings,
            DROP COLUMN settings, DROP COLUMN result;
        """  # noqa: S608
    )
