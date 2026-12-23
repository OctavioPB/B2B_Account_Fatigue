"""Records that an administrator checked who has access (SOC 2 CC6.2 and CC6.3)."""

from __future__ import annotations

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the table."""
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE access_reviews (
            id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id    UUID NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
            reviewed_by  UUID NOT NULL REFERENCES users (id),
            people       JSONB NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_access_reviews_tenant ON access_reviews (tenant_id, created_at DESC);
        COMMENT ON TABLE access_reviews IS 'Append-only. Who had access when it was confirmed';

        CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'access_reviews cannot be changed';
        END $$;
        CREATE TRIGGER access_reviews_append_only BEFORE UPDATE ON access_reviews
            FOR EACH ROW EXECUTE FUNCTION refuse_change();
        """
    )


def downgrade() -> None:
    """Remove the table. The evidence is lost."""
    op.get_bind().exec_driver_sql("DROP TABLE access_reviews; DROP FUNCTION refuse_change()")
