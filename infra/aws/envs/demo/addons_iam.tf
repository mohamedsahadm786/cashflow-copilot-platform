# Pod Identity roles for the workloads that call AWS (ADR-041). The add-ons themselves are
# installed in 6.6 by Argo CD at these versions (TOOLS.md): AWS Load Balancer Controller
# 3.7.0 (chart 3.7.0), External Secrets Operator 2.15.0, cert-manager 1.21.3, ExternalDNS
# 0.24.0 (chart 1.24.0), Karpenter 1.15.3 (eks.tf). Each role: one workload's service
# account, its own least-privilege policy, the workload boundary.

locals {
  secrets_prefix_arn = "arn:${local.partition}:secretsmanager:${var.region}:${local.account_id}:secret:${var.project}/${var.env}/*"
  zone_arn           = "arn:${local.partition}:route53:::hostedzone/${local.zone_id}"
}

# ------------------------------------------------------------------ the app (S3 + KMS)
# Not Secrets Manager: the app reads its secrets from Kubernetes Secrets that External
# Secrets fills; only External Secrets may read Secrets Manager.
data "aws_iam_policy_document" "app" {
  statement {
    sid       = "ListTenantPrefixes"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.this["documents"].arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["tenants/*"]
    }
  }
  statement {
    sid       = "TenantObjects"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.this["documents"].arn}/tenants/*"]
  }
  statement {
    # 6.6: the demo seed Job reads its inputs (synthetic corpus + recorded summaries) that the
    # aws-apply `up` job uploads under seed/ (read-only; no other prefix).
    sid       = "ListSeedInputs"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.this["documents"].arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["seed/*"]
    }
  }
  statement {
    sid       = "ReadSeedInputs"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.this["documents"].arn}/seed/*"]
  }
  statement {
    # SSE-KMS on the bucket, and the app's own envelope encryption (KMS_KEY_ID).
    sid       = "DataKey"
    actions   = ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
    resources = [local.data_key_arn]
  }
  # 6.6c (ADR-043, ses.tf): invitation e-mails, only when a sender is set: that identity
  # only, and only From that address.
  dynamic "statement" {
    for_each = var.ses_sender_email == "" ? [] : [local.ses_identity_arn]
    content {
      sid       = "SendInvitations"
      actions   = ["ses:SendEmail"]
      resources = [statement.value]
      condition {
        test     = "StringEquals"
        variable = "ses:FromAddress"
        values   = [var.ses_sender_email]
      }
    }
  }
}

module "role_app" {
  source = "../../modules/pod-identity-role"

  name                     = "${local.name}-app"
  description              = "cashflow app pods: tenant objects in S3 + the data key"
  cluster_name             = module.eks.cluster_name
  permissions_boundary_arn = local.boundary_arn
  policy_json              = data.aws_iam_policy_document.app.json
  attach_inline_policy     = true
  service_accounts         = [for sa in var.app_service_accounts : { namespace = var.app_namespace, name = sa }]
}

# ------------------------------------------------------------------ External Secrets Operator
data "aws_iam_policy_document" "external_secrets" {
  statement {
    sid       = "ReadOurSecrets"
    actions   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret", "secretsmanager:ListSecretVersionIds"]
    resources = [local.secrets_prefix_arn, aws_db_instance.pg.master_user_secret[0].secret_arn]
  }
  statement {
    sid       = "DecryptThroughSecretsManager"
    actions   = ["kms:Decrypt"]
    resources = [local.data_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["secretsmanager.${var.region}.amazonaws.com"]
    }
  }
}

module "role_external_secrets" {
  source = "../../modules/pod-identity-role"

  name                     = "${local.name}-external-secrets"
  description              = "External Secrets Operator: read ${var.project}/${var.env}/* + the RDS master secret"
  cluster_name             = module.eks.cluster_name
  permissions_boundary_arn = local.boundary_arn
  policy_json              = data.aws_iam_policy_document.external_secrets.json
  attach_inline_policy     = true
  service_accounts         = [{ namespace = "external-secrets", name = "external-secrets" }]
}

# ------------------------------------------------------------------ AWS Load Balancer Controller
# The controller's own reference policy for v3.7.0, unchanged (sha256 checked by a unit test).
module "role_lb_controller" {
  source = "../../modules/pod-identity-role"

  name                     = "${local.name}-lb-controller"
  description              = "AWS Load Balancer Controller v3.7.0 (reference IAM policy)"
  cluster_name             = module.eks.cluster_name
  permissions_boundary_arn = local.boundary_arn
  policy_json              = file("${path.module}/policies/aws-load-balancer-controller-v3.7.0.json")
  attach_inline_policy     = true
  service_accounts         = [{ namespace = "kube-system", name = "aws-load-balancer-controller" }]
}

# ------------------------------------------------------------------ Kyverno (image signatures in ECR)
# Kyverno's admission controller reads our images' signatures and attestations (OCI
# referrers) from ECR to verify them (ImageValidatingPolicy credentials.providers: amazon).
# Read-only on our repositories; the public key is in the policy itself (no kms:* here).
data "aws_iam_policy_document" "kyverno" {
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "ReadOurRepositories"
    actions = [
      "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability",
      "ecr:DescribeImages", "ecr:ListImages",
    ]
    resources = [for r in var.ecr_repositories : "arn:${local.partition}:ecr:${var.region}:${local.account_id}:repository/${r}"]
  }
}

module "role_kyverno" {
  source = "../../modules/pod-identity-role"

  name                     = "${local.name}-kyverno"
  description              = "Kyverno admission controller: read our ECR images' signatures (no push, no keys)"
  cluster_name             = module.eks.cluster_name
  permissions_boundary_arn = local.boundary_arn
  policy_json              = data.aws_iam_policy_document.kyverno.json
  attach_inline_policy     = true
  service_accounts         = [{ namespace = "kyverno", name = "kyverno-admission-controller" }]
}

# ------------------------------------------------------------------ EBS CSI driver
module "role_ebs_csi" {
  source = "../../modules/pod-identity-role"

  name                     = "${local.name}-ebs-csi"
  description              = "EBS CSI driver (AWS-managed reference policy)"
  cluster_name             = module.eks.cluster_name
  permissions_boundary_arn = local.boundary_arn
  managed_policy_arns      = ["arn:${local.partition}:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy"]
  service_accounts         = [{ namespace = "kube-system", name = "ebs-csi-controller-sa" }]
  create_associations      = false # the add-on carries it (eks.tf)
}

# ------------------------------------------------------------------ DNS (only with a zone)
data "aws_iam_policy_document" "external_dns" {
  count = var.domain_name == "" ? 0 : 1

  statement {
    sid       = "OurZoneRecords"
    actions   = ["route53:ChangeResourceRecordSets", "route53:ListResourceRecordSets", "route53:ListTagsForResources"]
    resources = [local.zone_arn]
  }
  statement {
    sid       = "FindZones"
    actions   = ["route53:ListHostedZones"]
    resources = ["*"]
  }
}

module "role_external_dns" {
  source = "../../modules/pod-identity-role"
  count  = var.domain_name == "" ? 0 : 1

  name                     = "${local.name}-external-dns"
  description              = "ExternalDNS 0.24.0: records in ${var.domain_name} only"
  cluster_name             = module.eks.cluster_name
  permissions_boundary_arn = local.boundary_arn
  policy_json              = data.aws_iam_policy_document.external_dns[0].json
  attach_inline_policy     = true
  service_accounts         = [{ namespace = "external-dns", name = "external-dns" }]
}

data "aws_iam_policy_document" "cert_manager" {
  count = var.domain_name == "" ? 0 : 1

  statement {
    sid       = "ChangeStatus"
    actions   = ["route53:GetChange"]
    resources = ["arn:${local.partition}:route53:::change/*"]
  }
  statement {
    # DNS-01 only: TXT records named _acme-challenge.* in our zone, nothing else.
    sid       = "AcmeChallengeRecordsOnly"
    actions   = ["route53:ChangeResourceRecordSets"]
    resources = [local.zone_arn]
    condition {
      test     = "ForAllValues:StringLike"
      variable = "route53:ChangeResourceRecordSetsNormalizedRecordNames"
      values   = ["_acme-challenge.*"]
    }
    condition {
      test     = "ForAllValues:StringEquals"
      variable = "route53:ChangeResourceRecordSetsRecordTypes"
      values   = ["TXT"]
    }
  }
  statement {
    sid       = "ReadZone"
    actions   = ["route53:ListResourceRecordSets"]
    resources = [local.zone_arn]
  }
  statement {
    sid       = "FindZone"
    actions   = ["route53:ListHostedZonesByName"]
    resources = ["*"]
  }
}

module "role_cert_manager" {
  source = "../../modules/pod-identity-role"
  count  = var.domain_name == "" ? 0 : 1

  name                     = "${local.name}-cert-manager"
  description              = "cert-manager 1.21.3: DNS-01 TXT records in ${var.domain_name} only"
  cluster_name             = module.eks.cluster_name
  permissions_boundary_arn = local.boundary_arn
  policy_json              = data.aws_iam_policy_document.cert_manager[0].json
  attach_inline_policy     = true
  service_accounts         = [{ namespace = "cert-manager", name = "cert-manager" }]
}
