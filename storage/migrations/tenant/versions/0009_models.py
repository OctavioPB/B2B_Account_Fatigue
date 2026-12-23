"""Contact load per run, versions of learned models and their drift (ADR 0011)."""

from __future__ import annotations

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_MODELS = "'RECOVERY', 'CHURN', 'INTENT', 'TIME_TO_LOSS'"


def upgrade() -> None:
    """Add the tables."""
    op.get_bind().exec_driver_sql(
        f"""
        CREATE TABLE account_load_state (
            account_id     UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            computed_at    TIMESTAMPTZ NOT NULL,
            level          NUMERIC(5, 2) NOT NULL CHECK (level BETWEEN 0 AND 100),
            level_low      NUMERIC(5, 2) NOT NULL,
            level_high     NUMERIC(5, 2) NOT NULL,
            half_life_days NUMERIC(6, 2) NOT NULL,
            ready_at       TIMESTAMPTZ NOT NULL,
            ready_low      TIMESTAMPTZ NOT NULL,
            ready_high     TIMESTAMPTZ NOT NULL,
            model_version  TEXT NOT NULL,
            PRIMARY KEY (account_id, computed_at)
        );
        COMMENT ON TABLE account_load_state IS
            'Append-only. Contact load of each account, and when it can be contacted again';

        CREATE TABLE model_registry (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            model         TEXT NOT NULL CHECK (model IN ({_MODELS})),
            version       INTEGER NOT NULL CHECK (version > 0),
            data_source   TEXT NOT NULL CHECK (data_source IN ('SYNTHETIC', 'TENANT')),
            parameters    JSONB NOT NULL,
            metrics       JSONB NOT NULL,
            is_accepted   BOOLEAN NOT NULL,
            trained_until TIMESTAMPTZ NOT NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (model, version)
        );
        COMMENT ON TABLE model_registry IS 'Append-only. Models learned from this tenant';

        CREATE TABLE model_activations (
            id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            model      TEXT NOT NULL CHECK (model IN ({_MODELS})),
            version    INTEGER NOT NULL CHECK (version >= 0),
            actor      TEXT NOT NULL,
            note       TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        COMMENT ON TABLE model_activations IS
            'Append-only. The last row of a model counts. Version 0 is the built-in model';

        CREATE TABLE model_drift (
            model       TEXT NOT NULL CHECK (model IN ({_MODELS})),
            version     INTEGER NOT NULL,
            computed_at TIMESTAMPTZ NOT NULL,
            features    JSONB NOT NULL,
            highest     NUMERIC(8, 4) NOT NULL,
            PRIMARY KEY (model, computed_at)
        );
        """
    )


def downgrade() -> None:
    """Remove the tables. Learned models are lost."""
    op.get_bind().exec_driver_sql(
        "DROP TABLE model_drift, model_activations, model_registry, account_load_state"
    )
