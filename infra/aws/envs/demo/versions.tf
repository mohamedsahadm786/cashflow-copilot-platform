# The demo environment: created for one session, destroyed after it (ADR-041).
# Exact pins (TOOLS.md, 6.5). The EKS module's own providers (tls, time, cloudinit, null)
# are pinned by .terraform.lock.hcl (exact versions + hashes; CI: -lockfile=readonly).
terraform {
  required_version = "1.17.2"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.74.0"
    }
  }

  # Partial configuration from the git-ignored backend.hcl (`make aws-demo-up` writes it
  # from the bootstrap's outputs): bucket, key = "envs/demo/terraform.tfstate", region,
  # use_lockfile = true, encrypt = true, kms_key_id.
  backend "s3" {}
}
