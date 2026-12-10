# Consumed by the envs (data sources by name/alias) and by `make aws-*` (backend.hcl).
# No secret values: ARNs and names only. The outputs contain the account id; they are
# printed on the laptop and never committed.
output "region" {
  description = "The region everything lives in."
  value       = var.region
}

output "state_bucket" {
  description = "The Terraform state bucket (the envs' backend.hcl `bucket`)."
  value       = aws_s3_bucket.state.bucket
}

output "data_kms_key_arn" {
  description = "The data key (the app's KMS_KEY_ID in 6.6; the envs find it by alias)."
  value       = aws_kms_key.data.arn
}

output "data_kms_alias" {
  description = "The data key alias the envs look up."
  value       = aws_kms_alias.data.name
}

output "signing_kms_key_arn" {
  description = "The cosign signing key (asymmetric, ECC_NIST_P256)."
  value       = aws_kms_key.signing.arn
}

output "signing_key_ref" {
  description = "The cosign key reference (ADR-040 seam)."
  value       = "awskms:///${aws_kms_alias.signing.name}"
}

output "ecr_repository_urls" {
  description = "Image repositories by name."
  value       = { for k, r in aws_ecr_repository.this : k => r.repository_url }
}

output "ci_role_arns" {
  description = "Set as GitHub repository variables: AWS_PLAN_ROLE_ARN (plan), AWS_APPLY_ROLE_ARN, AWS_RELEASE_ROLE_ARN."
  value = {
    plan    = aws_iam_role.ci_plan.arn
    apply   = aws_iam_role.ci_apply.arn
    release = aws_iam_role.ci_release.arn
  }
}

output "workload_boundary_arn" {
  description = "The permissions boundary every env role must carry."
  value       = aws_iam_policy.workload_boundary.arn
}

output "route53_zone" {
  description = "The hosted zone (empty when domain_name is empty): delegate these name servers at the registrar once."
  value = var.domain_name == "" ? null : {
    zone_id      = aws_route53_zone.this[0].zone_id
    name_servers = aws_route53_zone.this[0].name_servers
  }
}
