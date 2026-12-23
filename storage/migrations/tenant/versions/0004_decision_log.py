"""Decisions, responses to them and what happened next (ADR 0012)."""

from __future__ import annotations

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the decision log."""
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE nba_decisions (
            action_id              UUID PRIMARY KEY
                                       REFERENCES next_best_actions (id) ON DELETE CASCADE,
            account_id             UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            account_domain         VARCHAR(255) NOT NULL,
            decided_at             TIMESTAMPTZ NOT NULL,
            policy                 TEXT NOT NULL DEFAULT 'rules',
            rule_id                TEXT NOT NULL,
            playbook_version       INTEGER NOT NULL,
            inputs                 JSONB NOT NULL,
            eligible_actions       TEXT[] NOT NULL,
            chosen_action          TEXT NOT NULL,
            selection_probability  NUMERIC(6, 5) NOT NULL
                                       CHECK (selection_probability > 0
                                              AND selection_probability <= 1),
            CHECK (chosen_action = ANY (eligible_actions))
        );
        COMMENT ON TABLE nba_decisions IS 'Append-only. Everything known when an action was chosen';
        CREATE INDEX idx_decisions_time ON nba_decisions (decided_at);
        CREATE INDEX idx_decisions_account ON nba_decisions (account_id, decided_at DESC);

        CREATE TABLE nba_events (
            id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            action_id   UUID NOT NULL REFERENCES next_best_actions (id) ON DELETE CASCADE,
            event_type  TEXT NOT NULL CHECK (event_type IN
                            ('SHOWN', 'ACCEPTED', 'CHANGED', 'REJECTED', 'EXECUTED', 'EXPIRED')),
            reason      TEXT,
            changed_to  TEXT,
            user_id     UUID,
            actor       TEXT NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CHECK ((event_type = 'REJECTED') = (reason IS NOT NULL)),
            CHECK ((event_type = 'CHANGED') = (changed_to IS NOT NULL))
        );
        COMMENT ON TABLE nba_events IS 'Append-only. The last response of a person counts';
        CREATE INDEX idx_nba_events_action ON nba_events (action_id, created_at DESC);
        CREATE UNIQUE INDEX uq_nba_events_once
            ON nba_events (action_id, event_type) WHERE event_type IN ('SHOWN', 'EXPIRED');

        CREATE TABLE account_outcomes (
            action_id      UUID NOT NULL REFERENCES next_best_actions (id) ON DELETE CASCADE,
            account_id     UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            horizon_days   SMALLINT NOT NULL CHECK (horizon_days IN (7, 30, 90)),
            replied        BOOLEAN NOT NULL,
            met            BOOLEAN NOT NULL,
            stage_changed  BOOLEAN NOT NULL,
            opted_out      BOOLEAN NOT NULL,
            won            BOOLEAN NOT NULL,
            lost           BOOLEAN NOT NULL,
            computed_at    TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (action_id, horizon_days)
        );
        COMMENT ON TABLE account_outcomes IS
            'Append-only. What happened in the days after a decision, not because of it';
        """
    )


def downgrade() -> None:
    """Remove the decision log."""
    op.get_bind().exec_driver_sql("DROP TABLE account_outcomes, nba_events, nba_decisions")
