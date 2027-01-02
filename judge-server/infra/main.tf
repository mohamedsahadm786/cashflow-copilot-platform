provider "aws" {
  region = var.region

  default_tags {
    tags = {
      project = var.project
      env     = "judge"
      owner   = "terraform"
      part    = "judge-server"
      expires = var.expires_at
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

data "aws_iam_policy" "boundary" {
  name = "${var.project}-workload-boundary"
}

# The bootstrap's data key: the same key the big setup uses, so the connections it sealed
# (Odoo, Gmail, Salesforce) open here too.
data "aws_kms_alias" "data" {
  name = "alias/${var.project}-data"
}

data "aws_ssm_parameter" "ubuntu_ami" {
  name = var.ubuntu_ami_parameter
}

locals {
  name         = "${var.project}-judge-server"
  account_id   = data.aws_caller_identity.current.account_id
  partition    = data.aws_partition.current.partition
  ecr_registry = "${local.account_id}.dkr.ecr.${var.region}.amazonaws.com"
  data_key_arn = data.aws_kms_alias.data.target_key_arn
}

# ------------------------------------------------------------------ network
#trivy:ignore:AVD-AWS-0178:exp:2027-06-30 one demo server reachable from CloudFront only: flow logs would cost more than they tell (as infra/aws/envs/judge)
resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name = local.name
  }
}

resource "aws_default_security_group" "this" {
  vpc_id = aws_vpc.this.id
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id

  tags = {
    Name = local.name
  }
}

resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.this.id
  cidr_block              = cidrsubnet(var.vpc_cidr, 2, 0)
  availability_zone       = "${var.region}a"
  map_public_ip_on_launch = false

  tags = {
    Name = "${local.name}-public"
  }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }

  tags = {
    Name = "${local.name}-public"
  }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

data "aws_ec2_managed_prefix_list" "cloudfront_origin_facing" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

# In: port 80 from CloudFront only. No SSH (administration: the agent, or SSM Session Manager).
resource "aws_security_group" "server" {
  name        = local.name
  description = "Judge server: HTTP 80 from CloudFront only; no SSH"
  vpc_id      = aws_vpc.this.id

  tags = {
    Name = local.name
  }
}

resource "aws_vpc_security_group_ingress_rule" "http_from_cloudfront" {
  security_group_id = aws_security_group.server.id
  description       = "HTTP from CloudFront, AWS-managed prefix list"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  prefix_list_id    = data.aws_ec2_managed_prefix_list.cloudfront_origin_facing.id
}

#trivy:ignore:AVD-AWS-0104:exp:2027-06-30 the server calls ECR, S3, KMS, OpenRouter, Google and Salesforce; no NAT or proxy to narrow it to
resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.server.id
  description       = "Outbound: AWS APIs, OS updates, the LLM provider, Gmail, Salesforce"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

# ------------------------------------------------------------------ the server
resource "aws_instance" "server" {
  ami                         = data.aws_ssm_parameter.ubuntu_ami.insecure_value
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.server.id]
  iam_instance_profile        = aws_iam_instance_profile.server.name
  associate_public_ip_address = true # until the Elastic IP takes over: first-boot downloads
  ebs_optimized               = true
  monitoring                  = false

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
    # 2 = one container hop: the backend containers use the server's role (S3, KMS) as the
    # pods use Pod Identity. The host firewall (host/firewall.sh) refuses every other container.
    http_put_response_hop_limit = 2
    instance_metadata_tags      = "disabled"
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gb
    encrypted             = true
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/cloud-init.yaml.tftpl", {
    agent_b64  = filebase64("${path.module}/../host/agent.py")
    ops_bucket = aws_s3_bucket.this["ops"].bucket
    region     = var.region
  })
  user_data_replace_on_change = false

  tags = {
    Name = local.name
  }

  lifecycle {
    # The data lives on this machine: a newer AMI or an edited boot script must never stop or
    # replace it. Changes reach a running server through the `deploy` verb.
    ignore_changes = [ami, user_data]
  }

  depends_on = [aws_route_table_association.public, aws_iam_role_policy.server]
}

resource "aws_eip" "server" {
  domain = "vpc"

  tags = {
    Name = local.name
  }
}

resource "aws_eip_association" "server" {
  instance_id   = aws_instance.server.id
  allocation_id = aws_eip.server.id
}
