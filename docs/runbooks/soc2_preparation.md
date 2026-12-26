# SOC 2 Preparation

What exists today for the Security criteria, where the evidence is and what is missing. **This is not a certification or an audit result.** An auditor chooses the final list of controls.

## Controls that the product has

| Criterion | Control | Evidence |
|---|---|---|
| CC6.1 Access to data | Own schema and database role per tenant ([ADR 0008](../adr/0008-tenant-isolation.md)) | `api/tests/test_isolation.py`, in each CI run |
| CC6.1 Sign-in | Passwords with scrypt, lock after 5 failed attempts, sessions that end with a role change | `storage/users.py` and its tests |
| CC6.1 Secrets | CRM tokens and webhook secrets are encrypted in the database | `storage/crypto.py` |
| CC6.2, CC6.3 Access reviews | An administrator confirms who has access every 90 days | Table `public.access_reviews`. Rows cannot be updated |
| CC7.2 Trail of changes | Each write request with person, time and result | Table `public.audit_log` |
| CC7.4 Incidents | [Incident runbook](incident_response.md) | Reports of real incidents and exercises |
| CC7.5 Recovery | [Backup and restore](backup_restore.md) | Records of restore exercises |
| CC8.1 Changes | Tests, types and image builds for each pull request | GitHub Actions history |

## Access review of a customer workspace

1. An administrator opens Settings, "People and roles". The page says when a review is due.
2. Remove people who should not have access. The page names those who never signed in or did not for 90 days.
3. Select "Confirm that this access is right". If someone changed access in the meantime, harmoni asks to check again.

To export the evidence for an auditor:

```sql
SELECT t.slug, r.created_at, u.name AS reviewed_by, r.people
FROM public.access_reviews r
JOIN public.tenants t ON t.id = r.tenant_id
JOIN public.users u ON u.id = r.reviewed_by
ORDER BY r.created_at;
```

The review covers people. Agents and tools have their own list under Rules, on the Governor page. Tokens from `scripts/issue_jwt.py` are not listed anywhere, so keep a record of each one.

## Missing

These need a person or a contract, not code:

| Gap | Next step |
|---|---|
| Access of the harmoni team to production, GitHub and the cloud | Review it every 90 days and keep the record |
| Two-factor sign-in, or sign-in through the customer's identity provider | Decide which one. Customers will ask for it |
| Mandatory review of pull requests | Turn on branch protection in GitHub |
| Risk assessment, security policies and training | Write and approve them |
| Vendor list: cloud, HubSpot, Slack, model providers | Collect their SOC 2 reports and data processing agreements |
| Penetration test | Order one before the audit |
| Audit | Choose an auditor and begin the observation period |
