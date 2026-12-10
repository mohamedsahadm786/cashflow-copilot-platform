output "instance_id" {
  description = "For SSM: aws ssm start-session --target <id>."
  value       = aws_instance.judge.id
}

output "public_ip" {
  description = "The Elastic IP (stable across stop/start)."
  value       = aws_eip.judge.public_ip
}

output "url" {
  description = "Where the judges go (TLS comes with the app install, 6.6)."
  value       = var.domain_name == "" ? "http://${aws_eip.judge.public_ip}" : "https://${var.hostname}.${var.domain_name}"
}
