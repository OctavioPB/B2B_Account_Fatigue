{{ config(meta={'source': 'identity'}) }}

-- Not from dim_account: its snapshot keeps the accounts that were deleted

select
    account_id,
    domain,
    company_name,
    coalesce(industry, 'Unknown')           as industry,
    coalesce(arr_band, 'Unknown')           as arr_band,
    employee_count,
    created_at                              as added_at
from {{ ref('stg_accounts') }}
