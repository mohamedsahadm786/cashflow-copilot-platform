output "app_url" {
  description = "The app's new public address (the demo page points here after the switch)."
  value       = "https://${aws_cloudfront_distribution.this["app"].domain_name}"
}

output "odoo_url" {
  description = "Odoo's new public address."
  value       = "https://${aws_cloudfront_distribution.this["odoo"].domain_name}"
}

output "instance_id" {
  description = "For SSM Session Manager (EC2 console -> Connect) if the agent does not answer."
  value       = aws_instance.server.id
}

output "site" {
  description = "What js.py puts into the bundle (addresses and names, no secret)."
  value = {
    region           = var.region
    ecr_registry     = local.ecr_registry
    kms_key_arn      = local.data_key_arn
    documents_bucket = aws_s3_bucket.this["documents"].bucket
    ops_bucket       = aws_s3_bucket.this["ops"].bucket
    secret_name      = aws_secretsmanager_secret.env.name
    app_host         = aws_cloudfront_distribution.this["app"].domain_name
    odoo_host        = aws_cloudfront_distribution.this["odoo"].domain_name
  }
}

output "origin_secret" {
  description = "The header value the proxy checks (js.py puts it into the server's secret)."
  value       = random_password.origin.result
  sensitive   = true
}
