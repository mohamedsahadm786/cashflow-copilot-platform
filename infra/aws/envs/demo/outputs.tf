# What 6.6 (Argo CD values, External Secrets stores, Karpenter's EC2NodeClass) needs.
# Names, endpoints and ARNs only: no secret value is an output (the passwords exist only in
# Secrets Manager; these are their ARNs).
output "region" {
  description = "The region."
  value       = var.region
}

output "cluster_name" {
  description = "EKS cluster name."
  value       = module.eks.cluster_name
}

output "cluster_endpoint" {
  description = "EKS API endpoint (public part restricted to api_allowed_cidrs)."
  value       = module.eks.cluster_endpoint
}

output "kubeconfig_command" {
  description = "How to get a kubeconfig for the session."
  value       = "aws eks update-kubeconfig --region ${var.region} --name ${module.eks.cluster_name} --alias ${module.eks.cluster_name}"
}

output "vpc_id" {
  description = "The VPC."
  value       = module.vpc.vpc_id
}

output "private_subnet_ids" {
  description = "Node and pod subnets."
  value       = module.vpc.private_subnets
}

output "node_security_group_id" {
  description = "The nodes security group (Karpenter discovers it by tag)."
  value       = module.eks.node_security_group_id
}

output "addon_versions" {
  description = "The add-on versions this plan uses (copy the resolved defaults into var.addon_versions to pin them)."
  value       = local.addon_versions
}

output "karpenter" {
  description = "What the Karpenter chart and EC2NodeClass need (6.6)."
  value = {
    controller_role_arn = module.karpenter.iam_role_arn
    node_role_name      = module.karpenter.node_iam_role_name
    interruption_queue  = module.karpenter.queue_name
    discovery_tag       = local.name
    instance_types      = var.karpenter_instance_types # the NodePool requirement (arch amd64)
  }
}

output "pod_identity_role_arns" {
  description = "Role per workload (associations already exist; no service-account annotation needed)."
  value = {
    app              = module.role_app.role_arn
    external_secrets = module.role_external_secrets.role_arn
    lb_controller    = module.role_lb_controller.role_arn
    ebs_csi          = module.role_ebs_csi.role_arn
    external_dns     = try(module.role_external_dns[0].role_arn, null)
    cert_manager     = try(module.role_cert_manager[0].role_arn, null)
    karpenter        = module.karpenter.iam_role_arn
  }
}

output "database" {
  description = "RDS endpoint and the ARNs of its secrets (no values)."
  value = {
    address           = aws_db_instance.pg.address
    port              = aws_db_instance.pg.port
    name              = aws_db_instance.pg.db_name
    master_secret_arn = aws_db_instance.pg.master_user_secret[0].secret_arn
    role_secret_arns  = { for k, s in aws_secretsmanager_secret.db : k => s.arn }
  }
}

output "cache" {
  description = "Valkey endpoint (TLS) and the ARN of its AUTH secret."
  value = {
    primary_endpoint = aws_elasticache_replication_group.cache.primary_endpoint_address
    port             = aws_elasticache_replication_group.cache.port
    tls              = true
    auth_secret_arn  = aws_secretsmanager_secret.cache_auth.arn
  }
}

output "buckets" {
  description = "S3 bucket names."
  value       = { for k, b in aws_s3_bucket.this : k => b.bucket }
}

output "operator_secret_arns" {
  description = "Secrets the operator fills from the laptop in 6.6."
  value       = { for k, s in aws_secretsmanager_secret.operator : k => s.arn }
}

output "odoo_admin_secret_arn" {
  description = "Odoo's admin login (Secrets Manager; read the password in the console to sign in)."
  value       = aws_secretsmanager_secret.odoo_admin.arn
}

output "kms_key_id" {
  description = "The app's KMS_KEY_ID (6.6)."
  value       = local.data_key_arn
}

# ------------------------------------------------------------------ 6.6: the app
output "app_url" {
  description = "The app's public origin (CloudFront; a domain later adds an alternate name)."
  value       = local.has_domain ? "https://${var.app_domain_aliases[0]}" : "https://${aws_cloudfront_distribution.app.domain_name}"
}

output "odoo_url" {
  description = "The in-cluster Odoo 19's UI (its own CloudFront distribution, 6.6 amendment)."
  value       = "https://${aws_cloudfront_distribution.odoo.domain_name}"
}

output "cloudfront_distribution_id" {
  description = "The distribution (cache invalidations, the alternate-domain step)."
  value       = aws_cloudfront_distribution.app.id
}

# Everything the GitOps side needs about THIS session's infrastructure, in one map: the
# aws-apply `up` job writes it into the eks-demo root Application (helm valuesObject `infra`),
# so Git holds no account id, endpoint or ARN (the repository is public). Names, endpoints and
# ARNs only: no secret value.
output "gitops_values" {
  description = "The eks-demo root Application's `infra` values (deploy/argocd/envs/eks-demo)."
  value = {
    region             = var.region
    clusterName        = module.eks.cluster_name
    vpcId              = module.vpc.vpc_id
    vpcCidr            = var.vpc_cidr
    privateSubnetCidrs = local.private_subnets
    databaseCidrs      = local.database_subnets
    cacheCidrs         = local.cache_subnets
    appUrl             = local.has_domain ? "https://${var.app_domain_aliases[0]}" : "https://${aws_cloudfront_distribution.app.domain_name}"
    ecrRegistry        = "${local.account_id}.dkr.ecr.${var.region}.amazonaws.com"
    kmsKeyArn          = local.data_key_arn
    documentsBucket    = aws_s3_bucket.this["documents"].bucket
    dbHost             = aws_db_instance.pg.address
    dbMasterSecretArn  = aws_db_instance.pg.master_user_secret[0].secret_arn
    cacheHost          = aws_elasticache_replication_group.cache.primary_endpoint_address
    secretsPrefix      = "${var.project}/${var.env}"
    targetGroups       = { for k, tg in aws_lb_target_group.app : k => tg.arn }
    odooUrl            = "https://${aws_cloudfront_distribution.odoo.domain_name}"
    # 6.6c: the invitation sender ("" = SES off: the app shows invitation links to copy).
    sesSender = var.ses_sender_email
  }
}
