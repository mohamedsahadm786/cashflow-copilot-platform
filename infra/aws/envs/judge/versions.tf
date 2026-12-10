# The judge box: the always-on competition demo, separate state, created only when the
# user approves (ADR-041). Exact pins as everywhere (TOOLS.md, 6.5).
terraform {
  required_version = "1.17.2"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.74.0"
    }
  }

  # Partial configuration from the git-ignored backend.hcl (`make aws-judge-up` writes it):
  # key = "envs/judge/terraform.tfstate".
  backend "s3" {}
}
