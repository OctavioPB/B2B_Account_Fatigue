# Scoring Reference

> Generated from the code by `python -m scoring.reference`. Do not edit by hand.

## Fatigue score (0–100)

The score is the weighted sum of five components, each scored 0–100.

| Component | Default | ENTERPRISE | MID_MARKET | SMB | What it measures |
| --- | --- | --- | --- | --- | --- |
| outreach_frequency | 30% | 20% | 30% | 35% | Messages sent in the last 7 days, relative to the segment baseline |
| negative_signal | 30% | 35% | 30% | 28% | Unsubscribes, spam reports and bounces. They fade from day 7 to day 30 |
| engagement_decay | 25% | 30% | 25% | 22% | Falling engagement, or no response to sustained outreach |
| contact_concentration | 10% | 10% | 10% | 10% | Outreach focused on few members of the known committee |
| recency | 5% | 5% | 5% | 5% | How long outreach continued without a meaningful reply |

| Severity | Score | Outreach pause |
| --- | --- | --- |
| LOW | 0 to below 30 | None |
| MEDIUM | 30 to below 60 | None |
| HIGH | 60 to below 80 | 7 days |
| CRITICAL | 80 to 100 | 30 days |

A pause runs for its full duration, even if the score falls sooner.
A CRITICAL score replaces a HIGH pause.

## Churn risk

| Risk level | Probability |
| --- | --- |
| LOW | 0.00 to below 0.20 |
| MEDIUM | 0.20 to below 0.50 |
| HIGH | 0.50 to below 0.75 |
| CRITICAL | 0.75 to 1.00 |

## Role weights

| Seniority | Weight |
| --- | --- |
| C_SUITE | 1.00 |
| VP | 0.80 |
| DIRECTOR | 0.60 |
| MANAGER | 0.40 |
| IC | 0.20 |

## Model features

The intent and churn models use the same features:

- `total_signals_7d`
- `total_signals_14d`
- `total_signals_30d`
- `strong_signals_7d`
- `strong_signals_14d`
- `high_intent_signals_7d`
- `high_intent_signals_14d`
- `negative_signals_7d`
- `negative_signals_30d`
- `unique_members_7d`
- `unique_members_30d`
- `channel_count_7d`
- `role_weighted_score_7d`
- `c_suite_vp_signals_7d`
- `committee_coverage_pct_30d`
- `velocity_7d`
- `velocity_14d`
- `days_since_last_signal`
- `decayed_score_7d`
- `missing_role_groups`
- `single_active_contact`
- `inactive_sponsor`
