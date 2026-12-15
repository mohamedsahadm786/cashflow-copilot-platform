variable "region" {
  description = "AWS Region: eu-north-1 for the project's own Free plan account (synthetic data only); me-central-1 for a UAE account."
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
  default     = "judge"
}

variable "expires_at" {
  description = "The `expires` tag: the end of the judging period (UTC, YYYY-MM-DDTHH:MMZ). `make aws-cost-check` flags the box after it."
  type        = string
  default     = "2027-05-06T23:59Z"

  validation {
    condition     = can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z$", var.expires_at))
    error_message = "expires_at must look like 2027-05-06T23:59Z."
  }
}

variable "az" {
  description = "The one availability zone of the box (null = <region>a)."
  type        = string
  default     = null
}

variable "vpc_cidr" {
  description = "A small VPC of its own (no NAT gateway: the box has a public address)."
  type        = string
  default     = "10.60.0.0/24"
}

variable "instance_type" {
  description = <<-EOT
    x86_64 (our images are linux/amd64). m7i-flex.large (2 vCPU / 8 GiB), chosen by measurement:
    the k3d core stack used 2,944 Mi (CI job helm, 6.2a) + Argo CD ~0.5 GiB + Kyverno ~0.2 GiB
    = ~3.6 GiB before the OS and k3s itself; c7i-flex.large's 4 GiB leaves no headroom (and no
    room for worker-agents' 2.7 GB embedding model). Must be in allowed_instance_types.
  EOT
  type        = string
  default     = "m7i-flex.large"

  validation {
    condition     = contains(var.allowed_instance_types, var.instance_type)
    error_message = "instance_type must be in allowed_instance_types (the account's plan refuses other types)."
  }
}

variable "allowed_instance_types" {
  description = "The EC2 types this account may launch (the Free plan's six, 15 Dec 2026)."
  type        = list(string)
  default     = ["t3.micro", "t3.small", "t4g.micro", "t4g.small", "c7i-flex.large", "m7i-flex.large"]
}

variable "use_elastic_ip" {
  description = "true (default) = a fixed Elastic IP (survives stop / start; $0.005/h like any public IPv4). false = the fallback when the account's Elastic IP quota (5 per Region by default) is used up: the instance's own public IPv4 (same price, but a new address after every stop / start: re-run the apply to update the DNS record)."
  type        = bool
  default     = true
}

variable "root_volume_gb" {
  description = "Encrypted gp3 root volume."
  type        = number
  default     = 30
}

variable "http_ingress_cidrs" {
  description = "Who may reach 80/443. The judges are on the internet: 0.0.0.0/0 by default."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "domain_name" {
  description = "The bootstrap's Route 53 zone; empty = no DNS record (use the Elastic IP)."
  type        = string
  default     = ""
}

variable "hostname" {
  description = "The record created in domain_name (judge.<domain>)."
  type        = string
  default     = "judge"
}

variable "ubuntu_ami_parameter" {
  description = "Canonical's public SSM parameter for Ubuntu 24.04 LTS amd64 (gp3). Read at the first apply; later AMI releases don't replace the box (security updates arrive through unattended-upgrades)."
  type        = string
  default     = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

# k3s and the ECR credential provider, by checksum (copied from the releases' own
# checksum files on 10 Dec 2026).
variable "k3s_version" {
  description = "k3s release (the same Kubernetes as k3d and EKS: 1.37.2)."
  type        = string
  default     = "v1.37.2+k3s1"
}

variable "k3s_amd64_sha256" {
  description = "SHA-256 of the amd64 binary `k3s` (sha256sum-amd64.txt of the release)."
  type        = string
  default     = "265b3ee6a3198ef14033c63ef46cbb32370d83795199fb6d1b01f21575eddbda"
}

variable "k3s_install_sha256" {
  description = "SHA-256 of install.sh at the release tag (raw.githubusercontent.com/k3s-io/k3s/<tag>/install.sh)."
  type        = string
  default     = "ed01f89fd977bf20ac1516bbebf8370bf3ddbaa55dac8aba610956a4c78cc00b"
}

variable "ecr_credential_provider_version" {
  description = "kubernetes/cloud-provider-aws release of ecr-credential-provider (kubelet plugin: pulls from ECR with the instance role)."
  type        = string
  default     = "v1.37.0"
}

variable "ecr_credential_provider_sha256" {
  description = "SHA-256 of ecr-credential-provider-linux-amd64 (artifacts.k8s.io .sha256)."
  type        = string
  default     = "842e0fd8159f5ed8df2f38e6521e1e4f0a1ee80cf1e1ac119bbf20bf9c20681c"
}

variable "ecr_repositories" {
  description = "The bootstrap's repositories the box may pull from (read-only)."
  type        = list(string)
  default     = ["cashflow-backend", "cashflow-backend-embed", "cashflow-web", "cashflow-connect"]
}
