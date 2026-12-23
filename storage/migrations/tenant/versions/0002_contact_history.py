"""Unique events, unified contact history, deals and import progress."""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_RAW_TABLES = (
    "raw_web_pageviews",
    "raw_email_engagements",
    "raw_crm_contact_activities",
    "raw_webinar_attendances",
)


def upgrade() -> None:
    """Add the tables and views that the consumer and the scoring jobs use."""
    bind = op.get_bind()
    for table in _RAW_TABLES:
        # Keep the first copy of an event that was stored more than once.
        bind.exec_driver_sql(
            f"""
            DELETE FROM {table} a USING {table} b
            WHERE a.event_id = b.event_id AND (a._loaded_at, a.id) > (b._loaded_at, b.id);
            CREATE UNIQUE INDEX uq_{table}_event ON {table} (event_id);
            """  # noqa: S608
        )
    bind.exec_driver_sql(
        """
        -- Two decimals are not enough for a probability
        DROP VIEW v_latest_account_scores;
        ALTER TABLE account_scores ALTER COLUMN score TYPE NUMERIC(8, 4);
        CREATE VIEW v_latest_account_scores AS
        SELECT DISTINCT ON (account_id, score_type)
            id, account_id, account_domain, score_type, score, confidence, risk_level,
            signal_breakdown, model_version, computed_at
        FROM account_scores
        ORDER BY account_id, score_type, computed_at DESC;
        -- A repeated run of the same period must not add a second score
        CREATE UNIQUE INDEX uq_account_scores_run
            ON account_scores (account_id, score_type, computed_at);
        CREATE UNIQUE INDEX uq_fatigue_scores_run
            ON account_fatigue_scores (account_id, computed_at);

        ALTER TABLE accounts ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE;
        CREATE UNIQUE INDEX uq_quarantine_event ON resolution_quarantine (source_topic, event_id);
        CREATE INDEX idx_raw_email_message
            ON raw_email_engagements (message_id) WHERE message_id IS NOT NULL;

        CREATE TABLE fct_outreach_touch (
            id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            event_id             VARCHAR(200) NOT NULL UNIQUE,
            account_id           UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            account_domain       VARCHAR(255) NOT NULL,
            member_id            UUID REFERENCES committee_members (id) ON DELETE SET NULL,
            channel              TEXT NOT NULL CHECK (channel IN
                ('EMAIL', 'PHONE', 'MEETING', 'WEBINAR', 'LINKEDIN', 'OTHER')),
            direction            TEXT NOT NULL CHECK (direction IN ('OUTBOUND', 'INBOUND')),
            touch_type           TEXT NOT NULL,
            purpose              TEXT NOT NULL DEFAULT 'COMMERCIAL',
            sender_type          TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK (sender_type IN
                ('HUMAN', 'AUTOMATION', 'AGENT', 'UNKNOWN')),
            sender_system        TEXT NOT NULL DEFAULT 'UNKNOWN',
            sender_ref           TEXT,
            message_id           VARCHAR(200),
            is_probable_machine  BOOLEAN NOT NULL DEFAULT FALSE,
            machine_reason       TEXT,
            occurred_at          TIMESTAMPTZ NOT NULL,
            ingested_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        COMMENT ON TABLE fct_outreach_touch IS
            'Every contact with an account and every response, on all channels';
        CREATE INDEX idx_touch_account_time ON fct_outreach_touch (account_id, occurred_at DESC);
        CREATE INDEX idx_touch_outbound
            ON fct_outreach_touch (account_id, occurred_at DESC) WHERE direction = 'OUTBOUND';
        -- The email tool and the CRM can both report one email. Count it once.
        CREATE UNIQUE INDEX uq_touch_sent_message
            ON fct_outreach_touch (account_id, member_id, message_id)
            WHERE touch_type = 'EMAIL_SENT' AND message_id IS NOT NULL AND member_id IS NOT NULL;

        CREATE TABLE deals (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            event_id        VARCHAR(200) NOT NULL UNIQUE,
            crm_source      VARCHAR(50) NOT NULL,
            external_id     VARCHAR(200) NOT NULL,
            account_id      UUID NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            account_domain  VARCHAR(255) NOT NULL,
            stage           TEXT,
            amount_usd      NUMERIC(16, 2),
            close_date      DATE,
            result          TEXT NOT NULL DEFAULT 'OPEN' CHECK (result IN ('OPEN', 'WON', 'LOST')),
            occurred_at     TIMESTAMPTZ NOT NULL,
            ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        COMMENT ON TABLE deals IS 'Append-only. One row per known state of a deal';
        CREATE INDEX idx_deals_external ON deals (crm_source, external_id, occurred_at DESC);
        CREATE INDEX idx_deals_account ON deals (account_id, occurred_at DESC);

        -- A CRM event can carry only the changed field, so take the last known value of each.
        CREATE VIEW v_current_deals AS
        SELECT DISTINCT ON (crm_source, external_id)
            crm_source, external_id, account_id, account_domain,
            stage, amount_usd, close_date, result, occurred_at
        FROM (
            SELECT crm_source, external_id, account_id, account_domain, result, occurred_at,
                   ingested_at,
                   (array_agg(stage) FILTER (WHERE stage IS NOT NULL) OVER w)[1] AS stage,
                   (array_agg(amount_usd) FILTER (WHERE amount_usd IS NOT NULL) OVER w)[1]
                       AS amount_usd,
                   (array_agg(close_date) FILTER (WHERE close_date IS NOT NULL) OVER w)[1]
                       AS close_date
            FROM deals
            WINDOW w AS (PARTITION BY crm_source, external_id
                         ORDER BY occurred_at DESC, ingested_at DESC
                         ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)
        ) d
        ORDER BY crm_source, external_id, occurred_at DESC, ingested_at DESC;

        CREATE VIEW v_account_signals AS
        SELECT event_id, account_domain, contact_email, 'WEB'::text AS source_system,
               signal_strength, occurred_at, ingested_at,
               COALESCE(page_category IN ('PRICING', 'DEMO'), FALSE) AS is_high_intent,
               FALSE AS is_negative
        FROM raw_web_pageviews
        UNION ALL
        SELECT e.event_id, e.account_domain, e.contact_email, 'EMAIL', e.signal_strength,
               e.occurred_at, e.ingested_at, e.engagement_type = 'REPLIED', e.is_negative
        FROM raw_email_engagements e
        LEFT JOIN fct_outreach_touch t ON t.event_id = e.event_id
        WHERE e.engagement_type NOT IN ('SENT', 'DELIVERED')
          AND NOT COALESCE(t.is_probable_machine, FALSE)
        UNION ALL
        SELECT event_id, account_domain, contact_email, 'CRM', signal_strength, occurred_at,
               ingested_at, activity_type IN ('MEETING_BOOKED', 'MEETING_COMPLETED'), FALSE
        FROM raw_crm_contact_activities
        WHERE activity_type IN ('MEETING_BOOKED', 'MEETING_COMPLETED', 'DEAL_CREATED',
                                'DEAL_STAGE_CHANGED', 'EMAIL_CLICKED', 'SOCIAL_MESSAGE_RECEIVED')
        UNION ALL
        SELECT event_id, account_domain, contact_email, 'WEBINAR', signal_strength, occurred_at,
               ingested_at, attendance_type = 'ATTENDED_LIVE', FALSE
        FROM raw_webinar_attendances
        WHERE attendance_type IN ('REGISTERED', 'ATTENDED_LIVE', 'WATCHED_RECORDING');

        CREATE TABLE import_progress (
            source        TEXT NOT NULL,
            object_type   TEXT NOT NULL,
            cursor        TEXT,
            records       INTEGER NOT NULL DEFAULT 0,
            window_start  TIMESTAMPTZ NOT NULL,
            window_end    TIMESTAMPTZ NOT NULL,
            status        TEXT NOT NULL DEFAULT 'RUNNING'
                              CHECK (status IN ('RUNNING', 'DONE', 'FAILED')),
            error         TEXT,
            started_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (source, object_type)
        );
        """
    )


def downgrade() -> None:
    """Remove the contact history, deals and import progress."""
    bind = op.get_bind()
    bind.exec_driver_sql(
        """
        DROP TABLE import_progress;
        DROP VIEW v_account_signals, v_current_deals;
        DROP TABLE deals, fct_outreach_touch;
        DROP INDEX idx_raw_email_message, uq_quarantine_event, uq_account_scores_run,
            uq_fatigue_scores_run;
        ALTER TABLE accounts DROP COLUMN is_active;
        """
    )
    for table in _RAW_TABLES:
        bind.exec_driver_sql(f"DROP INDEX uq_{table}_event")
