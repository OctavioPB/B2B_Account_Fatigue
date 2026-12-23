{{ config(meta={'source': 'fatigue_job'}) }}

-- The join removes the pauses of deleted accounts, which have no foreign key

select
    c.id                                            as pause_id,
    c.entity_id                                     as account_id,
    c.created_at                                    as started_at,
    c.severity::text                                as severity,
    c.trigger_score,
    least(c.expires_at, coalesce(c.cleared_at, c.expires_at))   as ended_at,
    round((extract(epoch from
        least(c.expires_at, coalesce(c.cleared_at, c.expires_at)) - c.created_at
    ) / 86400)::numeric, 1)                         as length_days
from {{ source('harmoni_operations', 'account_cooldowns') }} c
join {{ ref('stg_accounts') }} a on a.account_id = c.entity_id
where c.entity_type = 'account'
  and c.created_at >= {{ analytics_start() }}
