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

data "aws_iam_policy" "boundary" {
  name = "${var.project}-workload-boundary"
}

data "aws_route53_zone" "this" {
  count        = var.domain_name == "" ? 0 : 1
  name         = var.domain_name
  private_zone = false
}

data "aws_ssm_parameter" "ubuntu_ami" {
  name = var.ubuntu_ami_parameter
}

locals {
  name         = "${var.project}-${var.env}"
  account_id   = data.aws_caller_identity.current.account_id
  partition    = data.aws_partition.current.partition
  ecr_registry = "${local.account_id}.dkr.ecr.${var.region}.amazonaws.com"
  az           = var.az != null ? var.az : "${var.region}a"
  burstable    = startswith(var.instance_type, "t")
  public_ip    = var.use_elastic_ip ? aws_eip.judge[0].public_ip : aws_instance.judge.public_ip
}

# ------------------------------------------------------------------ network (own, small, no NAT)
#trivy:ignore:AVD-AWS-0178:exp:2027-06-30 one public box with 80/443 open: REJECT logs would be months of internet scanners at CloudWatch prices (ADR-041: what is not production-grade)
resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name = local.name
  }
}

# Nothing may use the VPC's default security group.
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
  availability_zone       = local.az
  map_public_ip_on_launch = false # the instance asks for its address explicitly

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

# ------------------------------------------------------------------ security group
# 80/443 from the internet (the judges); NO port 22: administration is SSM Session Manager
# (the agent dials out to AWS; nothing listens for it).
resource "aws_security_group" "judge" {
  name        = local.name
  description = "Judge demo: HTTP/HTTPS in; no SSH (SSM Session Manager)"
  vpc_id      = aws_vpc.this.id

  tags = {
    Name = local.name
  }
}

#trivy:ignore:AVD-AWS-0107:exp:2027-06-30 a public web demo: 80/443 are open to the judges on the internet by design
resource "aws_vpc_security_group_ingress_rule" "http" {
  for_each = { for pair in setproduct(var.http_ingress_cidrs, [80, 443]) : "${pair[0]}-${pair[1]}" => pair }

  security_group_id = aws_security_group.judge.id
  description       = "HTTP(S) to Traefik (k3s); 80 only redirects / serves ACME HTTP-01"
  ip_protocol       = "tcp"
  from_port         = each.value[1]
  to_port           = each.value[1]
  cidr_ipv4         = each.value[0]
}

#trivy:ignore:AVD-AWS-0104:exp:2027-06-30 the box pulls OS updates, k3s, images from ECR and talks to SSM and LLM APIs; no NAT or proxy to narrow it to
resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.judge.id
  description       = "Outbound: OS updates, ECR, SSM, LLM providers"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

# ------------------------------------------------------------------ instance role
data "aws_iam_policy_document" "ec2_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "ecr_pull" {
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid     = "PullOurImages"
    actions = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [
      for r in var.ecr_repositories : "arn:${local.partition}:ecr:${var.region}:${local.account_id}:repository/${r}"
    ]
  }
}

resource "aws_iam_role" "judge" {
  name                 = "${local.name}-instance"
  description          = "Judge box: SSM Session Manager + read-only pulls from our ECR repositories"
  assume_role_policy   = data.aws_iam_policy_document.ec2_trust.json
  permissions_boundary = data.aws_iam_policy.boundary.arn
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.judge.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "ecr_pull" {
  name   = "ecr-pull"
  role   = aws_iam_role.judge.id
  policy = data.aws_iam_policy_document.ecr_pull.json
}

resource "aws_iam_instance_profile" "judge" {
  name = "${local.name}-instance"
  role = aws_iam_role.judge.name
}

# ------------------------------------------------------------------ the box
resource "aws_instance" "judge" {
  ami                    = data.aws_ssm_parameter.ubuntu_ami.insecure_value
  instance_type          = var.instance_type
  subnet_id              = aws_subnet.public.id
  vpc_security_group_ids = [aws_security_group.judge.id]
  iam_instance_profile   = aws_iam_instance_profile.judge.name
  # Without an Elastic IP the instance takes an auto-assigned public IPv4 (same $0.005/h;
  # a new address after a stop / start).
  associate_public_ip_address = !var.use_elastic_ip
  ebs_optimized               = true
  monitoring                  = false # detailed monitoring is billed; basic 5-minute metrics are free

  # Burstable (t3 / t4g) types only: "standard" = out of CPU credits it slows down instead
  # of billing surplus credits. The *-flex types are not burstable (no credits to bill).
  dynamic "credit_specification" {
    for_each = local.burstable ? [1] : []
    content {
      cpu_credits = "standard"
    }
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1          # containers can't reach the instance role
    instance_metadata_tags      = "disabled"
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gb
    encrypted             = true
    delete_on_termination = true
  }

  user_data_replace_on_change = true
  user_data = templatefile("${path.module}/cloud-init.yaml.tftpl", {
    k3s_version         = var.k3s_version
    k3s_version_url     = replace(var.k3s_version, "+", "%2B")
    k3s_sha256          = var.k3s_amd64_sha256
    k3s_install_sha256  = var.k3s_install_sha256
    ecr_provider_ver    = var.ecr_credential_provider_version
    ecr_provider_sha256 = var.ecr_credential_provider_sha256
    ecr_registry        = local.ecr_registry
    tls_san             = var.domain_name == "" ? "" : "${var.hostname}.${var.domain_name}"
  })

  tags = {
    Name = local.name
  }

  lifecycle {
    # A newer Ubuntu AMI must not replace a running demo; the OS patches itself.
    ignore_changes = [ami]
  }
}

resource "aws_eip" "judge" {
  count  = var.use_elastic_ip ? 1 : 0
  domain = "vpc"

  tags = {
    Name = local.name
  }
}

resource "aws_eip_association" "judge" {
  count         = var.use_elastic_ip ? 1 : 0
  instance_id   = aws_instance.judge.id
  allocation_id = aws_eip.judge[0].id
}

resource "aws_route53_record" "judge" {
  count = var.domain_name == "" ? 0 : 1

  zone_id = data.aws_route53_zone.this[0].zone_id
  name    = "${var.hostname}.${var.domain_name}"
  type    = "A"
  ttl     = 300
  records = [local.public_ip]
}
