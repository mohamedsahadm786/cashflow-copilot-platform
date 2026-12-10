# ------------------------------------------------------------------ ECR (kept between sessions)
# IMMUTABLE tags: a tag can never be re-pointed (the image policy pins digests anyway).
# cosign v3 stores signatures / SBOM / provenance as OCI 1.1 referrers, which ECR serves
# through its referrers API, so no mutable `sha256-<hex>` tag is needed (ADR-040).
# Basic scan on push (free); KMS encryption with the data key.
resource "aws_ecr_repository" "this" {
  for_each = toset(var.ecr_repositories)

  name                 = each.value
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = aws_kms_key.data.arn
  }
}

# Only TAGGED images are counted: an untagged rule would also match the untagged referrer
# manifests (signatures, attestations) and could expire a signature while its image stays.
resource "aws_ecr_lifecycle_policy" "this" {
  for_each   = aws_ecr_repository.this
  repository = each.value.name

  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the newest ${var.ecr_keep_tagged_images} tagged images"
      selection = {
        tagStatus      = "tagged"
        tagPatternList = ["*"]
        countType      = "imageCountMoreThan"
        countNumber    = var.ecr_keep_tagged_images
      }
      action = { type = "expire" }
    }]
  })
}

# ------------------------------------------------------------------ AWS Budgets (free to monitor)
# GROSS cost: credits and refunds are excluded, so the alerts fire on real usage while the
# $200 promotional credit is paying (with credits included, the budget would read ~$0).
resource "aws_budgets_budget" "monthly" {
  name         = "${var.project}-monthly"
  budget_type  = "COST"
  limit_amount = format("%.2f", var.budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_types {
    include_credit  = false
    include_refund  = false
    include_support = true
    include_tax     = true
  }

  dynamic "notification" {
    for_each = toset([for t in var.budget_alert_thresholds_usd : tostring(t)])
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = tonumber(notification.value)
      threshold_type             = "ABSOLUTE_VALUE"
      notification_type          = "ACTUAL"
      subscriber_email_addresses = var.budget_alert_emails
    }
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = var.budget_alert_emails
  }
}

# ------------------------------------------------------------------ Route 53 (optional, kept)
# A hosted zone is $0.50 / month; creating it per session would change its NS records each
# time (a new delegation at the registrar), so it lives here.
resource "aws_route53_zone" "this" {
  count = var.domain_name == "" ? 0 : 1

  name          = var.domain_name
  comment       = "${var.project}: demo + judge records (ExternalDNS, cert-manager DNS-01)"
  force_destroy = false
}
