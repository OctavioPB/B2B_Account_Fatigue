{% macro generate_schema_name(custom_schema_name, node) -%}

    {#-
        Every tenant has its own schemas (ADR 0008): dbt_<tenant>_<layer>, for
        example dbt_acme_snapshots. The tenant comes from the required variable
        tenant_schema, so a run without a tenant stops instead of mixing data.

        The dbt_ prefix keeps these names apart from the operational schemas,
        which all start with tenant_.
    -#}

    {%- set tenant = var('tenant_schema') -%}
    {%- if not modules.re.match('^tenant_[a-z0-9_]+$', tenant) -%}
        {{ exceptions.raise_compiler_error("Invalid tenant_schema: '" ~ tenant ~ "'") }}
    {%- endif -%}
    {%- set name = 'dbt_' ~ tenant[7:] ~ '_' ~ (custom_schema_name or 'default') | trim -%}
    {%- if name | length > 63 -%}
        {{ exceptions.raise_compiler_error("Schema name is too long for PostgreSQL: " ~ name) }}
    {%- endif -%}
    {{ name }}

{%- endmacro %}
