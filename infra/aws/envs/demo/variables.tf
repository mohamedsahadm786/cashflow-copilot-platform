variable "region" {
  description = "AWS region (UAE)."
  type        = string
  default     = "me-central-1"
}

variable "project" {
  description = "Project tag and name prefix."
  type        = string
  default     = "cashflow"
}

variable "env" {
  description = "Environment name (tags, resource names)."
  type        = string
  default     = "demo"
}

variable "expires_at" {
  description = "The `expires` tag: when this session's resources must be gone (UTC, YYYY-MM-DDTHH:MMZ). `make aws-demo-up` sets it to now + session hours; `make aws-cost-check` flags anything past it."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z$", var.expires_at))
    error_message = "expires_at must look like 2026-12-20T18:00Z."
  }
}

variable "api_allowed_cidrs" {
  description = "Who may reach the EKS API's public endpoint: the presenter's public IP as x.x.x.x/32 (git-ignored tfvars or -var). Never 0.0.0.0/0."
  type        = list(string)

  validation {
    condition = length(var.api_allowed_cidrs) > 0 && alltrue([
      for c in var.api_allowed_cidrs : can(cidrhost(c, 0)) && !contains(["0.0.0.0/0", "::/0"], c) && tonumber(split("/", c)[1]) >= 16
    ])
    error_message = "api_allowed_cidrs: one or more CIDRs of /16 or narrower; 0.0.0.0/0 is refused."
  }
}

variable "cluster_admin_arns" {
  description = "Extra IAM principals (role ARNs) that get cluster-admin through EKS access entries. The identity that applies is admin already."
  type        = list(string)
  default     = []
}

# ------------------------------------------------------------------ network
variable "vpc_cidr" {
  description = "VPC address range."
  type        = string
  default     = "10.0.0.0/16"
}

variable "azs" {
  description = "Two availability zones (EKS needs two; the cheapest shape that is still multi-AZ for the control plane and RDS subnet groups)."
  type        = list(string)
  default     = ["me-central-1a", "me-central-1b"]

  validation {
    condition     = length(var.azs) == 2
    error_message = "Exactly two AZs (the subnet plan below is written for two)."
  }
}

variable "one_nat_gateway_per_az" {
  description = "false (demo) = ONE NAT gateway for both AZs: $0.0528/h saved, but an AZ outage of the NAT's zone cuts the other zone's egress. true = the HA shape (production)."
  type        = bool
  default     = false
}

variable "vpc_flow_logs" {
  description = "REJECTed flows to CloudWatch Logs (KMS, short retention): evidence for a blocked-traffic question at small cost."
  type        = bool
  default     = true
}

variable "log_retention_days" {
  description = "CloudWatch retention of the EKS audit, RDS and flow logs."
  type        = number
  default     = 7
}

# ------------------------------------------------------------------ EKS
variable "kubernetes_version" {
  description = "EKS Kubernetes minor version (1.37: standard support until 1 Dec 2027)."
  type        = string
  default     = "1.37"
}

variable "system_node_instance_type" {
  description = "The managed node group that runs the add-ons and Karpenter (Graviton)."
  type        = string
  default     = "t4g.medium"
}

variable "system_node_count" {
  description = "Number of system nodes (add-ons + Karpenter)."
  type        = number
  default     = 2
}

variable "addon_versions" {
  description = <<-EOT
    EKS add-on versions for Kubernetes 1.37. Pinned from the AWS EKS user guide tables
    (10 Dec 2026). null = the version AWS marks DEFAULT for this Kubernetes version, read at
    plan time and printed in the `addon_versions` output: copy it here after the first plan.
  EOT
  type        = map(string)
  default = {
    "vpc-cni"                = "v1.23.2-eksbuild.12"
    "coredns"                = "v1.14.7-eksbuild.35"
    "kube-proxy"             = "v1.37.0-eksbuild.39"
    "eks-pod-identity-agent" = null
    "aws-ebs-csi-driver"     = null
  }
}

# ------------------------------------------------------------------ RDS PostgreSQL
variable "db_engine_version" {
  description = "RDS PostgreSQL 18.7 (ships pgvector 0.8.6; the laptop and CNPG run 0.8.7: 6.6 proves the app on 0.8.6)."
  type        = string
  default     = "18.7"
}

variable "db_instance_class" {
  description = "RDS instance class (Graviton)."
  type        = string
  default     = "db.t4g.micro"
}

variable "db_allocated_storage_gb" {
  description = "RDS gp3 storage at create."
  type        = number
  default     = 20
}

variable "db_max_allocated_storage_gb" {
  description = "Storage autoscaling ceiling."
  type        = number
  default     = 50
}

variable "db_multi_az" {
  description = "false in demo (one AZ, half the price). Production: true."
  type        = bool
  default     = false
}

variable "db_backup_retention_days" {
  description = "Automated backups + PITR window. Demo 1 day; production 7 (or more)."
  type        = number
  default     = 1
}

variable "db_iam_auth" {
  description = "IAM database authentication: on (free), so an operator or a job can use short-lived IAM tokens; the app itself uses password roles from Secrets Manager."
  type        = bool
  default     = true
}

variable "danger_db_deletion_protection_off" {
  description = "LOUD on purpose. true (demo) = the database can be destroyed by `terraform destroy`. Production: false (deletion protection ON)."
  type        = bool
  default     = true
}

variable "danger_db_skip_final_snapshot" {
  description = "LOUD on purpose. true (demo: synthetic data, re-seedable) = destroy takes NO final snapshot. Production: false (a final snapshot named <id>-final-<expires_at>)."
  type        = bool
  default     = true
}

# ------------------------------------------------------------------ ElastiCache (Valkey)
variable "cache_node_type" {
  description = "No t4g cache nodes in me-central-1 (10 Dec 2026): cache.t3.micro."
  type        = string
  default     = "cache.t3.micro"
}

variable "cache_engine_version" {
  description = "Valkey engine version."
  type        = string
  default     = "8.2"
}

variable "cache_snapshot_retention_days" {
  description = "0 in demo (the cache holds nothing that can't be rebuilt). Production: >= 1."
  type        = number
  default     = 0
}

# ------------------------------------------------------------------ S3 + secrets
variable "danger_force_destroy_buckets" {
  description = "LOUD on purpose. true (demo) = destroy deletes the buckets WITH their objects. Production: false."
  type        = bool
  default     = true
}

variable "backup_retention_days" {
  description = "pg_dump objects in the backups bucket (6.8) expire after this many days."
  type        = number
  default     = 35
}

variable "secrets_recovery_window_days" {
  description = "0 (demo) = secrets are deleted at once on destroy, so the next session can reuse the names. Production: 7-30."
  type        = number
  default     = 0
}

variable "domain_name" {
  description = "The bootstrap's Route 53 zone (empty = no DNS roles for ExternalDNS / cert-manager)."
  type        = string
  default     = ""
}

variable "app_namespace" {
  description = "The app chart namespace."
  type        = string
  default     = "cashflow"
}

variable "app_service_accounts" {
  description = "The app chart's service accounts that call AWS (S3, KMS): release `cashflow` (deploy/helm/cashflow, componentName)."
  type        = list(string)
  default     = ["cashflow-api", "cashflow-mcp", "cashflow-worker-workflows", "cashflow-worker-agents", "cashflow-events"]
}
