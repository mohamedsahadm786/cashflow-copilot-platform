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
  description = "The one availability zone of the box."
  type        = string
  default     = "me-central-1a"
}

variable "vpc_cidr" {
  description = "A small VPC of its own (no NAT gateway: the box has a public address)."
  type        = string
  default     = "10.60.0.0/24"
}

variable "instance_type" {
  description = "Graviton, 2 vCPU / 4 GiB: k3s + the app (worker-agents off, as on the 8 GB laptop)."
  type        = string
  default     = "t4g.medium"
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
  description = "Canonical's public SSM parameter for Ubuntu 24.04 LTS arm64 (gp3). Read at the first apply; later AMI releases don't replace the box (security updates arrive through unattended-upgrades)."
  type        = string
  default     = "/aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id"
}

# k3s and the ECR credential provider, by checksum (copied from the releases' own
# checksum files on 10 Dec 2026).
variable "k3s_version" {
  description = "k3s release (the same Kubernetes as k3d and EKS: 1.37.2)."
  type        = string
  default     = "v1.37.2+k3s1"
}

variable "k3s_arm64_sha256" {
  description = "SHA-256 of k3s-arm64 (sha256sum-arm64.txt of the release)."
  type        = string
  default     = "a779ccf1e5e2e33a62f5a29c2f1c0bbf99431e100579d4c10f0aa0742a6aa84b"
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
  description = "SHA-256 of ecr-credential-provider-linux-arm64 (artifacts.k8s.io .sha256)."
  type        = string
  default     = "dd4748d167b0167cd4a66779dbbe4964e17a29a076aaa3d2b63cfc36ae84b52c"
}

variable "ecr_repositories" {
  description = "The bootstrap's repositories the box may pull from (read-only)."
  type        = list(string)
  default     = ["cashflow-backend", "cashflow-backend-embed", "cashflow-web", "cashflow-connect"]
}
