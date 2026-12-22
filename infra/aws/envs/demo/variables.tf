variable "region" {
  description = "AWS Region. eu-north-1 (Stockholm) = the project's own Free plan account (home Region fixed; synthetic data only); me-central-1 (UAE) = a UAE / BYOC customer account."
  type        = string
  default     = "eu-north-1"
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
  description = "Two availability zones (EKS needs two; the cheapest shape that is still multi-AZ for the control plane and RDS subnet groups). null = <region>a and <region>b."
  type        = list(string)
  default     = null

  validation {
    condition     = var.azs == null ? true : length(var.azs) == 2
    error_message = "Exactly two AZs (the subnet plan below is written for two)."
  }
}

variable "one_nat_gateway_per_az" {
  description = "false (demo) = ONE NAT gateway for both AZs: one NAT-hour saved ($0.046 in eu-north-1, $0.0528 in me-central-1), but an AZ outage of the NAT's zone cuts the other zone's egress. true = the HA shape (production)."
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

variable "allowed_instance_types" {
  description = "The EC2 instance types this ACCOUNT may launch. The project's Free plan account allows only these six (15 Dec 2026); a Paid or customer account widens the list. Every node type below must be in it, and Karpenter's controller is denied any other type at the IAM level."
  type        = list(string)
  default     = ["t3.micro", "t3.small", "t4g.micro", "t4g.small", "c7i-flex.large", "m7i-flex.large"]
}

variable "system_node_instance_types" {
  description = "The managed node group: x86_64 (our images are linux/amd64). m7i-flex.large = 2 vCPU / 8 GiB, Free-plan eligible: 6.6 runs the add-ons AND the app on these two nodes (the embedding worker alone requests 3 GiB, more than a 4 GiB c7i-flex.large can give after the system pods); +$0.022/h per node over c7i-flex.large."
  type        = list(string)
  default     = ["m7i-flex.large"]

  validation {
    condition     = length(var.system_node_instance_types) > 0 && length(setsubtract(var.system_node_instance_types, var.allowed_instance_types)) == 0
    error_message = "system_node_instance_types must be non-empty and within allowed_instance_types (the account's plan refuses other types)."
  }
}

variable "karpenter_instance_types" {
  description = "What Karpenter may launch for the app (6.6's NodePool uses this output as its instance-type requirement, arch amd64): m7i-flex.large (8 GiB) first, c7i-flex.large (4 GiB)."
  type        = list(string)
  default     = ["m7i-flex.large", "c7i-flex.large"]

  validation {
    condition     = length(var.karpenter_instance_types) > 0 && length(setsubtract(var.karpenter_instance_types, var.allowed_instance_types)) == 0
    error_message = "karpenter_instance_types must be non-empty and within allowed_instance_types."
  }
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
    # P3-25 (21 Dec up): the api/web HPAs had no metrics ("unable to fetch metrics from
    # resource metrics API"), so Argo CD's wait never saw the app Healthy. The EKS community
    # add-on (port 10251, already open from the control plane in the module's node rules).
    "metrics-server" = null
  }
}

# ------------------------------------------------------------------ RDS PostgreSQL
variable "db_engine_version" {
  description = "RDS PostgreSQL 18.7 (ships pgvector 0.8.6; the laptop and CNPG run 0.8.7: 6.6 proves the app on 0.8.6)."
  type        = string
  default     = "18.7"
}

variable "db_instance_class" {
  description = "RDS instance class. db.t4g.micro ($0.016/h in eu-north-1); if the Free plan refuses it at create, db.t3.micro ($0.019/h) is the fallback (runbook section 9)."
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
  description = "Valkey node type: cache.t4g.micro in eu-north-1 ($0.016/h); me-central-1 has no t4g cache nodes, use cache.t3.micro there (and on a Free plan refusal)."
  type        = string
  default     = "cache.t4g.micro"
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
  description = "The app chart's service accounts that call AWS (S3, KMS): release `cashflow` (deploy/helm/cashflow, componentName); cashflow-seed = the demo seed Job (6.6)."
  type        = list(string)
  default     = ["cashflow-api", "cashflow-mcp", "cashflow-worker-workflows", "cashflow-worker-agents", "cashflow-events", "cashflow-seed"]
}

# ------------------------------------------------------------------ the public entrance (6.6)
variable "cloudfront_price_class" {
  description = "CloudFront edge locations used: PriceClass_100 (North America + Europe, the cheapest; the demo's viewers are few). PriceClass_200 adds the Middle East (UAE edges) for a production audience there."
  type        = string
  default     = "PriceClass_100"

  validation {
    condition     = contains(["PriceClass_100", "PriceClass_200", "PriceClass_All"], var.cloudfront_price_class)
    error_message = "cloudfront_price_class must be PriceClass_100, PriceClass_200 or PriceClass_All."
  }
}

variable "app_domain_aliases" {
  description = "Optional: the app's own host names (e.g. [\"app.example.com\"]) as CloudFront alternate domain names. Empty = the distribution's *.cloudfront.net name only (no domain needed). Needs app_certificate_arn."
  type        = list(string)
  default     = []
}

variable "app_certificate_arn" {
  description = "Optional: an ACM certificate in us-east-1 (CloudFront's Region) covering app_domain_aliases. Empty with no aliases."
  type        = string
  default     = ""

  validation {
    condition     = var.app_certificate_arn == "" || can(regex("^arn:aws[a-z-]*:acm:us-east-1:", var.app_certificate_arn))
    error_message = "app_certificate_arn must be an ACM certificate in us-east-1 (CloudFront only reads certificates there)."
  }
}

variable "ecr_repositories" {
  description = "The bootstrap's image repositories the cluster pulls (Kyverno reads their signatures; the nodes pull with their own role)."
  type        = list(string)
  default     = ["cashflow-backend", "cashflow-backend-embed", "cashflow-web"]
}

variable "ses_sender_email" {
  description = "Optional (6.6c/6.6d): the SES sender of platform e-mails. The identity must exist in the bootstrap (infra/aws/bootstrap/ses.tf, verified once); this env only reads it and grants the app ses:SendEmail on it. Empty = no SES (the eks-demo uses PLATFORM_MAILER=gmail). SES needs a domain of our own to pass DMARC."
  type        = string
  default     = ""

  validation {
    condition     = var.ses_sender_email == "" || can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.ses_sender_email))
    error_message = "ses_sender_email must be an e-mail address (or empty for no SES)."
  }
}
