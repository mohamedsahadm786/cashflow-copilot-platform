variable "region" {
  description = "The AWS region (UAE). me-central-1 is an opt-in region: enable it in the account first (runbook section 2)."
  type        = string
  default     = "me-central-1"
}

variable "project" {
  description = "Project tag and name prefix."
  type        = string
  default     = "cashflow"
}

variable "github_repository" {
  description = "owner/name of the GitHub repository whose workflows may assume the CI roles. Set in the git-ignored terraform.tfvars, never committed."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repository))
    error_message = "github_repository must look like owner/name."
  }
}

variable "github_apply_environment" {
  description = "The GitHub environment (required reviewers, deployment branch main only) a job must run in to assume the apply role."
  type        = string
  default     = "aws-apply"
}

variable "budget_alert_emails" {
  description = "Addresses that receive the AWS Budgets alerts. Personal data: set in the git-ignored terraform.tfvars only."
  type        = list(string)
  sensitive   = true

  validation {
    condition     = length(var.budget_alert_emails) > 0 && alltrue([for e in var.budget_alert_emails : can(regex("^[^@ ]+@[^@ ]+\\.[^@ ]+$", e))])
    error_message = "budget_alert_emails needs at least one valid e-mail address."
  }
}

variable "budget_limit_usd" {
  description = "Monthly budget (USD, gross of credits). Alerts fire at each of budget_alert_thresholds_usd."
  type        = number
  default     = 150
}

variable "budget_alert_thresholds_usd" {
  description = "Absolute monthly spend (USD, actual, gross of credits) at which an alert e-mail goes out."
  type        = list(number)
  default     = [10, 50, 150]
}

variable "ecr_repositories" {
  description = "The image repositories (ADR-036 / ADR-040: the four images CI builds, signs and attests)."
  type        = list(string)
  default     = ["cashflow-backend", "cashflow-backend-embed", "cashflow-web", "cashflow-connect"]
}

variable "ecr_keep_tagged_images" {
  description = "Per repository, the newest N tagged images are kept; older ones expire (their signatures and attestations go with them)."
  type        = number
  default     = 15
}

variable "domain_name" {
  description = "Optional: a domain the project controls (e.g. demo.example.com). A Route 53 public hosted zone is created for it and kept between sessions (its NS records are delegated once at the registrar). Empty = no zone."
  type        = string
  default     = ""
}
