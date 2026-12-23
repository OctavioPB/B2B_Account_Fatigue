{{ config(meta={'source': 'governor'}) }}

-- Reservations and overrides. A check holds nothing, so it is not a request.
-- An account that was deleted takes its requests with it

select
    g.id                                            as request_id,
    g.account_id,
    g.created_at                                    as requested_at,
    g.operation,
    case
        when g.user_id is not null then 'HUMAN'
        else coalesce(s.kind, 'UNKNOWN')
    end                                             as sender_type,
    g.channel,
    g.purpose,
    g.rule_id,
    g.evaluated,
    g.decision,
    g.mode,
    g.override_reason,
    g.operation = 'RESERVE' and g.decision <> 'ALLOW'   as is_held_back,
    g.operation = 'RESERVE' and g.decision = 'ALLOW'
        and g.evaluated <> 'ALLOW'                  as is_over_limit_allowed
from {{ source('harmoni_operations', 'governor_decisions') }} g
left join {{ source('harmoni_operations', 'governor_senders') }} s on s.id = g.sender_id
where g.operation in ('RESERVE', 'OVERRIDE')
  and g.created_at >= {{ analytics_start() }}
