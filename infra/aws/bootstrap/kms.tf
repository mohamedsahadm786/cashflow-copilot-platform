# Two customer-managed keys, kept between sessions ($1 / key-month each, me-central-1):
#  - data:    symmetric, yearly automatic rotation. Encrypts the state bucket, the demo's RDS,
#             S3 buckets, Secrets Manager secrets, EKS Kubernetes Secrets (envelope), the
#             ElastiCache data and the log groups, and is the app's KMS_KEY_ID (connection
#             secrets, BLUEPRINT 5.2). Kept here so a destroyed session leaves no key pending
#             deletion and the next session reuses it.
#  - signing: asymmetric ECC_NIST_P256 SIGN_VERIFY, the cosign release key
#             (awskms:///alias/cashflow-signing, ADR-040's 6.5 seam). The private half never
#             leaves KMS; only the release role may Sign. Asymmetric keys can't auto-rotate:
#             rotation = a new key + an overlap period (docs/runbooks/supply-chain.md).
# Key policies give the account root (IAM) control, so access is granted by IAM policies on
# the roles, plus the CloudWatch Logs service for our log groups only.

data "aws_iam_policy_document" "data_key" {
  statement {
    sid       = "AccountRootManagesTheKeyThroughIam"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
  }

  statement {
    sid = "CloudWatchLogsForOurLogGroups"
    actions = [
      "kms:Encrypt*",
      "kms:Decrypt*",
      "kms:ReEncrypt*",
      "kms:GenerateDataKey*",
      "kms:Describe*",
    ]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["logs.${var.region}.amazonaws.com"]
    }
    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values = [
        "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/aws/eks/${var.project}-*",
        "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/aws/rds/instance/${var.project}-*",
        "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/aws/vpc/${var.project}-*",
        "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/aws/elasticache/${var.project}-*",
      ]
    }
  }
}

resource "aws_kms_key" "data" {
  description             = "${var.project}: data encryption (state, RDS, S3, Secrets Manager, EKS secrets, cache, logs, app envelope)"
  key_usage               = "ENCRYPT_DECRYPT"
  enable_key_rotation     = true
  rotation_period_in_days = 365
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.data_key.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "data" {
  name          = "alias/${var.project}-data"
  target_key_id = aws_kms_key.data.key_id
}

data "aws_iam_policy_document" "signing_key" {
  statement {
    sid       = "AccountRootManagesTheKeyThroughIam"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
  }
}

resource "aws_kms_key" "signing" {
  description              = "${var.project}: cosign release signing key (ADR-040). Sign only from the CI release role."
  key_usage                = "SIGN_VERIFY"
  customer_master_key_spec = "ECC_NIST_P256"
  deletion_window_in_days  = 30
  policy                   = data.aws_iam_policy_document.signing_key.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "signing" {
  name          = "alias/${var.project}-signing"
  target_key_id = aws_kms_key.signing.key_id
}
