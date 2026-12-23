{{ config(meta={'source': 'ingestion'}) }}

select
    concat_ws('/', account_id, (occurred_at at time zone 'utc')::date,
              channel, direction, sender_type)      as contact_day_id,
    account_id,
    (occurred_at at time zone 'utc')::date          as contact_date,
    channel,
    direction,
    sender_type,
    count(*)                                        as contacts,
    count(*) filter (where touch_type in ('EMAIL_REPLIED', 'SOCIAL_REPLIED', 'CALL_RECEIVED'))
                                                    as replies,
    count(*) filter (where touch_type in ('UNSUBSCRIBED', 'SPAM_REPORTED'))
                                                    as opt_outs
from {{ source('harmoni_operations', 'fct_outreach_touch') }}
where occurred_at >= {{ analytics_start() }}
group by account_id, (occurred_at at time zone 'utc')::date, channel, direction, sender_type
