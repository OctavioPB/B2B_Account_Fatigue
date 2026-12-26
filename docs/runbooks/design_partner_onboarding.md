# Design Partner Onboarding Runbook
**Audience**: Customer Success / Solutions Engineer  
**Version**: 1.1 — Sprint 14

---

## Overview

Onboarding begins with the Coordination Gap Report on the partner's own data. It needs only a read-only HubSpot connection. If the report shows no problem, stop there and say so.

This runbook covers the end-to-end steps to onboard a design-partner tenant onto harmoni, validate that their account scores are computing correctly, and connect their first data source.

**Time required**: ~90 minutes per partner (plus async data validation overnight)

---

## Prerequisites

Before starting, confirm with the partner:
- [ ] The CRM is HubSpot (Salesforce is not supported yet)
- [ ] At least 10 target accounts nominated with known domains
- [ ] Technical contact available for webhook integration step
- [ ] NDA signed; data processing agreement in place

Internal prerequisites:
- [ ] Production database is healthy (`kubectl get pods -n harmoni-prod`)
- [ ] `HARMONI_ADMIN_TOKEN` rotated and available in 1Password vault `prod/harmoni-admin-token`
- [ ] Slack channel `#dp-{partner-slug}` created and partner invited

---

## Step 1 — Create the tenant

```bash
python -m storage.migrate --create-tenant acme-corp --name "Acme Corporation"
```

This creates the tenant, its schema and its database role. `POST /v1/tenants` does the same and also sets the plan and rate limit.

---

## Step 2 — Give access

```bash
python scripts/create_user.py --tenant acme-corp --email ana@acme.com \
  --name "Ana Torres" --role admin --dashboard https://app.harmoni.io
```

Send the printed link to the person through a private channel. It works once, for 7 days. The administrator invites everyone else in **Settings → People and roles**.

Only if a system needs API access:

```bash
python scripts/issue_jwt.py --tenant acme-corp --role seller --days 30
```

---

From here, **Settings → Setup** shows the partner which steps are done and what needs attention. **Accounts → Portfolio** links to it until everything is done. The state comes from the data.

---

## Step 3 — Load target accounts (optional)

CSV columns: `domain` (required), `display_name`, `industry`, `arr_band`, `employee_count`.

```bash
python scripts/seed_accounts.py --tenant acme-corp --csv accounts.csv
```

`arr_band` is `STARTUP`, `SMB`, `MID_MARKET`, `ENTERPRISE` or `LARGE_ENTERPRISE`. The command reports every invalid line and stores nothing until all are correct.

---

## Step 4 — Connect HubSpot

An administrator opens **Settings → CRM connection → Connect HubSpot** and approves the access. harmoni reads contacts, deals and activity records. It does not read message content.

The first import covers 90 days, and its progress is on the same page. If it stops, it continues where it was.

---

## Step 5 — Coordination Gap Report

Wait until **Settings → HubSpot** shows that the import is complete. Then:

1. Print 20 random overlaps, and compare each with the CRM. Continue only if at least 19 are correct:

   ```bash
   python -m pipelines.reports.gap --tenant acme-corp --check 20
   ```

2. Open **Report**. If the sender is known for less than 80% of contacts, find out why first. Common causes are activities without an owner and a tool that is not connected.
3. Review the report with the partner. Ask: "Is this correct? Did you know? What would you do about it?" Write down the answers.
4. Say what the report cannot show. It finds associations, not causes.
5. If the partner wants to continue, agree on the pilot terms and record the current values as the starting point.

---

## Step 6 — Review the playbook

In **Settings → Playbook**, check the thresholds and pause lengths with the RevOps owner. **Preview change** shows how many accounts a change affects. Earlier versions can be loaded again.

---

## Step 7 — Register Partner Webhook for NBA Events

Partner registers their callback URL for real-time NBA notifications:

```bash
curl -s -X POST https://api.harmoni.io/v1/webhooks \
  -H "Authorization: Bearer ${PARTNER_JWT}" \
  -H "Content-Type: application/json" \
  -d '{
    "target_url": "https://hooks.partner.com/harmoni",
    "description": "Acme Corp NBA notifications",
    "event_types": ["nba.created", "fatigue.critical", "cooldown.set"]
  }'
```

Share the `signing_secret` from the response with the partner's technical contact.

---

## Step 8 — Validate First Account Scores

Wait for the next pipeline runs:
- Intent + Churn scores: next 4-hour boundary
- Fatigue scores: within 30 minutes

```bash
# Check score freshness for a known domain
curl -s https://api.harmoni.io/v1/accounts/acme.com \
  -H "Authorization: Bearer ${PARTNER_JWT}" | jq '{
    fatigue: .fatigue.score,
    severity: .fatigue.severity,
    intent: .intent.intent_score,
    churn: .churn.churn_probability,
    nba: .current_nba.action_type
  }'
```

**Acceptance criteria**:
- All three scores populated (non-null)
- At least one account has fatigue severity not LOW (confirms signal ingestion is working)
- NBA action type matches expectations given fatigue/intent state

---

## Step 9 — Send Welcome Package

- [ ] Share dashboard URL: `https://app.harmoni.io`. People sign in with their own account
- [ ] Send scoring methodology 1-pager (in `docs/partner_materials/`)
- [ ] Schedule weekly 30-min feedback call (recurring, in partner's calendar)
- [ ] Add partner to `#beta-partners` Slack channel
- [ ] Send NPS survey link (first survey at day 7)

---

## Escalation

| Issue | Owner | Contact |
|-------|-------|---------|
| Tenant provisioning failure | Platform team | `#platform-oncall` |
| Score not computing | Data team | `#data-oncall` |
| Webhook delivery failure | Platform team | PagerDuty alert auto-fires |
| Partner data question | CS | `#dp-{partner-slug}` |

---

## Rollback

Disconnect HubSpot in Settings first. Then deactivate the tenant, which ends all access within 30 seconds and keeps the data:

```sql
UPDATE public.tenants SET is_active = FALSE WHERE slug = 'acme-corp';
```

Deleting the data needs written approval, because it cannot be undone:

```sql
DROP SCHEMA tenant_acme_corp CASCADE;
DROP ROLE tenant_acme_corp;
```
