"""Tenant tables: accounts, raw events, scores and actions."""

from __future__ import annotations

from alembic import op

from storage.sql import load_sql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

_FILES = (
    "identity/migrations/001_initial_accounts.sql",
    "identity/migrations/002_raw_event_tables.sql",
    "scoring/migrations/001_account_scores.sql",
    "scoring/migrations/002_account_fatigue_scores.sql",
    "orchestrator/migrations/001_nba_actions.sql",
)


def upgrade() -> None:
    """Create the tenant tables."""
    for path in _FILES:
        op.get_bind().exec_driver_sql(load_sql(path))


def downgrade() -> None:
    """Remove the tenant tables."""
    op.get_bind().exec_driver_sql(
        """
        DROP VIEW IF EXISTS v_active_nba, v_active_cooldowns, v_latest_account_fatigue,
            v_latest_account_scores;
        DROP TABLE IF EXISTS next_best_actions, account_cooldowns, account_fatigue_scores,
            account_scores, raw_webinar_attendances, raw_crm_contact_activities,
            raw_email_engagements, raw_web_pageviews, resolution_quarantine, crm_account_xref,
            committee_members, domain_aliases, accounts;
        DROP TYPE IF EXISTS nba_action_type, fatigue_severity, churn_risk_level, score_type,
            source_system, signal_strength, quarantine_status, resolution_confidence,
            alias_type, seniority_level;
        DROP FUNCTION IF EXISTS set_updated_at();
        """
    )
