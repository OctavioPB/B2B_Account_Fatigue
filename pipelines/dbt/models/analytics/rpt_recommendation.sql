{{ config(meta={'source': 'nba_job'}) }}

with decisions as (

    select * from {{ source('harmoni_operations', 'nba_decisions') }}
    where decided_at >= {{ analytics_start() }}

),

-- The last response of a person counts
responses as (

    select distinct on (action_id)
        action_id,
        event_type,
        reason,
        changed_to,
        created_at
    from {{ source('harmoni_operations', 'nba_events') }}
    where event_type in ('ACCEPTED', 'CHANGED', 'REJECTED')
    order by action_id, created_at desc

),

outcomes as (

    select * from {{ source('harmoni_operations', 'account_outcomes') }}
    where horizon_days = 30

)

select
    d.action_id                                     as recommendation_id,
    d.account_id,
    d.decided_at,
    d.chosen_action                                 as action_type,
    d.rule_id,
    d.policy,
    d.playbook_version,
    coalesce(r.event_type, 'NO_RESPONSE')           as response,
    r.created_at                                    as responded_at,
    r.reason                                        as rejection_reason,
    r.changed_to,
    o.action_id is not null                         as has_result_30d,
    o.replied                                       as replied_30d,
    o.met                                           as met_30d,
    o.opted_out                                     as opted_out_30d
from decisions d
left join responses r on r.action_id = d.action_id
left join outcomes o on o.action_id = d.action_id
