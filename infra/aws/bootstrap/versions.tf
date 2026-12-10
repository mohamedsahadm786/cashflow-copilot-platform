# Bootstrap: applied once per AWS account, kept between demo sessions (ADR-041).
# Exact pins (TOOLS.md, 6.5): Terraform 1.17.2, hashicorp/aws 6.74.0. The lock file
# (.terraform.lock.hcl) carries the provider's hashes for linux_amd64, windows_amd64 and
# darwin_arm64; CI runs `terraform init -lockfile=readonly`.
terraform {
  required_version = "1.17.2"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.74.0"
    }
  }

  # Partial configuration: the values come from the git-ignored backend.hcl that
  # `make aws-bootstrap` writes after the first apply (the state bucket is created by this
  # very root, so the first apply runs on local state and is then migrated: runbook section 3).
  backend "s3" {}
}
