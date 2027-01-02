# HTTPS without a domain, as the big setup (ADR-042): one distribution for the app, one for
# Odoo. The behaviours are the same as infra/aws/envs/demo/ingress.tf.
locals {
  cache_policy_disabled     = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad" # Managed-CachingDisabled
  cache_policy_optimized    = "658327ea-f89d-4fab-a63d-7e88639e58f6" # Managed-CachingOptimized
  origin_request_all_viewer = "216adef6-5c7f-47e4-b989-5492eafa07d3" # Managed-AllViewer
  origin_id                 = "judge-server"
  use_vpc_origin            = var.origin_mode == "vpc"
  origin_domain             = local.use_vpc_origin ? aws_instance.server.private_dns : aws_eip.server.public_dns

  distributions = {
    app  = { comment = "${local.name}: the app", assets = true }
    odoo = { comment = "${local.name}: the demo ERP's UI (Odoo 19)", assets = false }
  }
}

# Only our distributions know it (the prefix list admits EVERY CloudFront customer). It lives
# in the encrypted, private state bucket.
resource "random_password" "origin" {
  length  = 48
  special = false
}

resource "aws_cloudfront_vpc_origin" "server" {
  count = local.use_vpc_origin ? 1 : 0

  vpc_origin_endpoint_config {
    name                   = local.name
    arn                    = aws_instance.server.arn
    http_port              = 80
    https_port             = 443 # required by the API even for http-only
    origin_protocol_policy = "http-only"

    origin_ssl_protocols {
      items    = ["TLSv1.2"]
      quantity = 1
    }
  }

  timeouts {
    create = "30m"
    update = "30m"
    delete = "30m"
  }

  depends_on = [aws_internet_gateway.this, aws_eip_association.server]
}

#trivy:ignore:AVD-AWS-0010:exp:2027-06-30 access logs of a short demo: no reader, more storage
#trivy:ignore:AVD-AWS-0011:exp:2027-06-30 a WAF costs more per month than the whole demo's traffic; the app has its own rate limits (as the demo env)
#trivy:ignore:AVD-AWS-0013:exp:2027-06-30 the default *.cloudfront.net certificate fixes the minimum TLS version (no domain of our own)
resource "aws_cloudfront_distribution" "this" {
  for_each = local.distributions

  enabled         = true
  comment         = each.value.comment
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = "PriceClass_100"

  origin {
    origin_id   = local.origin_id
    domain_name = local.origin_domain

    custom_header {
      name  = "X-Origin-Verify"
      value = random_password.origin.result
    }

    dynamic "vpc_origin_config" {
      for_each = local.use_vpc_origin ? [1] : []
      content {
        vpc_origin_id            = aws_cloudfront_vpc_origin.server[0].id
        origin_keepalive_timeout = 5
        origin_read_timeout      = 60
      }
    }

    dynamic "custom_origin_config" {
      for_each = local.use_vpc_origin ? [] : [1]
      content {
        http_port                = 80
        https_port               = 443
        origin_protocol_policy   = "http-only"
        origin_ssl_protocols     = ["TLSv1.2"]
        origin_keepalive_timeout = 5
        origin_read_timeout      = 60
      }
    }
  }

  default_cache_behavior {
    target_origin_id         = local.origin_id
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = local.cache_policy_disabled
    origin_request_policy_id = local.origin_request_all_viewer
    compress                 = true
  }

  dynamic "ordered_cache_behavior" {
    for_each = each.value.assets ? ["/assets/*"] : []
    content {
      path_pattern           = ordered_cache_behavior.value
      target_origin_id       = local.origin_id
      viewer_protocol_policy = "redirect-to-https"
      allowed_methods        = ["GET", "HEAD"]
      cached_methods         = ["GET", "HEAD"]
      cache_policy_id        = local.cache_policy_optimized
      compress               = true
    }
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
