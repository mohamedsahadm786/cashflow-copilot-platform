# tflint for every root and module under infra/aws (6.5, ADR-041). Run by `make tf-check`
# and CI's terraform job: `tflint --recursive --config <this file>`.
# The AWS ruleset is pre-installed by scripts/infra_tools.py from its release (SHA-256
# checked) into TFLINT_PLUGIN_DIR, so `tflint --init` never downloads anything.
config {
  call_module_type = "local"
}

plugin "terraform" {
  enabled = true
  preset  = "all"
}

plugin "aws" {
  enabled = true
  version = "0.50.0"
  source  = "github.com/terraform-linters/tflint-ruleset-aws"
}

# Our module files hold variables, resources and outputs together on purpose (one small
# file per module); the rule asks for variables.tf / outputs.tf splits.
rule "terraform_standard_module_structure" {
  enabled = false
}
