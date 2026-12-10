# infra/aws: Terraform for AWS me-central-1 (phase 6.5, ADR-041)

How to run it: `docs/runbooks/aws.md`. Why it is shaped this way: ADR-041 in `docs/DECISIONS.md`.

```
infra/aws/
├── .tflint.hcl                 tflint (preset all + AWS ruleset 0.50.0), every root and module
├── bootstrap/                  once per account, kept: state bucket, KMS (data + signing), ECR,
│                               budgets, GitHub OIDC roles, workload boundary, optional zone
├── envs/demo/                  one session, destroyed after: VPC, EKS 1.37 + Karpenter IAM,
│   └── policies/               RDS PG 18.7, Valkey, S3, secrets, Pod Identity roles
│                               (AWS Load Balancer Controller v3.7.0 reference IAM policy, unchanged)
├── envs/judge/                 the always-on competition box: t4g.medium + k3s (cloud-init)
└── modules/pod-identity-role/  one IAM role for one workload via EKS Pod Identity
```

Three roots, three states (`bootstrap/`, `envs/demo/`, `envs/judge/` keys in one S3 bucket, S3
native lock files): destroying a session can never touch the bootstrap or the judge.

## Pins (10 Dec 2026, each at least 14 days old)

| | Version |
|---|---|
| Terraform | 1.17.2 (`required_version`, exact) |
| hashicorp/aws | 6.74.0 (exact; lock files carry h1 hashes for linux_amd64, windows_amd64, darwin_arm64 + HashiCorp's zh list) |
| terraform-aws-modules/vpc | 6.9.0 |
| terraform-aws-modules/eks (+ `//modules/karpenter`) | 21.30.2 |
| EKS / add-ons | Kubernetes 1.37; vpc-cni v1.23.2-eksbuild.12, coredns v1.14.7-eksbuild.35, kube-proxy v1.37.0-eksbuild.39; eks-pod-identity-agent and aws-ebs-csi-driver = AWS's default for 1.37 (printed by the plan, pin after the first session) |
| RDS PostgreSQL | 18.7 (pgvector 0.8.6 there; 0.8.7 on the laptop / CNPG) |
| ElastiCache | Valkey 8.2, cache.t3.micro |
| Judge | Ubuntu 24.04 LTS arm64, k3s v1.37.2+k3s1 (SHA-256 `a779ccf1…`), install.sh at that tag (`ed01f89f…`), ecr-credential-provider v1.37.0 (`dd4748d1…`) |
| Add-ons installed in 6.6 (IAM only here) | Karpenter 1.15.3 (OCI chart `public.ecr.aws/karpenter/karpenter:1.15.3`, manifest `sha256:7fadb557…`), AWS Load Balancer Controller 3.7.0 (chart 3.7.0), External Secrets 2.15.0, cert-manager 1.21.3, ExternalDNS 0.24.0 (chart 1.24.0) |
| Lint / scan | tflint 0.66.0 + tflint-ruleset-aws 0.50.0, Trivy 0.76.2 (`make infra-tools`, SHA-256 checked) |

## Cost (me-central-1, AWS Price List API, 10 Dec 2026)

| | Cost |
|---|---|
| **Bootstrap, per month** | 2 KMS keys $2.00 + ECR ~4 GB $0.40 + state bucket $0.025 + Route 53 zone $0.50 (optional) + Budgets $0 = **$2.93** (target < $4) |
| **Demo, per hour (fixed)** | EKS $0.10 + 2 × t4g.medium $0.0816 + node volumes $0.0080 + NAT $0.0528 + its IPv4 $0.005 + RDS micro $0.019 + 20 GB $0.0038 + Valkey $0.0158 + 8 secrets $0.0044 = **$0.2904** |
| **Demo, one 6 h session** | fixed $1.74; with 6.6's ALB (+$0.0472/h), ~2 GB NAT data, ~0.2 GB logs: **~$2.26** (target ≈ $2.50) |
| **Judge, per hour / month** | t4g.medium $0.0408 + IPv4 $0.005 + 30 GB gp3 $0.0040 = **$0.0498 / h = $36.34 / month** |
| **Judge until 6 May 2027** | from 15 Dec 2026: 3,432 h = **$170.84**; from 4 Jan 2027: 2,952 h = **$146.94** |

`make aws-cost` prints this table from `scripts/aws_infra.py` (`PRICES`), and a unit test holds
the totals to the targets.

## Checks

`make tf-check` (offline; CI job `terraform` / `check`): Trivy config (MEDIUM+ fails; 8 inline
waivers, each with a reason and an expiry of 30 Jun 2027), `terraform fmt -check`, `init
-backend=false -lockfile=readonly` + `validate` for each root, tflint, the judge's cloud-init
rendered by Terraform and checked. Trivy's LOW findings, accepted and listed here: S3 access
logging off (AVD-AWS-0089: CloudTrail data events are the production answer), RDS Performance
Insights off on db.t4g.micro (AVD-AWS-0133).

Never in a committed file: account ids, e-mails, the repository owner, CIDRs, bucket names with
the account id. They live in the git-ignored `terraform.tfvars` / `backend.hcl` and in GitHub
variables (`backend/tests/unit/test_aws_infra.py` fails on a 12-digit number or an e-mail here).
