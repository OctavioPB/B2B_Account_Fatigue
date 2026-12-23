{% macro analytics_start() %}

    {#- The first moment, in UTC, that the analytics layer covers. -#}

    (date_trunc('month', now() at time zone 'utc')
        - interval '{{ var("analytics_months") | int }} months') at time zone 'utc'

{% endmacro %}
