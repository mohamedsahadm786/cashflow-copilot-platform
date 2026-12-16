# infra/aws: Terraform for AWS (phase 6.5, ADR-041 + its 15 Dec 2026 amendment)

How to run it: `docs/runbooks/aws.md`. Why it is shaped this way: ADR-041 in `docs/DECISIONS.md`.

```
infra/aws/
├── .tflint.hcl                 tflint (preset all + AWS ruleset 0.50.0), every root and module
├── bootstrap/                  once per account (from AWS CloudShell), kept: state bucket, KMS
│                               (data + signing), ECR, budgets, GitHub OIDC roles, workload
│                               boundary, optional Route 53 zone
├── envs/demo/                  one session (GitHub Actions, OIDC), destroyed after: VPC, EKS 1.37
│   └── policies/               + Karpenter IAM, RDS PG 18.7, Valkey, S3, secrets, Pod Identity roles
│                               (AWS Load Balancer Controller v3.7.0 reference IAM policy, unchanged)
├── envs/judge/                 the competition box: m7i-flex.large + k3s (cloud-init, amd64)
└── modules/pod-identity-role/  one IAM role for one workload via EKS Pod Identity
```

**Region is a variable everywhere.** Default **eu-north-1 (Stockholm)**: the project's own
account is a projects-based Free plan account whose home Region is fixed there; it holds
**synthetic data only**. UAE customers (BYOC, residency) use **me-central-1**: the same code with
`region = "me-central-1"` and `CASHFLOW_AWS_REGION=me-central-1` for the scripts.

**Instance types follow the account's plan.** `allowed_instance_types` (default: the Free plan's
t3.micro, t3.small, t4g.micro, t4g.small, c7i-flex.large, m7i-flex.large) bounds every node type;
system nodes are 2 × c7i-flex.large (x86_64, AL2023), Karpenter may launch only
`karpenter_instance_types` (m7i-flex.large, c7i-flex.large; enforced by an IAM deny on its role),
the judge box is an m7i-flex.large. Our images are `linux/amd64`.

**No keys anywhere.** Bootstrap: `scripts/cloudshell_bootstrap.sh` in AWS CloudShell (the signed-in
IAM user's session). Demo / judge: `.github/workflows/aws-apply.yml` through GitHub OIDC, in the
reviewed environment `aws-apply`, phrase-gated.

## Pins (each at least 14 days old)

| | Version |
|---|---|
| Terraform | 1.17.2 (`required_version`, exact; CloudShell download SHA-256 checked) |
| hashicorp/aws | 6.74.0 (exact; lock files: h1 for linux_amd64, windows_amd64, darwin_arm64 + HashiCorp's zh list) |
| terraform-aws-modules/vpc | 6.9.0 |
| terraform-aws-modules/eks (+ `//modules/karpenter`) | 21.30.2 |
| EKS / add-ons | Kubernetes 1.37; vpc-cni v1.23.2-eksbuild.12, coredns v1.14.7-eksbuild.35, kube-proxy v1.37.0-eksbuild.39; eks-pod-identity-agent and aws-ebs-csi-driver = AWS's default for 1.37 (printed by the plan, pin after the first session) |
| RDS PostgreSQL | 18.7, db.t4g.micro (pgvector 0.8.6 there; 0.8.7 on the laptop / CNPG) |
| ElastiCache | Valkey 8.2, cache.t4g.micro (cache.t3.micro in me-central-1) |
| Judge | Ubuntu 24.04 LTS amd64, k3s v1.37.2+k3s1 (`k3s` SHA-256 `265b3ee6…`), install.sh at that tag (`ed01f89f…`), ecr-credential-provider v1.37.0 linux/amd64 (`842e0fd8…`) |
| Add-ons installed in 6.6 (IAM only here) | Karpenter 1.15.3 (OCI chart `public.ecr.aws/karpenter/karpenter:1.15.3`, manifest `sha256:7fadb557…`), AWS Load Balancer Controller 3.7.0, External Secrets 2.15.0, cert-manager 1.21.3, ExternalDNS 0.24.0 (chart 1.24.0) |
| Lint / scan | tflint 0.66.0 + tflint-ruleset-aws 0.50.0, Trivy 0.76.2 (`make infra-tools`, SHA-256 checked) |

## Cost (eu-north-1, AWS Price List API, 10-15 Dec 2026)

| | Cost |
|---|---|
| **Bootstrap, per month** | 2 KMS keys $2.00 + ECR ~4 GB $0.40 + state bucket $0.023 + Route 53 zone $0.50 (optional) = **$2.92** |
| **Demo, per hour (fixed)** | EKS $0.10 + 2 × c7i-flex.large $0.1815 + node volumes $0.0069 + NAT $0.046 + its IPv4 $0.005 + RDS $0.016 + 20 GB $0.0033 + Valkey $0.016 + 8 secrets $0.0044 = **$0.3791** |
| **Demo, one 6 h session** | with 6.6's ALB, ~2 GB NAT data, ~0.2 GB logs: **$2.72**; with one Karpenter m7i-flex.large: **$3.33** |
| **Judge m7i-flex.large** | $0.1102 / h = $80.44 / month; to 6 May 2027 from 15 Dec: **$378.16**, from 4 Jan: **$325.27** |
| **Judge c7i-flex.large** | $0.0992 / h = $72.42 / month; from 15 Dec: **$340.47**, from 4 Jan: **$292.85** |
| **The $91 credit** | bootstrap to 6 May $13.74 + 4 sessions $13.34 → **$63.92 left** = ~580 judge hours (m7i) / ~644 (c7i). An always-on judge box does not fit. |

`make aws-cost` prints all of it from `scripts/aws_infra.py` (`PRICES`, eu-north-1 and the
me-central-1 reading for UAE accounts); unit tests hold the totals to the targets.

## Checks

`make tf-check` (offline; CI job `terraform` / `check`): Trivy config (MEDIUM+ fails; 8 inline
waivers, each with a reason and an expiry of 30 Jun 2027), `terraform fmt -check`, `init
-backend=false -lockfile=readonly` + `validate` for each root, tflint, the judge's cloud-init
rendered by Terraform and checked (amd64 downloads only). Trivy's LOW findings, accepted: S3
access logging off (AVD-AWS-0089), RDS Performance Insights off on a micro class (AVD-AWS-0133).

Never in a committed file: account ids, e-mails, the repository owner, CIDRs, bucket names with
the account id. They live in the git-ignored `terraform.tfvars` / `backend.hcl`, CloudShell's
prompt and GitHub variables (`backend/tests/unit/test_aws_infra.py` fails on a 12-digit number or
an e-mail here).
