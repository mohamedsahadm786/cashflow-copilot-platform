# Runbook: AWS with Terraform (6.5)

Terraform in `infra/aws/` builds three things with three separate states (ADR-041 and its
15 Dec 2026 amendment say why):

| Root | What | Lifetime | Cost (eu-north-1) |
|---|---|---|---|
| `infra/aws/bootstrap` | state bucket, data + signing KMS keys, ECR, budgets, GitHub OIDC roles, the workload boundary, an optional Route 53 zone | applied **once** (from CloudShell), kept | ~$2.92 / month |
| `infra/aws/envs/demo` | VPC, EKS 1.37 + Karpenter IAM, RDS PostgreSQL 18.7, ElastiCache Valkey, S3, Secrets Manager, Pod Identity roles | **one session** (from GitHub Actions), destroyed the same day | $0.379 / h fixed; ~$2.72 per 6 h session, ~$3.33 with one Karpenter node |
| `infra/aws/envs/judge` | one m7i-flex.large with k3s for the competition judges | only when approved | $0.1102 / h = $80.44 / month |

## 0. The account, and where the data lives

- The project's account is a **projects-based "Sign up for AWS (new)" account on the Free plan**:
  its home Region is **eu-north-1 (Stockholm), fixed**. No other Region, and no IAM Identity
  Center, Organizations, Control Tower, GuardDuty, Security Hub, Transit Gateway or Private CA.
  **Never enable Organizations or Control Tower**: that silently moves the account to the Paid
  plan and the remaining credit is lost.
- EC2 on the Free plan: only **t3.micro, t3.small, t4g.micro, t4g.small, c7i-flex.large,
  m7i-flex.large**. Our nodes are therefore x86_64 (c7i-flex / m7i-flex) and our images are
  `linux/amd64` (they already are). Terraform refuses other types (`allowed_instance_types`) and
  Karpenter's IAM role is denied any type outside `karpenter_instance_types`.
- **Residency, honestly:** the demo and the judge box run in **Stockholm with synthetic data
  only** (the Rimalcrest corpus). Real UAE customer data goes to **me-central-1** in the
  customer's own account (BYOC) or ours on a Paid plan: the same Terraform with
  `region = "me-central-1"` (and `CASHFLOW_AWS_REGION=me-central-1` for the scripts); the
  me-central-1 price table stays in `scripts/aws_infra.py`.
- **Credit:** $91 left on 15 Dec 2026, 164 days (≈ 28 May 2027). Section 6 shows what it buys.
- **Nobody has AWS keys.** The owner uses the console and **AWS CloudShell**; CI uses GitHub
  OIDC. The assistant never has AWS credentials.

## 1. One-time console steps (the owner, ~15 minutes)

1. **Root MFA:** sign in as root → *IAM* → *Dashboard* → *Add MFA for root user* → passkey or
   authenticator app.
2. **An IAM admin user** (no Identity Center on this account type): *IAM* → *Users* → *Create
   user* `admin-<name>` → *Provide user access to the console* (custom password) → *Attach
   policies directly* → `AdministratorAccess` → create → open the user → *Security credentials*
   → *Assign MFA device*. **No access keys** (never click *Create access key*). From now on sign
   in as this user; the scripts refuse root.
3. **Credit:** *Billing and Cost Management* → *Credits*: note the amount and expiry in
   `CHECKPOINT.md`. Stay on the Free plan unless you decide otherwise (section 6).
4. **Elastic IPs:** *EC2* → *Elastic IPs*: the judge box wants 1 of the 5 the account may hold
   (released ones are free; every held one costs $0.005/h whether used or not). If the quota is
   full, set `use_elastic_ip = false` (section 4).
5. **vCPU quota:** *Service Quotas* → *Amazon EC2* → *Running On-Demand Standard (A, C, D, H, I,
   M, R, T, Z) instances*: a demo needs 4 vCPU (2 system nodes) + 2 per Karpenter node, the
   judge 2. Below **16**: *Request increase* to 16.

## 2. Bootstrap from AWS CloudShell (once; ~10 minutes; ~$2.92 / month afterwards)

Signed in as the IAM admin user, open **CloudShell** (the terminal icon in the console's top
bar; Region eu-north-1) and run:

```bash
curl -fsSLO https://raw.githubusercontent.com/<owner>/<repo>/main/scripts/cloudshell_bootstrap.sh
less cloudshell_bootstrap.sh          # read it: it downloads Terraform by checksum and runs the guards
CONFIRM=yes-i-accept-charges REPO=<owner>/<repo> bash cloudshell_bootstrap.sh
```

What it does: pins `AWS_REGION` / `AWS_DEFAULT_REGION` to eu-north-1 (CloudShell sets its own
`AWS_REGION`), shows who you are, installs Terraform 1.17.2 into `~/bin` after a SHA-256 check,
sparse-clones `infra/aws` + `scripts` into `~/cashflow-bootstrap` (providers go to `/tmp`: the
home volume is 1 GB), asks for the budget e-mail (kept in the shell only), checks that the
Region offers EKS 1.37, PostgreSQL 18.7 and Valkey, prints the cost table, then runs
`aws_infra.py up --env bootstrap`: the first apply on local state, then the state migrated into
`s3://cashflow-tfstate-<account>-eu-north-1/bootstrap/terraform.tfstate`. Afterwards:

```bash
cd ~/cashflow-bootstrap && ~/bin/terraform -chdir=infra/aws/bootstrap state list   # reads from S3
rm -f infra/aws/bootstrap/terraform.tfstate infra/aws/bootstrap/terraform.tfstate.backup
```

(The script refuses to start again while an un-migrated local state is there.) Then, once, in
GitHub (the outputs print the ARNs; they contain the account id, so they are **variables**, not
files):

- *Settings → Secrets and variables → Actions → Variables*: `AWS_REGION` = `eu-north-1`,
  `AWS_PLAN_ROLE_ARN`, `AWS_APPLY_ROLE_ARN`, `AWS_RELEASE_ROLE_ARN` (from `ci_role_arns`), and
  `EKS_ADMIN_ARNS` = `["arn:aws:iam::<account>:user/admin-<name>"]` (so you can use `kubectl`
  from CloudShell on a cluster CI created).
- *Settings → Environments → New environment* `aws-apply` → *Required reviewers*: you →
  *Deployment branches and tags*: *Selected* → `main`. The apply role trusts only
  `repo:<owner>/<repo>:environment:aws-apply`.
- Budget e-mails come from `budgets@costalerts.amazonaws.com` at **$10 / $40 / $80** of gross
  spend (credits excluded) and when the month's forecast passes $91.
- DNS (only with `domain_name`): the 4 name servers as NS records at the registrar, once.
- The signing key switch-over is in `docs/runbooks/supply-chain.md` section 8.

## 3. A demo session (GitHub Actions; up → verify → down → cost check)

*Actions* → **aws-apply** → *Run workflow* (branch `main`):

| Step | action | env | confirm | other inputs |
|---|---|---|---|---|
| look first (optional) | `plan` | demo | – | – |
| create | `up` | demo | `yes-i-accept-charges` | `hours` 6, `api_cidr` = your IP `/32` (checkip.amazonaws.com) |
| destroy | `down` | demo | `yes-destroy` | – |
| check | `cost-check` | demo | – | – |

`up` and `down` wait for your approval (environment `aws-apply`), refuse outside `main` and
without the phrase, print the plan and apply exactly that plan (~20 minutes). The EKS API admits
only `api_cidr`. Verify in **CloudShell**:

```bash
export AWS_REGION=eu-north-1 AWS_DEFAULT_REGION=eu-north-1
aws eks update-kubeconfig --name cashflow-demo --alias cashflow-demo
kubectl get nodes -o wide        # 2 x c7i-flex.large Ready, amd64  (CloudShell's IP must be in api_cidr, or use the CI output)
aws eks list-pod-identity-associations --cluster-name cashflow-demo --query "associations[].[namespace,serviceAccount]" --output table
aws rds describe-db-instances --db-instance-identifier cashflow-demo-pg --query "DBInstances[0].[DBInstanceStatus,EngineVersion,DBInstanceClass]"
aws elasticache describe-replication-groups --replication-group-id cashflow-demo-cache --query "ReplicationGroups[0].[Status,TransitEncryptionEnabled,AuthTokenEnabled]"
```

If CloudShell has no `kubectl`, fetch the pinned one: `curl -fsSLo ~/bin/kubectl https://dl.k8s.io/release/v1.37.2/bin/linux/amd64/kubectl` and check it against `c04487523e7aa7d1493f7808174c899db93d7a9cf57531420cd76b9bd415f8f4` (`sha256sum`), then `chmod +x`. `kubectl` from CloudShell needs CloudShell's public address in `api_cidr` too (its address
changes per session: `curl -s checkip.amazonaws.com`); otherwise verify through the workflow's
outputs. **Destroy the same day**, then run `cost-check` (it exits non-zero if anything of ours
is left). If a destroy stops on a load balancer or volume 6.6 created outside Terraform, delete
that object (the Ingress / PVC first) and run `down` again.

## 4. The judge box (only when approved)

One **m7i-flex.large** (2 vCPU / 8 GiB) with k3s v1.37.2+k3s1 (amd64 downloads checked by
SHA-256 in cloud-init), the same Helm chart as k3d, images pulled from our ECR by the instance
role. Why not c7i-flex.large (4 GiB): the k3d core stack measured 2,944 Mi (CI job `helm`),
plus Argo CD ~0.5 GiB and Kyverno ~0.2 GiB ≈ 3.6 GiB before the OS and k3s: no headroom.

Create with the **aws-apply** workflow (`up`, env `judge`, `yes-i-accept-charges`). Shell access
is **SSM Session Manager** from the console (*EC2* → the instance → *Connect* → *Session
Manager*); there is no SSH:

```bash
sudo cloud-init status --long; sudo tail -n 30 /var/log/cashflow-k3s-install.log; sudo k3s kubectl get nodes
```

`use_elastic_ip` (default **true**): a fixed address that survives stop / start. **Fallback**
when the account's 5 Elastic IPs are taken: `use_elastic_ip = false` uses the instance's own
public IPv4 (same $0.005/h), which changes after every stop / start: run `up` again to update
the DNS record.

**Cost** (eu-north-1, 15 Dec 2026): m7i-flex.large $0.10175 + IPv4 $0.005 + 30 GB gp3
$0.0034 = **$0.1102 / h** ($80.44 / month); c7i-flex.large **$0.0992 / h** ($72.42 / month).

| Start | Hours to 6 May 2027 | m7i-flex.large | c7i-flex.large |
|---|---|---|---|
| 15 Dec 2026 | 3,432 | **$378.16** | $340.47 |
| 4 Jan 2027 | 2,952 | **$325.27** | $292.85 |

**An always-on box to 6 May does not fit the $91 credit** (section 6). Run it only while judges
look (stop it otherwise: a stopped box costs its volume + address, ~$6.16 / month), or decide to
pay for it.

## 5. CI

- `.github/workflows/terraform.yml` (path-filtered; PRs and main): `make tf-check` (Trivy config
  MEDIUM+, fmt, init + validate per root, tflint, the judge's cloud-init) and, when
  `AWS_PLAN_ROLE_ARN` exists, `terraform plan` of envs/demo with the read-only role.
- `.github/workflows/aws-apply.yml` (manual only): `plan` / `cost-check` with the plan role;
  `up` / `down` with the apply role in the reviewed environment.

## 6. Prices and the credit (eu-north-1, AWS Price List API, 10-15 Dec 2026)

| Resource | Price |
|---|---|
| EKS cluster | $0.10 / h |
| c7i-flex.large / m7i-flex.large / t3.small | $0.09077 / $0.10175 / $0.0216 per h |
| NAT gateway | $0.046 / h + $0.046 / GB |
| Public IPv4 (incl. Elastic IP, in use or idle) | $0.005 / h |
| ALB | $0.02394 / h + $0.0076 / LCU-h |
| RDS PostgreSQL db.t4g.micro / db.t3.micro (single-AZ) | $0.016 / $0.019 per h |
| RDS gp3 | $0.12 / GB-month |
| ElastiCache Valkey cache.t4g.micro / cache.t3.micro | $0.016 / $0.0168 per h |
| EBS gp3 / snapshot | $0.0836 / $0.0475 per GB-month |
| S3 Standard | $0.023 / GB-month |
| KMS key / Secrets Manager secret / ECR | $1 / $0.40 per month, $0.10 / GB-month |
| CloudWatch Logs ingestion | $0.54 / GB |
| Route 53 zone (global) | $0.50 / month |

Demo fixed **$0.3791 / h** = EKS 0.10 + 2 × c7i-flex.large 0.1815 + node volumes 0.0069 + NAT
0.046 + its IPv4 0.005 + RDS 0.016 + RDS storage 0.0033 + Valkey 0.016 + 8 secrets 0.0044. A 6 h
session with 6.6's ALB (+$0.0415 / h), ~2 GB NAT data and ~0.2 GB logs: **$2.72**; with one
Karpenter m7i-flex.large for the app: **$3.33**.

**What the $91 buys to 6 May 2027** (`make aws-cost` prints this):

| | USD |
|---|---|
| bootstrap, 4.7 months | 13.74 |
| 4 demo sessions of 6 h (with a Karpenter node) | 13.34 |
| **left** | **63.92** |
| = judge m7i-flex.large hours | 580 h (~24 days) |
| = judge c7i-flex.large hours | 644 h (~27 days) |
| judge always on to 6 May | over by $314 (m7i) / $277 (c7i) |

Every idle Elastic IP or stopped project's volume elsewhere in the account eats the same credit
($3.65 / month per address): `cost-check` lists them under "Other projects".

## 7. Teardown verification

`cost-check` (workflow, or in CloudShell: `python3 scripts/aws_infra.py cost-check`) is
read-only. It prints what the bootstrap keeps, **ours still billable** (exit code 1), the judge
box when expected (`--judge-expected`), **other projects' billable resources** (instances,
Elastic IPs idle or not, volumes, snapshots, load balancers, databases) with a monthly estimate,
and the account's burn rate. Billing → Bills is the truth the next day.

## 8. Demo values vs production values

| Setting | Demo (default) | Production (customer, me-central-1, Paid plan) |
|---|---|---|
| Region | eu-north-1, synthetic data | me-central-1 (UAE residency) |
| Instance types | Free plan's c7i / m7i-flex | widen `allowed_instance_types` (Graviton m7g / c7g etc.) |
| NAT gateways | 1 | one per AZ |
| RDS | single-AZ, 1-day backups, `danger_*` on | multi-AZ, 7+ days, deletion protection, final snapshot |
| Valkey | 1 node | 2+ nodes, failover, snapshots |
| S3 / secrets | force-destroy, 0-day recovery | off, 7-30 days, Object Lock on backups |
| EKS API | public for one /32 + private | private only (VPN / SSM) |

## 9. When something fails

| Symptom | Cause | Fix |
|---|---|---|
| `Refusing to run as the account ROOT user` | CloudShell opened as root | sign in as the IAM admin user (section 1) |
| `REFUSED: ... needs CONFIRM=...` | by design | read the printed cost, then give the phrase |
| `InstanceType ... not eligible for the Free plan` / `Unsupported` | a type outside the six | keep `allowed_instance_types`; never add other types on this account |
| RDS / ElastiCache create refused for the class | the Free plan rejects a class | `db_instance_class = "db.t3.micro"` / `cache_node_type = "cache.t3.micro"` |
| `AddressLimitExceeded` | 5 Elastic IPs held | release an unused one, or `use_elastic_ip = false` |
| `VcpuLimitExceeded` | EC2 vCPU quota | section 1 step 5 |
| `Error acquiring the state lock` | another (or a killed) run holds the `.tflock` object | wait; if dead: `terraform force-unlock <id>` |
| A secret name "is scheduled for deletion" | a secret created with a recovery window | `aws secretsmanager delete-secret --force-delete-without-recovery --secret-id <name>` |
| An add-on version "not supported" | AWS published new builds | pin the `addon_versions` output's values |
