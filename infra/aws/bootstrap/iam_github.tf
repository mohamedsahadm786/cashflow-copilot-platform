# GitHub Actions -> AWS with OIDC: no stored keys anywhere (ADR-013). Three roles, each the
# smallest thing its job needs:
#   ci-plan    any pull request of this repository (and main): read-only + the state lock.
#   ci-apply   only a job in the GitHub environment `aws-apply` (required reviewers; its
#              deployment-branch rule allows main only: runbook section 5). Not used by CI in 6.5.
#   ci-release only workflows on refs/heads/main: push to our four ECR repositories and
#              sign with the KMS signing key (the 6.4 supply-chain job, ADR-040).
# Pull requests from forks get no OIDC token (GitHub withholds id-token for them).
# Every role the envs create carries the workload permissions boundary below.

locals {
  oidc_host      = "token.actions.githubusercontent.com"
  repo_sub       = var.github_sub_prefix != "" ? var.github_sub_prefix : "repo:${var.github_repository}"
  ci_role_prefix = "${var.project}-ci-"
  # Roles and policies the apply role may create: named "<project>-*" (never "<project>-ci-*").
  workload_role_arn   = "arn:${local.partition}:iam::${local.account_id}:role/${var.project}-*"
  workload_policy_arn = "arn:${local.partition}:iam::${local.account_id}:policy/${var.project}-*"
  ci_role_arn         = "arn:${local.partition}:iam::${local.account_id}:role/${local.ci_role_prefix}*"
  boundary_arn        = "arn:${local.partition}:iam::${local.account_id}:policy/${var.project}-workload-boundary"
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://${local.oidc_host}"
  client_id_list = ["sts.amazonaws.com"]
  # thumbprint_list omitted: AWS validates GitHub's certificate against its trusted CAs.
}

data "aws_iam_policy_document" "trust" {
  for_each = {
    plan    = ["${local.repo_sub}:pull_request", "${local.repo_sub}:ref:refs/heads/main"]
    apply   = ["${local.repo_sub}:environment:${var.github_apply_environment}"]
    release = ["${local.repo_sub}:ref:refs/heads/main"]
  }

  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = each.value
    }
  }
}

# ------------------------------------------------------------------ state access (plan + apply)
data "aws_iam_policy_document" "state_rw" {
  statement {
    sid       = "StateBucketList"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
  }
  statement {
    sid       = "StateObjectsRead"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.state.arn}/*"]
  }
  statement {
    sid       = "StateLockFiles"
    actions   = ["s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.state.arn}/*.tflock"]
  }
  statement {
    sid       = "StateKey"
    actions   = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.data.arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${var.region}.amazonaws.com"]
    }
  }
}

# ------------------------------------------------------------------ ci-plan
# AWS's ReadOnlyAccess covers what `terraform plan` refreshes, but it can also READ DATA
# (objects, secret values, parameters, log lines, images). Those reads are denied, so a
# pull request that changes the workflow can't exfiltrate tenant data with this role.
data "aws_iam_policy_document" "plan_deny_data" {
  statement {
    sid    = "NoDataReads"
    effect = "Deny"
    actions = [
      "secretsmanager:GetSecretValue",
      "logs:GetLogEvents",
      "logs:FilterLogEvents",
      "logs:StartQuery",
      "logs:GetQueryResults",
      "logs:StartLiveTail",
      "ec2:GetPasswordData",
      "ec2:GetConsoleOutput",
      "ec2:GetConsoleScreenshot",
      "rds:DownloadDBLogFilePortion",
      "rds:DownloadCompleteDBLogFile",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
      "dynamodb:GetItem",
      "dynamodb:BatchGetItem",
      "dynamodb:Query",
      "dynamodb:Scan",
      "sqs:ReceiveMessage",
      "athena:GetQueryResults",
    ]
    resources = ["*"]
  }
  statement {
    # Our own parameters may hold values; the public ones (AMI ids under /aws/service/)
    # are not ours and stay readable for plan.
    sid       = "NoAccountParameterReads"
    effect    = "Deny"
    actions   = ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath", "ssm:GetParameterHistory"]
    resources = ["arn:${local.partition}:ssm:*:${local.account_id}:parameter/*"]
  }
  statement {
    # The state's own decrypt goes through S3 and stays allowed.
    sid       = "NoDirectDecrypt"
    effect    = "Deny"
    actions   = ["kms:Decrypt"]
    resources = ["*"]
    condition {
      test     = "StringNotEquals"
      variable = "kms:ViaService"
      values   = ["s3.${var.region}.amazonaws.com"]
    }
  }
  statement {
    sid           = "NoObjectReadsOutsideState"
    effect        = "Deny"
    actions       = ["s3:GetObject", "s3:GetObjectVersion"]
    not_resources = ["${aws_s3_bucket.state.arn}/*"]
  }
}

resource "aws_iam_role" "ci_plan" {
  name                 = "${local.ci_role_prefix}plan"
  description          = "GitHub Actions: terraform plan on pull requests (read-only, no data reads)"
  assume_role_policy   = data.aws_iam_policy_document.trust["plan"].json
  max_session_duration = 3600
}

resource "aws_iam_role_policy_attachment" "ci_plan_readonly" {
  role       = aws_iam_role.ci_plan.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/ReadOnlyAccess"
}

resource "aws_iam_role_policy" "ci_plan_state" {
  name   = "terraform-state"
  role   = aws_iam_role.ci_plan.id
  policy = data.aws_iam_policy_document.state_rw.json
}

# Terraform evaluates ephemeral resources during plan too: the demo env's passwords come from
# `ephemeral "aws_secretsmanager_random_password"` (so they never reach state), which calls
# secretsmanager:GetRandomPassword. It only returns random characters (no resource, no data),
# and ReadOnlyAccess doesn't include it (first CI plan, 16 Dec 2026: AccessDenied).
data "aws_iam_policy_document" "plan_ephemeral" {
  statement {
    sid       = "EphemeralRandomPasswords"
    actions   = ["secretsmanager:GetRandomPassword"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "ci_plan_ephemeral" {
  name   = "terraform-ephemeral"
  role   = aws_iam_role.ci_plan.id
  policy = data.aws_iam_policy_document.plan_ephemeral.json
}

resource "aws_iam_role_policy" "ci_plan_deny_data" {
  name   = "no-data-reads"
  role   = aws_iam_role.ci_plan.id
  policy = data.aws_iam_policy_document.plan_deny_data.json
}

# ------------------------------------------------------------------ workload permissions boundary
# Attached to every role an env creates (cluster, nodes, Karpenter, add-ons, app, judge).
# Whatever policy such a role is given, it can never: change IAM in a way that escalates
# (new roles / users / keys / policies, trust or boundary edits), touch the Terraform state,
# administer or delete KMS keys, sign releases, or change billing / the organisation.
# Karpenter's instance-profile actions stay possible (it manages its node profiles).
data "aws_iam_policy_document" "boundary" {
  statement {
    sid       = "AllowServiceWork"
    actions   = ["*"]
    resources = ["*"]
  }
  statement {
    sid    = "NoIamEscalation"
    effect = "Deny"
    actions = [
      "iam:CreateRole", "iam:DeleteRole", "iam:UpdateRole", "iam:UpdateAssumeRolePolicy",
      "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:AttachRolePolicy", "iam:DetachRolePolicy",
      "iam:PutRolePermissionsBoundary", "iam:DeleteRolePermissionsBoundary",
      "iam:TagRole", "iam:UntagRole",
      "iam:CreateUser", "iam:DeleteUser", "iam:CreateAccessKey", "iam:UpdateAccessKey",
      "iam:CreateLoginProfile", "iam:UpdateLoginProfile", "iam:AttachUserPolicy", "iam:PutUserPolicy",
      "iam:AddUserToGroup", "iam:AttachGroupPolicy", "iam:PutGroupPolicy",
      "iam:CreatePolicy", "iam:CreatePolicyVersion", "iam:SetDefaultPolicyVersion", "iam:DeletePolicy",
      "iam:CreateOpenIDConnectProvider", "iam:UpdateOpenIDConnectProviderThumbprint",
      "iam:AddClientIDToOpenIDConnectProvider", "iam:CreateSAMLProvider", "iam:UpdateSAMLProvider",
    ]
    resources = ["*"]
  }
  statement {
    sid    = "NoKeyAdministrationOrSigning"
    effect = "Deny"
    actions = [
      "kms:ScheduleKeyDeletion", "kms:DisableKey", "kms:PutKeyPolicy", "kms:CreateKey",
      "kms:DisableKeyRotation", "kms:UpdateAlias", "kms:DeleteAlias", "kms:Sign",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "NoStateAccess"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.state.arn, "${aws_s3_bucket.state.arn}/*"]
  }
  statement {
    sid    = "NoAccountOrBilling"
    effect = "Deny"
    actions = [
      "organizations:*", "account:*", "billing:*", "budgets:*", "aws-portal:*",
      "ce:*", "cur:*", "sso:*", "identitystore:*",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "workload_boundary" {
  name        = "${var.project}-workload-boundary"
  description = "Permissions boundary for every role the cashflow envs create (ADR-041)"
  policy      = data.aws_iam_policy_document.boundary.json
}

# ------------------------------------------------------------------ ci-apply
# What `terraform apply` of envs/demo and envs/judge needs, and no more than its shape:
# full control of the services those roots use, IAM only for roles / policies / instance
# profiles named "<project>-*" that carry the workload boundary, never the CI roles, the
# boundary itself, the state bucket's configuration or the KMS keys' administration.
data "aws_iam_policy_document" "apply" {
  statement {
    sid       = "StateObjectsWrite"
    actions   = ["s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.state.arn}/*"]
  }

  statement {
    sid = "EnvServices"
    actions = [
      "ec2:*", "eks:*", "rds:*", "elasticache:*", "autoscaling:*", "logs:*", "events:*",
      # 6.6 (ADR-042): the env's own internal ALB + target groups, and the CloudFront
      # distribution with its VPC origin (Terraform owns them, so `down` removes them).
      "sqs:*", "route53:*", "elasticloadbalancing:*", "cloudfront:*", "ssm:GetParameter",
      "ssm:GetParameters", "sts:GetCallerIdentity", "kms:ListAliases", "kms:DescribeKey",
      "kms:ListResourceTags", "kms:GetKeyPolicy", "kms:GetKeyRotationStatus",
      "iam:Get*", "iam:List*", "ecr:Describe*", "ecr:List*", "tag:GetResources",
    ]
    resources = ["*"]
  }

  statement {
    # 6.6c (ADR-043, envs/demo/ses.tf): the invitation sender's SES identity, only when an
    # environment sets ses_sender_email. Identities named by address, this account + Region.
    sid = "EnvSesIdentity"
    actions = [
      "ses:CreateEmailIdentity", "ses:DeleteEmailIdentity", "ses:GetEmailIdentity",
      "ses:TagResource", "ses:UntagResource", "ses:ListTagsForResource",
    ]
    resources = ["arn:${local.partition}:ses:${var.region}:${local.account_id}:identity/*"]
  }

  statement {
    sid       = "EnvSecrets"
    actions   = ["secretsmanager:*"]
    resources = ["arn:${local.partition}:secretsmanager:${var.region}:${local.account_id}:secret:${var.project}/*"]
  }
  statement {
    sid       = "RandomPasswords"
    actions   = ["secretsmanager:GetRandomPassword"]
    resources = ["*"]
  }
  statement {
    # RDS `manage_master_user_password`: RDS creates the master-password secret as the
    # caller, named `rds!db-<id>` (outside our `cashflow/*` prefix). First apply, 16 Dec 2026:
    # "The user isn't authorized to create a secret in AWS Secrets Manager".
    sid = "RdsManagedMasterSecret"
    actions = [
      "secretsmanager:CreateSecret", "secretsmanager:TagResource", "secretsmanager:DeleteSecret",
      "secretsmanager:DescribeSecret", "secretsmanager:PutSecretValue", "secretsmanager:UpdateSecret",
      "secretsmanager:RotateSecret", "secretsmanager:CancelRotateSecret",
    ]
    resources = ["arn:${local.partition}:secretsmanager:${var.region}:${local.account_id}:secret:rds!*"]
  }

  statement {
    sid = "EnvBuckets"
    actions = [
      "s3:CreateBucket", "s3:DeleteBucket", "s3:Get*", "s3:List*", "s3:Put*",
      "s3:DeleteBucketPolicy", "s3:DeleteObject", "s3:DeleteObjectVersion",
    ]
    resources = ["arn:${local.partition}:s3:::${var.project}-*", "arn:${local.partition}:s3:::${var.project}-*/*"]
  }

  statement {
    sid = "UseTheDataKey"
    actions = [
      "kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*",
      "kms:CreateGrant", "kms:ListGrants", "kms:RevokeGrant", "kms:DescribeKey",
    ]
    resources = [aws_kms_key.data.arn]
  }

  statement {
    sid       = "WorkloadRolesWithBoundary"
    actions   = ["iam:CreateRole", "iam:PutRolePermissionsBoundary", "iam:AttachRolePolicy", "iam:DetachRolePolicy", "iam:PutRolePolicy", "iam:DeleteRolePolicy"]
    resources = [local.workload_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PermissionsBoundary"
      values   = [local.boundary_arn]
    }
  }
  statement {
    sid       = "WorkloadRolesLifecycle"
    actions   = ["iam:DeleteRole", "iam:TagRole", "iam:UntagRole", "iam:UpdateRole", "iam:UpdateRoleDescription", "iam:UpdateAssumeRolePolicy"]
    resources = [local.workload_role_arn]
  }
  statement {
    sid       = "WorkloadPassRole"
    actions   = ["iam:PassRole"]
    resources = [local.workload_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["eks.amazonaws.com", "ec2.amazonaws.com", "pods.eks.amazonaws.com", "vpc-flow-logs.amazonaws.com", "monitoring.rds.amazonaws.com"]
    }
  }
  statement {
    sid = "WorkloadInstanceProfiles"
    actions = [
      "iam:CreateInstanceProfile", "iam:DeleteInstanceProfile", "iam:AddRoleToInstanceProfile",
      "iam:RemoveRoleFromInstanceProfile", "iam:TagInstanceProfile", "iam:UntagInstanceProfile",
    ]
    resources = ["arn:${local.partition}:iam::${local.account_id}:instance-profile/${var.project}-*"]
  }
  statement {
    sid = "WorkloadPolicies"
    actions = [
      "iam:CreatePolicy", "iam:DeletePolicy", "iam:CreatePolicyVersion", "iam:DeletePolicyVersion",
      "iam:TagPolicy", "iam:UntagPolicy",
    ]
    resources = [local.workload_policy_arn]
  }
  statement {
    sid       = "ServiceLinkedRoles"
    actions   = ["iam:CreateServiceLinkedRole"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "iam:AWSServiceName"
      values = [
        "eks.amazonaws.com", "eks-nodegroup.amazonaws.com", "rds.amazonaws.com",
        "elasticache.amazonaws.com", "autoscaling.amazonaws.com",
        "elasticloadbalancing.amazonaws.com", "spot.amazonaws.com",
        # 6.6: CloudFront VPC origins (AWSServiceRoleForCloudFrontVPCOrigin, made on first use).
        "vpcorigin.cloudfront.amazonaws.com",
      ]
    }
  }

  statement {
    # Reading them (plan refresh) is fine; changing them is not.
    sid         = "NeverTheCiRolesOrTheBoundary"
    effect      = "Deny"
    not_actions = ["iam:Get*", "iam:List*"]
    resources   = [local.ci_role_arn, local.boundary_arn, aws_iam_openid_connect_provider.github.arn]
  }
  statement {
    sid       = "NeverRemoveABoundary"
    effect    = "Deny"
    actions   = ["iam:DeleteRolePermissionsBoundary", "iam:DeleteUserPermissionsBoundary"]
    resources = ["*"]
  }
  statement {
    sid    = "NeverReconfigureTheStateBucket"
    effect = "Deny"
    actions = [
      "s3:DeleteBucket", "s3:PutBucketPolicy", "s3:DeleteBucketPolicy", "s3:PutBucketVersioning",
      "s3:PutEncryptionConfiguration", "s3:PutLifecycleConfiguration", "s3:PutBucketPublicAccessBlock",
    ]
    resources = [aws_s3_bucket.state.arn]
  }
}

resource "aws_iam_role" "ci_apply" {
  name                 = "${local.ci_role_prefix}apply"
  description          = "GitHub Actions: terraform apply of the envs, only from the aws-apply environment (reviewed, main only)"
  assume_role_policy   = data.aws_iam_policy_document.trust["apply"].json
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "ci_apply_state" {
  name   = "terraform-state"
  role   = aws_iam_role.ci_apply.id
  policy = data.aws_iam_policy_document.state_rw.json
}

resource "aws_iam_role_policy" "ci_apply" {
  name   = "apply-envs"
  role   = aws_iam_role.ci_apply.id
  policy = data.aws_iam_policy_document.apply.json
}

# ------------------------------------------------------------------ ci-release
data "aws_iam_policy_document" "release" {
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "EcrPushOurRepositories"
    actions = [
      "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:CompleteLayerUpload",
      "ecr:DescribeImages", "ecr:GetDownloadUrlForLayer", "ecr:InitiateLayerUpload",
      "ecr:ListImages", "ecr:PutImage", "ecr:UploadLayerPart",
    ]
    resources = [for r in aws_ecr_repository.this : r.arn]
  }
  statement {
    sid       = "EcrLayersEncryptedWithTheDataKey"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
    resources = [aws_kms_key.data.arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ecr.${var.region}.amazonaws.com"]
    }
  }
  statement {
    sid       = "SignReleases"
    actions   = ["kms:Sign", "kms:GetPublicKey", "kms:DescribeKey"]
    resources = [aws_kms_key.signing.arn]
  }
}

resource "aws_iam_role" "ci_release" {
  name                 = "${local.ci_role_prefix}release"
  description          = "GitHub Actions on main: push images to ECR and sign them with the KMS signing key"
  assume_role_policy   = data.aws_iam_policy_document.trust["release"].json
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "ci_release" {
  name   = "push-and-sign"
  role   = aws_iam_role.ci_release.id
  policy = data.aws_iam_policy_document.release.json
}
