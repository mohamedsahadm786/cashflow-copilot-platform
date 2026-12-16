# One IAM role for one Kubernetes workload, through EKS Pod Identity (ADR-041): the role
# trusts only the EKS Pod Identity service, carries the workload permissions boundary, and
# is associated with exactly the (namespace, service account) pairs given. No OIDC provider,
# no IRSA annotation on the service account.
terraform {
  required_version = "1.17.2"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.74.0"
    }
  }
}

variable "name" {
  description = "Role name; must start with the project prefix the apply role is allowed to manage."
  type        = string
}

variable "description" {
  description = "The role description (what the workload may do)."
  type        = string
}

variable "cluster_name" {
  description = "The EKS cluster the associations belong to."
  type        = string
}

variable "service_accounts" {
  description = "The Kubernetes service accounts that receive this role: list of {namespace, name}."
  type = list(object({
    namespace = string
    name      = string
  }))

  validation {
    condition     = length(var.service_accounts) > 0
    error_message = "At least one service account."
  }
}

variable "policy_json" {
  description = "Inline policy (least privilege, written for this workload). Used only when attach_inline_policy is true."
  type        = string
  default     = null
}

variable "attach_inline_policy" {
  description = <<-EOT
    Whether policy_json is attached. A plain bool known at plan time: deciding from
    policy_json itself fails `count` when the JSON depends on resources created in the same
    apply (first CI plan, 16 Dec 2026: "Invalid count argument").
  EOT
  type        = bool
  default     = false
}

variable "managed_policy_arns" {
  description = "AWS-managed policies to attach (only where AWS publishes the reference policy, e.g. the EBS CSI driver)."
  type        = list(string)
  default     = []
}

variable "permissions_boundary_arn" {
  description = "The workload permissions boundary (bootstrap); every env role carries it."
  type        = string
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "this" {
  name                 = var.name
  description          = var.description
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  permissions_boundary = var.permissions_boundary_arn
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "this" {
  count  = var.attach_inline_policy ? 1 : 0
  name   = "least-privilege"
  role   = aws_iam_role.this.id
  policy = var.policy_json
}

resource "aws_iam_role_policy_attachment" "managed" {
  for_each   = toset(var.managed_policy_arns)
  role       = aws_iam_role.this.name
  policy_arn = each.value
}

variable "create_associations" {
  description = <<-EOT
    Create the Pod Identity associations here. False when an EKS add-on carries its own
    association (aws_eks_addon.pod_identity_association): a separate association is created
    in parallel with the add-on, its pods start without credentials and crash-loop (first
    apply, 16 Dec 2026: the EBS CSI driver "no EC2 IMDS role found", add-on CREATE_FAILED).
  EOT
  type        = bool
  default     = true
}

resource "aws_eks_pod_identity_association" "this" {
  for_each = var.create_associations ? { for sa in var.service_accounts : "${sa.namespace}/${sa.name}" => sa } : {}

  cluster_name    = var.cluster_name
  namespace       = each.value.namespace
  service_account = each.value.name
  role_arn        = aws_iam_role.this.arn
}

output "role_arn" {
  description = "The role ARN."
  value       = aws_iam_role.this.arn
}

output "role_name" {
  description = "The role name."
  value       = aws_iam_role.this.name
}
