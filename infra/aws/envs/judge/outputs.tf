output "instance_id" {
  description = "For SSM: aws ssm start-session --target <id>."
  value       = aws_instance.judge.id
}

output "public_ip" {
  description = "The public IPv4: the Elastic IP (use_elastic_ip) or the instance's own (changes after a stop / start)."
  value       = local.public_ip
}

output "url" {
  description = "Where the judges go (TLS comes with the app install, 6.6)."
  value       = var.domain_name == "" ? "http://${local.public_ip}" : "https://${var.hostname}.${var.domain_name}"
}
