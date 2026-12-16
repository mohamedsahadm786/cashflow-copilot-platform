# ------------------------------------------------------------------ S3 (BLUEPRINT 16)
# documents: tenants/{t}/... (bank files, raw e-mail, contracts, audit archive)
# backups:   backups/pg/{yyyy}/{mm}/{dd}/{hh}.dump (6.8's pg_dump CronJob), separate bucket
# Both: SSE-KMS with the data key + bucket key, versioned, public access blocked, TLS only,
# owner-enforced (no ACLs), lifecycle for old versions and failed uploads.
locals {
  buckets = {
    documents = {
      name                 = "${local.name}-documents-${local.account_id}"
      current_days         = null
      noncurrent_days      = 30
      noncurrent_to_retain = 3
    }
    backups = {
      name                 = "${local.name}-backups-${local.account_id}"
      current_days         = var.backup_retention_days
      noncurrent_days      = 7
      noncurrent_to_retain = 1
    }
  }
}

resource "aws_s3_bucket" "this" {
  for_each = local.buckets

  bucket        = each.value.name
  force_destroy = var.danger_force_destroy_buckets
}

resource "aws_s3_bucket_ownership_controls" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each                = aws_s3_bucket.this
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = local.data_key_arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id

  rule {
    id     = "versions-and-uploads"
    status = "Enabled"
    filter {}

    dynamic "expiration" {
      for_each = local.buckets[each.key].current_days == null ? [] : [local.buckets[each.key].current_days]
      content {
        days = expiration.value
      }
    }
    noncurrent_version_expiration {
      noncurrent_days           = local.buckets[each.key].noncurrent_days
      newer_noncurrent_versions = local.buckets[each.key].noncurrent_to_retain
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  depends_on = [aws_s3_bucket_versioning.this]
}

data "aws_iam_policy_document" "bucket" {
  for_each = aws_s3_bucket.this

  statement {
    sid       = "TlsOnly"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [each.value.arn, "${each.value.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  # An upload that names an encryption other than our KMS key is refused; an upload that
  # names none gets the bucket default (SSE-KMS, the data key).
  statement {
    sid       = "NoOtherEncryption"
    effect    = "Deny"
    actions   = ["s3:PutObject"]
    resources = ["${each.value.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Null"
      variable = "s3:x-amz-server-side-encryption"
      values   = ["false"]
    }
    condition {
      test     = "StringNotEquals"
      variable = "s3:x-amz-server-side-encryption"
      values   = ["aws:kms"]
    }
  }
}

resource "aws_s3_bucket_policy" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  policy   = data.aws_iam_policy_document.bucket[each.key].json

  depends_on = [aws_s3_bucket_public_access_block.this]
}

# ------------------------------------------------------------------ Secrets Manager
# Containers for the app's configuration, read by External Secrets (6.6) into the same
# Kubernetes Secrets the chart already references (ADR-037's seam). Values:
#   - generated here as EPHEMERAL values through write-only arguments (never in the plan
#     or the state): the database roles' passwords (6.6's role bootstrap creates the roles
#     from them) and the cache AUTH token (data_services.tf);
#   - put by the aws-apply workflow (6.6: `scripts/aws_infra.py app-secrets`, with
#     `aws secretsmanager put-secret-value` from a 0600 temp file): app-env (LLM keys, SSO),
#     jwt (the token signing key pair) and demo (the seed's password). Terraform never sees
#     those values.
# The RDS master password is RDS's own managed secret (data_services.tf).
locals {
  db_roles = {
    app      = "cashflow_app"      # the API / workers (NOBYPASSRLS)
    migrator = "cashflow_migrator" # Alembic
    temporal = "temporal"          # Temporal's two databases
    debezium = "cashflow_debezium" # CDC (6.2b), LOGIN REPLICATION only
    odoo     = "odoo"              # 6.6: the in-cluster Odoo 19 (database rimalcrest, its owner)
  }
  # Filled by the aws-apply workflow (`secrets` action, and `up`), never by Terraform
  # (scripts/aws_infra.py app-secrets): values never in the plan, the state or a log.
  operator_secrets = {
    app-env = "Application settings that are secrets (OPENROUTER_API_KEY, SSO_FLOW_KEY, ...): put by the aws-apply workflow, never by Terraform"
    jwt     = "JWT signing key pair (PEM, ES256): generated by the aws-apply workflow, never by Terraform"
    demo    = "The demo users' password (DEMO_PASSWORD, the seed Job): generated by the aws-apply workflow, never by Terraform"
    # 6.6, real systems on EKS: copied by the workflow from the GitHub environment `aws-apply`.
    salesforce = "Salesforce DE org login for crm-connect (SF_CLIENT_ID, SF_CLIENT_SECRET, SF_DOMAIN): put by the aws-apply workflow"
    gmail      = "Google OAuth web client + Pub/Sub push service account (GMAIL_*): put by the aws-apply workflow"
  }
}

ephemeral "aws_secretsmanager_random_password" "db" {
  for_each = local.db_roles

  password_length     = 40
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "db" {
  for_each = local.db_roles

  name                    = "${var.project}/${var.env}/db-${each.key}"
  description             = "PostgreSQL role ${each.value} (username + password), generated by Terraform write-only"
  kms_key_id              = local.data_key_arn
  recovery_window_in_days = var.secrets_recovery_window_days
}

resource "aws_secretsmanager_secret_version" "db" {
  for_each = local.db_roles

  secret_id = aws_secretsmanager_secret.db[each.key].id
  secret_string_wo = jsonencode({
    username = each.value
    password = ephemeral.aws_secretsmanager_random_password.db[each.key].random_password
  })
  secret_string_wo_version = 1
}

resource "aws_secretsmanager_secret" "operator" {
  for_each = local.operator_secrets

  name                    = "${var.project}/${var.env}/${each.key}"
  description             = each.value
  kms_key_id              = local.data_key_arn
  recovery_window_in_days = var.secrets_recovery_window_days
}

# ------------------------------------------------------------------ Odoo 19 in the cluster (6.6)
# The demo ERP's own logins, generated here as EPHEMERAL values (never in plan or state) and
# read by External Secrets (eks-platform): the admin's password (the person signs in to Odoo
# with it: Secrets Manager console, runbook section 11), Odoo's master password (database
# manager; the manager is off, list_db = False, but the password still guards its RPC), and
# the two API keys Odoo will hold: `connector_key` (the integration user, Invoicing rights
# only: the app's ERP connection, sealed with KMS by the seed Job) and `seed_key` (the admin:
# loading the demo customers and invoices). Odoo makes a key from 20 random bytes as 40 hex
# characters; these are made the same shape (0-9a-f only) and installed into Odoo by its init
# container (deploy/helm/odoo files/keys.py), so no key has to travel between namespaces.
locals {
  odoo_hex = "ghijklmnopqrstuvwxyz" # with uppercase and punctuation excluded: 0-9 a-f remain
}

ephemeral "aws_secretsmanager_random_password" "odoo_admin" {
  password_length     = 32
  exclude_punctuation = true
}

ephemeral "aws_secretsmanager_random_password" "odoo_master" {
  password_length     = 40
  exclude_punctuation = true
}

ephemeral "aws_secretsmanager_random_password" "odoo_key" {
  for_each = toset(["connector", "seed"])

  password_length            = 40
  exclude_punctuation        = true
  exclude_uppercase          = true
  exclude_characters         = local.odoo_hex
  require_each_included_type = true
}

resource "aws_secretsmanager_secret" "odoo_admin" {
  name                    = "${var.project}/${var.env}/odoo-admin"
  description             = "Odoo 19 (in-cluster demo ERP): admin password, master password, the connector and seed API keys; generated by Terraform write-only"
  kms_key_id              = local.data_key_arn
  recovery_window_in_days = var.secrets_recovery_window_days
}

resource "aws_secretsmanager_secret_version" "odoo_admin" {
  secret_id = aws_secretsmanager_secret.odoo_admin.id
  secret_string_wo = jsonencode({
    login           = "admin"
    password        = ephemeral.aws_secretsmanager_random_password.odoo_admin.random_password
    master_password = ephemeral.aws_secretsmanager_random_password.odoo_master.random_password
    connector_key   = ephemeral.aws_secretsmanager_random_password.odoo_key["connector"].random_password
    seed_key        = ephemeral.aws_secretsmanager_random_password.odoo_key["seed"].random_password
  })
  secret_string_wo_version = 1
}
