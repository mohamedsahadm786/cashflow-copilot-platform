variable "region" {
  description = "AWS Region (the account's home Region)."
  type        = string
  default     = "eu-north-1"
}

variable "project" {
  description = "Project tag and name prefix (the apply role may only make <project>-* roles and buckets)."
  type        = string
  default     = "cashflow"
}

variable "expires_at" {
  description = "The `expires` tag: the day after the results (UTC). Only a label: nothing deletes the server by itself."
  type        = string
  default     = "2027-01-30T00:00Z"
}

variable "vpc_cidr" {
  description = "A small VPC of its own (no NAT gateway: the server has a public address for its outbound traffic)."
  type        = string
  default     = "10.61.0.0/24"
}

variable "instance_type" {
  description = "2 vCPU / 8 GiB, x86_64: the largest type the account's Free plan allows."
  type        = string
  default     = "m7i-flex.large"

  validation {
    condition     = contains(["m7i-flex.large"], var.instance_type)
    error_message = "Only m7i-flex.large has the 8 GiB the server needs and is allowed on the Free plan."
  }
}

variable "root_volume_gb" {
  description = "Encrypted gp3 root volume: images ~8 GB, embedding model ~2.3 GB, swap 4 GB, data, backups in progress."
  type        = number
  default     = 40
}

variable "ubuntu_ami_parameter" {
  description = "Canonical's public SSM parameter for Ubuntu 24.04 LTS amd64 (gp3). Read at the first apply only."
  type        = string
  default     = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

variable "ecr_repositories" {
  description = "The bootstrap's repositories the server may pull from (read-only)."
  type        = list(string)
  default     = ["cashflow-backend", "cashflow-backend-embed", "cashflow-web"]
}

variable "origin_mode" {
  description = <<-EOT
    How CloudFront reaches the server.
      vpc     a CloudFront VPC origin: a private network path. AWS documents it for an instance
              in a PRIVATE subnet; ours is in a public one (a private one needs a NAT gateway,
              ~$34 a month more), so this mode is unproven until the first apply.
      public  the fallback: CloudFront calls the server's public DNS name over HTTP.
    In both modes port 80 is open to CloudFront's own address list only, and the proxy refuses
    every request without the secret header that only our two distributions add.
  EOT
  type        = string
  default     = "vpc"

  validation {
    condition     = contains(["vpc", "public"], var.origin_mode)
    error_message = "origin_mode must be vpc or public."
  }
}

variable "backup_retention_days" {
  description = "Backups and data copies in the ops bucket are deleted after this many days."
  type        = number
  default     = 14
}
