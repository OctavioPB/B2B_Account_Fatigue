{{ config(meta={'source': 'fatigue_job'}) }}

-- The last score of each account on each day

select distinct on (account_id, (computed_at at time zone 'utc')::date)
    account_id || '/' || (computed_at at time zone 'utc')::date   as fatigue_day_id,
    account_id,
    (computed_at at time zone 'utc')::date  as score_date,
    score,
    severity::text                          as severity,
    severity in ('HIGH', 'CRITICAL')        as is_high,
    outreach_7d,
    outreach_30d
from {{ source('harmoni_operations', 'account_fatigue_scores') }}
where computed_at >= {{ analytics_start() }}
order by account_id, (computed_at at time zone 'utc')::date, computed_at desc
