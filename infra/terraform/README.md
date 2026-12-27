# Terraform

AWS infrastructure for harmoni: network (`modules/vpc`), managed Kafka (`modules/kafka`) and PostgreSQL (`modules/postgres`). `environments/` holds the settings for staging and prod.

**Status:** the configuration validates. There is no record of a `plan` or an `apply` against a real AWS account, so do not describe it as deployed.

## Check a change

This needs Terraform 1.8 or later, and no AWS credentials:

```bash
cd infra/terraform/environments/staging
terraform init -backend=false
terraform validate
```

Repeat it in `environments/prod`. Both show a warning about the `backend "s3"` block of the root module, which Terraform ignores there. CI does not run these commands yet.
