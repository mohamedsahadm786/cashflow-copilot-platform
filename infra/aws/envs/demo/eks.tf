# EKS 1.37: private + public API endpoint (public only from api_allowed_cidrs), Kubernetes
# Secrets envelope-encrypted with the data key, control-plane logging = audit only (who did
# what; api/authenticator/scheduler logs cost CloudWatch money a demo doesn't need), access
# entries (API mode, no aws-auth ConfigMap), EKS Pod Identity for every AWS-calling add-on
# (no IRSA OIDC provider). Two x86_64 nodes of a type the account's plan allows
# (m7i-flex.large on the Free plan, 6.6: add-ons + the app); Karpenter (IAM ready below, the
# controller not installed in 6.6) can add more, limited to karpenter_instance_types.
# The VPC CNI enforces Kubernetes NetworkPolicies (6.6): the app chart's default-deny roads
# (ADR-037) are real on EKS, not only on k3d.

data "aws_eks_addon_version" "default" {
  for_each = { for k, v in var.addon_versions : k => v if v == null }

  addon_name         = each.key
  kubernetes_version = var.kubernetes_version
  most_recent        = false # = the version AWS marks DEFAULT for this Kubernetes version
}

locals {
  addon_versions = {
    for k, v in var.addon_versions : k => (v != null ? v : data.aws_eks_addon_version.default[k].version)
  }
  ssm_core_policy = "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# AVD-AWS-0040: the public endpoint exists so the presenter's laptop can reach the API
#   without a VPN; it admits only api_allowed_cidrs (a validation refuses 0.0.0.0/0 and
#   anything wider than /16). Private-only + SSM / VPN is the production option (ADR-041).
# AVD-AWS-0038: control-plane logging = audit only (who did what); the api / authenticator /
#   controllerManager / scheduler streams are debugging aids priced per GB.
# AVD-AWS-0104: nodes may open connections anywhere (ECR, AWS APIs, LLM providers, ERPs);
#   per-pod egress is restricted by the chart's default-deny NetworkPolicies (ADR-037),
#   which exclude private ranges and the metadata address from the internet road.
#trivy:ignore:AVD-AWS-0040:exp:2027-06-30
#trivy:ignore:AVD-AWS-0038:exp:2027-06-30
#trivy:ignore:AVD-AWS-0104:exp:2027-06-30
module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "21.30.2"

  name               = local.name
  kubernetes_version = var.kubernetes_version

  vpc_id                   = module.vpc.vpc_id
  subnet_ids               = module.vpc.private_subnets
  control_plane_subnet_ids = module.vpc.private_subnets

  endpoint_private_access      = true
  endpoint_public_access       = true
  endpoint_public_access_cidrs = var.api_allowed_cidrs

  authentication_mode                      = "API"
  enable_cluster_creator_admin_permissions = true
  access_entries = {
    for i, arn in var.cluster_admin_arns : "admin-${i}" => {
      principal_arn = arn
      policy_associations = {
        admin = {
          policy_arn   = "arn:${local.partition}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = { type = "cluster" }
        }
      }
    }
  }

  # Envelope encryption of Kubernetes Secrets with the bootstrap's data key (no extra key).
  create_kms_key           = false
  encryption_config        = { provider_key_arn = local.data_key_arn, resources = ["secrets"] }
  attach_encryption_policy = true
  encryption_policy_name   = "${local.name}-cluster-encryption"

  enabled_log_types                      = ["audit"]
  cloudwatch_log_group_retention_in_days = var.log_retention_days
  cloudwatch_log_group_kms_key_id        = local.data_key_arn

  enable_irsa         = false # Pod Identity instead (ADR-041)
  deletion_protection = false # the demo is destroyed after every session

  iam_role_name                 = "${local.name}-cluster"
  iam_role_use_name_prefix      = false
  iam_role_permissions_boundary = local.boundary_arn

  node_security_group_tags = {
    "karpenter.sh/discovery" = local.name
  }

  addons = {
    vpc-cni = {
      addon_version  = local.addon_versions["vpc-cni"]
      most_recent    = false
      before_compute = true
      # The network policy agent (VPC CNI >= v1.14): NetworkPolicy objects are enforced
      # (eBPF on the nodes), default "standard" mode (pods without a policy stay open).
      configuration_values = jsonencode({ enableNetworkPolicy = "true" })
    }
    eks-pod-identity-agent = {
      addon_version  = local.addon_versions["eks-pod-identity-agent"]
      most_recent    = false
      before_compute = true
    }
    kube-proxy = {
      addon_version = local.addon_versions["kube-proxy"]
      most_recent   = false
    }
    coredns = {
      addon_version = local.addon_versions["coredns"]
      most_recent   = false
    }
    # P3-25: the Metrics API for the app's HorizontalPodAutoscalers (no AWS calls: no Pod
    # Identity). After the nodes, like coredns.
    metrics-server = {
      addon_version = local.addon_versions["metrics-server"]
      most_recent   = false
    }
    aws-ebs-csi-driver = {
      addon_version = local.addon_versions["aws-ebs-csi-driver"]
      most_recent   = false
      # A failed earlier install can leave its objects behind (16 Dec: ConfigurationConflict on
      # the ValidatingAdmissionPolicy ebs-csi-node): the add-on owns them, so it overwrites.
      resolve_conflicts_on_create = "OVERWRITE"
      resolve_conflicts_on_update = "OVERWRITE"
      # The association is part of the add-on, so its pods get credentials from the start
      # (a separate association raced the add-on and left them crash-looping, 16 Dec 2026).
      pod_identity_association = [{
        role_arn        = module.role_ebs_csi.role_arn
        service_account = "ebs-csi-controller-sa"
      }]
    }
  }

  eks_managed_node_groups = {
    system = {
      name            = "${local.name}-system"
      use_name_prefix = false
      ami_type        = "AL2023_x86_64_STANDARD" # our images are linux/amd64
      instance_types  = var.system_node_instance_types
      capacity_type   = "ON_DEMAND"
      min_size        = var.system_node_count
      max_size        = var.system_node_count + 1
      desired_size    = var.system_node_count

      labels = {
        "cashflow.io/pool" = "system"
      }

      block_device_mappings = {
        root = {
          device_name = "/dev/xvda"
          ebs = {
            volume_size           = 30
            volume_type           = "gp3"
            encrypted             = true # the region's default EBS key (aws/ebs)
            delete_on_termination = true
          }
        }
      }

      metadata_options = {
        http_endpoint               = "enabled"
        http_tokens                 = "required" # IMDSv2 only
        http_put_response_hop_limit = 1          # pods can't reach the node's IMDS
      }

      update_config = {
        max_unavailable = 1
      }

      iam_role_name                 = "${local.name}-system-node"
      iam_role_use_name_prefix      = false
      iam_role_permissions_boundary = local.boundary_arn
      iam_role_additional_policies = {
        ssm = local.ssm_core_policy # Session Manager instead of SSH (no key pair, port 22 closed)
      }
    }
  }
}

# ------------------------------------------------------------------ Karpenter (IAM + interruption queue)
# The controller (chart 1.15.3, public.ecr.aws/karpenter/karpenter, OCI) and its NodePool /
# EC2NodeClass are installed by Argo CD in 6.6; this creates what it needs on the AWS side:
# the controller role (Pod Identity: kube-system/karpenter), the node role + its access
# entry, and the SQS queue + EventBridge rules for Spot interruption / rebalance / health.
module "karpenter" {
  source  = "terraform-aws-modules/eks/aws//modules/karpenter"
  version = "21.30.2"

  cluster_name = module.eks.cluster_name

  namespace                       = "kube-system"
  service_account                 = "karpenter"
  create_pod_identity_association = true

  iam_role_name                     = "${local.name}-karpenter"
  iam_role_use_name_prefix          = false
  iam_role_permissions_boundary_arn = local.boundary_arn
  enable_inline_policy              = true

  # Fail fast and clearly: Karpenter may launch only karpenter_instance_types (the Free plan
  # would refuse anything else after a slow retry loop; a customer account still wants a cap).
  iam_policy_statements = [{
    sid       = "OnlyApprovedInstanceTypes"
    effect    = "Deny"
    actions   = ["ec2:RunInstances", "ec2:CreateFleet"]
    resources = ["arn:${local.partition}:ec2:*:*:instance/*"]
    condition = [{
      test     = "StringNotEquals"
      variable = "ec2:InstanceType"
      values   = var.karpenter_instance_types
    }]
  }]

  node_iam_role_name                 = "${local.name}-karpenter-node"
  node_iam_role_use_name_prefix      = false
  node_iam_role_permissions_boundary = local.boundary_arn
  node_iam_role_additional_policies = {
    ssm = local.ssm_core_policy
  }

  queue_name                = "${local.name}-karpenter"
  queue_managed_sse_enabled = true
  # EventBridge rule names are <= 64 chars and the module appends the rule name + a 26-char
  # random suffix: "cashflow-demo-karpenterInstanceStateChange-<26>" was 69 (apply, 16 Dec).
  rule_name_prefix = "cf-kp-"
}
