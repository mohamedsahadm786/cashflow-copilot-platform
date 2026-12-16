provider "aws" {
  region = var.region

  default_tags {
    tags = {
      project = var.project
      env     = var.env
      owner   = "terraform"
      expires = var.expires_at
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

# Kept between sessions, created by infra/aws/bootstrap: found by name, never by account id.
data "aws_kms_alias" "data" {
  name = "alias/${var.project}-data"
}

data "aws_iam_policy" "boundary" {
  name = "${var.project}-workload-boundary"
}

data "aws_route53_zone" "this" {
  count        = var.domain_name == "" ? 0 : 1
  name         = var.domain_name
  private_zone = false
}

locals {
  name         = "${var.project}-${var.env}" # cluster name, resource prefix
  account_id   = data.aws_caller_identity.current.account_id
  partition    = data.aws_partition.current.partition
  data_key_arn = data.aws_kms_alias.data.target_key_arn
  boundary_arn = data.aws_iam_policy.boundary.arn
  zone_id      = var.domain_name == "" ? "" : data.aws_route53_zone.this[0].zone_id
  azs          = var.azs != null ? var.azs : ["${var.region}a", "${var.region}b"]

  # 10.0.0.0/16 (matches values-byoc.yaml's managed-service ranges):
  #   private  10.0.0.0/19, 10.0.32.0/19   nodes + pods (VPC CNI: pods take VPC addresses)
  #   public   10.0.96.0/24, 10.0.97.0/24   NAT gateway, internet-facing load balancers
  #   database 10.0.100.0/24, 10.0.101.0/24  RDS (no route to the internet at all)
  #   cache    10.0.102.0/24, 10.0.103.0/24  ElastiCache (no route to the internet at all)
  private_subnets  = [for i in [0, 1] : cidrsubnet(var.vpc_cidr, 3, i)]
  public_subnets   = [for i in [96, 97] : cidrsubnet(var.vpc_cidr, 8, i)]
  database_subnets = [for i in [100, 101] : cidrsubnet(var.vpc_cidr, 8, i)]
  cache_subnets    = [for i in [102, 103] : cidrsubnet(var.vpc_cidr, 8, i)]
}

# ------------------------------------------------------------------ network
module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "6.9.0"

  name = local.name
  cidr = var.vpc_cidr
  azs  = local.azs

  private_subnets     = local.private_subnets
  public_subnets      = local.public_subnets
  database_subnets    = local.database_subnets
  elasticache_subnets = local.cache_subnets

  create_database_subnet_group           = true
  create_database_subnet_route_table     = true
  create_database_internet_gateway_route = false
  create_database_nat_gateway_route      = false
  create_elasticache_subnet_group        = true
  create_elasticache_subnet_route_table  = true

  # Cost: one NAT gateway ($0.0528/h + $0.0528/GB) for both AZs in demo; one per AZ in
  # production (one_nat_gateway_per_az = true) so an AZ outage can't cut the other's egress.
  enable_nat_gateway     = true
  single_nat_gateway     = !var.one_nat_gateway_per_az
  one_nat_gateway_per_az = var.one_nat_gateway_per_az

  enable_dns_hostnames    = true
  enable_dns_support      = true
  map_public_ip_on_launch = false

  # The default security group of the VPC denies everything (nothing should use it).
  manage_default_security_group  = true
  default_security_group_ingress = []
  default_security_group_egress  = []

  enable_flow_log                                 = var.vpc_flow_logs
  flow_log_traffic_type                           = "REJECT"
  flow_log_max_aggregation_interval               = 600
  create_flow_log_cloudwatch_log_group            = var.vpc_flow_logs
  create_flow_log_cloudwatch_iam_role             = var.vpc_flow_logs
  flow_log_cloudwatch_log_group_name_prefix       = "/aws/vpc/${local.name}-"
  flow_log_cloudwatch_log_group_retention_in_days = var.log_retention_days
  flow_log_cloudwatch_log_group_kms_key_id        = local.data_key_arn
  vpc_flow_log_iam_role_name                      = "${local.name}-vpc-flow-log"
  vpc_flow_log_iam_role_use_name_prefix           = false
  vpc_flow_log_iam_policy_name                    = "${local.name}-vpc-flow-log"
  vpc_flow_log_iam_policy_use_name_prefix         = false
  vpc_flow_log_permissions_boundary               = local.boundary_arn

  public_subnet_tags = {
    "kubernetes.io/role/elb" = "1"
  }
  private_subnet_tags = {
    "kubernetes.io/role/internal-elb" = "1"
    "karpenter.sh/discovery"          = local.name
  }
}

# The S3 gateway endpoint is free and carries S3 traffic (our buckets AND ECR's image
# layers, which ECR serves from S3) off the NAT gateway's $0.0528/GB. Interface endpoints
# (ECR API, STS, ...) cost per hour per AZ, more than the few GB a demo session sends
# through NAT, so none are created (ADR-041).
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = module.vpc.private_route_table_ids

  tags = {
    Name = "${local.name}-s3"
  }
}
