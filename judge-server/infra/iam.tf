# One role for the machine; its backend containers use it too (README: a difference from the
# big setup, where each workload has its own role). It can read jobs but never write them, so
# the app can't give the agent work.
data "aws_iam_policy_document" "ec2_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "server" {
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid     = "PullOurImages"
    actions = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [
      for r in var.ecr_repositories : "arn:${local.partition}:ecr:${var.region}:${local.account_id}:repository/${r}"
    ]
  }
  statement {
    sid       = "ListTenantDocuments"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.this["documents"].arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["tenants/*"]
    }
  }
  statement {
    sid       = "TenantDocuments"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.this["documents"].arn}/tenants/*"]
  }
  statement {
    sid       = "ListOps"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.this["ops"].arn]
  }
  statement {
    sid       = "ReadJobsBundlesCopies"
    actions   = ["s3:GetObject"]
    resources = [for p in ["jobs", "bundles", "copies", "backups"] : "${aws_s3_bucket.this["ops"].arn}/${p}/*"]
  }
  statement {
    sid       = "WriteLogsAndBackups"
    actions   = ["s3:PutObject"]
    resources = [for p in ["logs", "results", "backups"] : "${aws_s3_bucket.this["ops"].arn}/${p}/*"]
  }
  statement {
    sid       = "ReadOurOneSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.env.arn]
  }
  statement {
    sid       = "DataKey"
    actions   = ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
    resources = [local.data_key_arn]
  }
}

resource "aws_iam_role" "server" {
  name                 = "${local.name}-instance"
  description          = "Judge server: pull our images, its own buckets, its one secret, the data key, SSM"
  assume_role_policy   = data.aws_iam_policy_document.ec2_trust.json
  permissions_boundary = data.aws_iam_policy.boundary.arn
}

resource "aws_iam_role_policy" "server" {
  name   = "server"
  role   = aws_iam_role.server.id
  policy = data.aws_iam_policy_document.server.json
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.server.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "server" {
  name = "${local.name}-instance"
  role = aws_iam_role.server.name
}
