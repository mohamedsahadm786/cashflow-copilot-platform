# The single judge server (judge-server/README.md). Its own root and its own state key
# (judge-server/terraform.tfstate in the bootstrap's bucket): it shares nothing with
# infra/aws/envs/*, so neither side's `destroy` can touch the other.
terraform {
  required_version = "1.17.2"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.74.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "3.7.2"
    }
  }

  # Partial configuration from the git-ignored backend.hcl (judge-server/js.py writes it).
  backend "s3" {}
}
