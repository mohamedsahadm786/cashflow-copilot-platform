# The public entrance without a domain (6.6, ADR-042):
#
#   browser --HTTPS--> CloudFront (https://<id>.cloudfront.net, AWS's own certificate)
#           --HTTP, inside the VPC--> CloudFront VPC origin (a CloudFront-managed ENI in our
#           private subnets) --> internal ALB (private subnets, :80) --> pods (target type ip)
#
# Terraform owns the ALB, its target groups and the distribution, so `terraform destroy`
# removes them (nothing for a controller to leave behind). The AWS Load Balancer Controller
# only REGISTERS pods into the two target groups, through TargetGroupBinding objects the app
# chart renders (deploy/helm/cashflow, eks.targetGroupBindings).
#
# Adding a domain later (no rebuild): an ACM certificate in us-east-1 + `app_domain_aliases`
# and `app_certificate_arn` below, then a DNS record (CNAME / Route 53 alias) to the
# distribution (runbook docs/runbooks/aws.md section 12).

locals {
  # CloudFront managed policies (IDs are global and fixed; AWS Developer Guide,
  # using-managed-cache-policies.html / using-managed-origin-request-policies.html).
  cache_policy_disabled  = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad" # Managed-CachingDisabled
  cache_policy_optimized = "658327ea-f89d-4fab-a63d-7e88639e58f6" # Managed-CachingOptimized
  # Managed-AllViewer: every viewer header (Authorization, cookies, query strings) INCLUDING
  # Host, so the app sees the public host name (an absolute redirect, e.g. FastAPI's
  # trailing-slash one, points at https://<id>.cloudfront.net, not at the internal ALB). The
  # ALB has no host-based rule, so any Host is fine for it. (AllViewerExceptHostHeader,
  # b689b0a8-..., is for origins that need their own Host, e.g. API Gateway: not ours.)
  origin_request_all_viewer = "216adef6-5c7f-47e4-b989-5492eafa07d3"
  app_origin_id             = "app-alb"
  has_domain                = length(var.app_domain_aliases) > 0
  # The pods behind the ALB, by target group: web 8080, mcp 8001, and (6.6 amendment) the
  # in-cluster Odoo 19 on 8069 (its own CloudFront distribution, routed by Host below).
  alb_targets = { web = 8080, mcp = 8001, odoo = 8069 }
}

# ------------------------------------------------------------------ the internal ALB
data "aws_ec2_managed_prefix_list" "cloudfront_origin_facing" {
  # CloudFront's origin-facing addresses (IPv4): the VPC origin's traffic comes from them.
  # AWS: "For an IPv4 VPC origin, use only com.amazonaws.global.cloudfront.origin-facing"
  # (private-content-vpc-origins.html, option 1; it counts as ~55 rules of the group's 60).
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

resource "aws_security_group" "alb" {
  name        = "${local.name}-alb"
  description = "Internal ALB: HTTP 80 from the CloudFront VPC origin only; to the app pods only"
  vpc_id      = module.vpc.vpc_id

  tags = {
    Name = "${local.name}-alb"
  }
}

resource "aws_vpc_security_group_ingress_rule" "alb_from_cloudfront" {
  security_group_id = aws_security_group.alb.id
  description       = "HTTP from CloudFront (VPC origin), managed prefix list"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  prefix_list_id    = data.aws_ec2_managed_prefix_list.cloudfront_origin_facing.id
}

resource "aws_vpc_security_group_egress_rule" "alb_to_pods" {
  for_each = local.alb_targets

  security_group_id            = aws_security_group.alb.id
  description                  = "To the ${each.key} pods (VPC CNI: pods use the node security group)"
  ip_protocol                  = "tcp"
  from_port                    = each.value
  to_port                      = each.value
  referenced_security_group_id = module.eks.node_security_group_id
}

resource "aws_vpc_security_group_ingress_rule" "pods_from_alb" {
  for_each = local.alb_targets

  security_group_id            = module.eks.node_security_group_id
  description                  = "ALB to the ${each.key} pods (traffic + health checks)"
  ip_protocol                  = "tcp"
  from_port                    = each.value
  to_port                      = each.value
  referenced_security_group_id = aws_security_group.alb.id
}

# Internal on purpose: only the CloudFront VPC origin reaches it.
resource "aws_lb" "app" {
  name               = "${local.name}-app" # <= 32 characters (ALB name limit)
  internal           = true
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb.id]
  subnets            = module.vpc.private_subnets
  ip_address_type    = "ipv4"

  drop_invalid_header_fields = true
  # Keep CloudFront's X-Forwarded-For as it came (the viewer's address first, as CloudFront
  # wrote it) instead of appending CloudFront's edge address: the api's uvicorn trusts the
  # VPC hops (FORWARDED_ALLOW_IPS) and so finds the real client for rate limits.
  xff_header_processing_mode = "preserve"
  idle_timeout               = 60
  enable_deletion_protection = false # destroyed at the end of every session
  enable_http2               = true
  desync_mitigation_mode     = "defensive"

  tags = {
    Name = "${local.name}-app"
  }
}

resource "aws_lb_target_group" "app" {
  for_each = {
    web  = { port = 8080, health = "/healthz" }
    mcp  = { port = 8001, health = "/healthz" }
    odoo = { port = 8069, health = "/web/health" } # Odoo's own health route (no database needed)
  }

  name                 = "${local.name}-${each.key}" # <= 32 characters
  port                 = each.value.port
  protocol             = "HTTP"
  protocol_version     = "HTTP1"
  target_type          = "ip" # pods (VPC CNI), registered by the LB controller's TargetGroupBinding
  vpc_id               = module.vpc.vpc_id
  deregistration_delay = 20 # < the pods' preStop sleep + graceful stop

  health_check {
    path                = each.value.health
    protocol            = "HTTP"
    matcher             = "200"
    interval            = 10
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }

  tags = {
    Name = "${local.name}-${each.key}"
  }
}

# AVD-AWS-0054: plain HTTP between CloudFront's VPC origin and the ALB, inside our VPC
#   (TLS ends at CloudFront with AWS's *.cloudfront.net certificate; without a domain no
#   certificate for the ALB can exist). With a domain: an ACM certificate on an HTTPS
#   listener and origin_protocol_policy https-only (runbook section 12).
#trivy:ignore:AVD-AWS-0054:exp:2027-06-30
resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.app.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app["web"].arn
  }
}

# / -> web (the React app; nginx proxies /api/, /webhooks/, /.well-known/ to the api), the
# MCP endpoint and its RFC 9728 metadata -> mcp: the same split as the chart's Ingress.
resource "aws_lb_listener_rule" "mcp" {
  listener_arn = aws_lb_listener.http.arn
  priority     = 10

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app["mcp"].arn
  }

  condition {
    path_pattern {
      values = ["/mcp", "/mcp/*", "/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/*"]
    }
  }
}

# 6.6 amendment: Odoo's UI shares the ALB and its listener. Its CloudFront distribution
# forwards the viewer's Host (AllViewer), i.e. its own *.cloudfront.net name, so a host rule
# (checked before the path rules) sends every request for that name to Odoo; the app's
# distribution carries another Host and never reaches Odoo. No second port, VPC origin or
# security group rule from CloudFront is needed (one VPC origin may serve up to 50
# distributions: CloudFront quotas, "Distributions associated with the same VPC origin").
resource "aws_lb_listener_rule" "odoo" {
  listener_arn = aws_lb_listener.http.arn
  priority     = 5

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app["odoo"].arn
  }

  condition {
    host_header {
      values = [aws_cloudfront_distribution.odoo.domain_name]
    }
  }
}

# ------------------------------------------------------------------ CloudFront
resource "aws_cloudfront_vpc_origin" "app" {
  vpc_origin_endpoint_config {
    name                   = "${local.name}-app"
    arn                    = aws_lb.app.arn
    http_port              = 80
    https_port             = 443 # required by the API even for http-only (provider issue #41980)
    origin_protocol_policy = "http-only"

    origin_ssl_protocols {
      items    = ["TLSv1.2"]
      quantity = 1
    }
  }

  # VPC origins are created / deleted slowly (CloudFront makes an ENI in our subnets).
  timeouts {
    create = "30m"
    update = "30m"
    delete = "30m"
  }
}

# AVD-AWS-0010: no CloudFront access logs in demo (standard logging needs an ACL-enabled
#   bucket, which the account-wide public-access guard forbids); the ALB-side and app logs
#   record every request. Production: logs to a dedicated bucket (runbook section 12).
# AVD-AWS-0011: no WAF web ACL in demo ($5/month + per rule; the app rate-limits itself,
#   BLUEPRINT 17). Production: AWS WAF with the managed common rule set.
# The default certificate keeps AWS's minimum viewer TLS; a domain + ACM certificate sets
# TLSv1.2_2021 (viewer_certificate below).
#trivy:ignore:AVD-AWS-0010:exp:2027-06-30
#trivy:ignore:AVD-AWS-0011:exp:2027-06-30
resource "aws_cloudfront_distribution" "app" {
  enabled         = true
  comment         = "${local.name}: the app (VPC origin -> internal ALB)"
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = var.cloudfront_price_class
  aliases         = var.app_domain_aliases

  origin {
    origin_id   = local.app_origin_id
    domain_name = aws_lb.app.dns_name

    vpc_origin_config {
      vpc_origin_id            = aws_cloudfront_vpc_origin.app.id
      origin_keepalive_timeout = 5
      origin_read_timeout      = 60 # a 10 MB bank-file upload or a slow report
    }
  }

  # Everything dynamic: never cached, every viewer header / cookie / query string forwarded
  # (Authorization, the refresh cookie, OAuth / SSO callback parameters, MCP).
  default_cache_behavior {
    target_origin_id         = local.app_origin_id
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = local.cache_policy_disabled
    origin_request_policy_id = local.origin_request_all_viewer
    compress                 = true
  }

  # Vite's content-hashed bundles: cacheable at the edge (nginx sends max-age=1y, immutable).
  ordered_cache_behavior {
    path_pattern           = "/assets/*"
    target_origin_id       = local.app_origin_id
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = local.cache_policy_optimized
    compress               = true
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = !local.has_domain
    acm_certificate_arn            = local.has_domain ? var.app_certificate_arn : null
    ssl_support_method             = local.has_domain ? "sni-only" : null
    minimum_protocol_version       = local.has_domain ? "TLSv1.2_2021" : "TLSv1"
  }

  wait_for_deployment = true

  lifecycle {
    precondition {
      condition     = !local.has_domain || var.app_certificate_arn != ""
      error_message = "app_domain_aliases needs app_certificate_arn (an ACM certificate in us-east-1 covering them)."
    }
  }
}

# 6.6 amendment: the demo ERP's UI (Odoo 19 in the cluster, namespace odoo) for the person
# running the demo: sign in as admin and see the credit note the saga created. The SAME VPC
# origin (the internal ALB); the listener's host rule above routes this distribution's Host to
# the odoo target group. Nothing is cached (Odoo pages, its JSON-RPC and websocket are all
# per-session); every viewer header, cookie and query string is forwarded, Host included.
# Same waivers as the app's distribution (no logs bucket, no WAF in the demo).
#trivy:ignore:AVD-AWS-0010:exp:2027-06-30
#trivy:ignore:AVD-AWS-0011:exp:2027-06-30
resource "aws_cloudfront_distribution" "odoo" {
  enabled         = true
  comment         = "${local.name}: the demo ERP's UI (Odoo 19; VPC origin -> internal ALB, host rule)"
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = var.cloudfront_price_class

  origin {
    origin_id   = local.app_origin_id
    domain_name = aws_lb.app.dns_name

    vpc_origin_config {
      vpc_origin_id            = aws_cloudfront_vpc_origin.app.id
      origin_keepalive_timeout = 5
      origin_read_timeout      = 60
    }
  }

  default_cache_behavior {
    target_origin_id         = local.app_origin_id
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = local.cache_policy_disabled
    origin_request_policy_id = local.origin_request_all_viewer
    compress                 = true
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
    minimum_protocol_version       = "TLSv1"
  }

  wait_for_deployment = true
}
