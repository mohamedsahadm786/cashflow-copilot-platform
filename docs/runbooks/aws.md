# Runbook: AWS me-central-1 with Terraform (6.5)

The cloud half of M6. Terraform in `infra/aws/` builds three things with three separate states
(ADR-041 says why):

| Root | What | Lifetime | Cost |
|---|---|---|---|
| `infra/aws/bootstrap` | state bucket, data + signing KMS keys, ECR, budgets, GitHub OIDC roles, the workload boundary, an optional Route 53 zone | applied **once**, kept | ~$2.93 / month |
| `infra/aws/envs/demo` | VPC, EKS 1.37 + Karpenter IAM, RDS PostgreSQL 18.7, ElastiCache Valkey, S3, Secrets Manager, Pod Identity roles | **one session**, destroyed the same day | $0.29 / h fixed; ~$2.26 per 6 h session |
| `infra/aws/envs/judge` | one t4g.medium with k3s for the competition judges | only when approved; until 6 May 2027 | $0.0498 / h = $36.34 / month |

Every price is me-central-1 from the AWS Price List API on 10 Dec 2026 (section 6). `make aws-cost`
prints them from `scripts/aws_infra.py`, the one place they live in code.

**Never:** access keys, the root user for daily work, an apply without a printed plan, a demo
left running overnight. **Always:** `make aws-cost-check` after a destroy.

---

## 1. One-time console steps (the user, ~30 minutes, once)

Do them in this order; each one is a click path in the AWS console.

1. **Root MFA.** Sign in as the root user (the account e-mail) → top-right account name →
   *Security credentials* → *Multi-factor authentication (MFA)* → *Assign MFA device* → passkey
   or authenticator app. After step 4 the root user is used only for account-level tasks.
2. **Credits and plan.** *Billing and Cost Management* → *Credits*: note the $200 credit's
   **expiry date** and remaining amount (write both in `CHECKPOINT.md` pinned item 11). Then
   *Billing* → *Account plan* (or the banner *Upgrade plan*) → **upgrade to the Paid plan**. The
   credit stays and is used first; the Free plan restricts some services and closes the account
   when the free period or the credit ends, which would take the judge box down with it.
3. **Enable the UAE region.** Account name → *Account* → *AWS Regions* → *Middle East (UAE)
   me-central-1* → *Enable*. It is an opt-in region; it takes a few minutes. Until it is enabled,
   every call there fails with `InvalidClientTokenId` / `UnrecognizedClientException`.
4. **An admin that is not root, with short-lived credentials only.** Preferred: **IAM Identity
   Center** → *Enable* (home region me-central-1 if the console offers it, else the nearest one: it
   doesn't limit where you work; it creates an AWS Organization for this one account, free) → *Users* → *Add user* (your name, your e-mail; MFA is required at first
   sign-in) → *Permission sets* → *Create* → predefined *AdministratorAccess*, session duration
   **4 hours** → *AWS accounts* → this account → *Assign users* → your user + that permission
   set. Note the *AWS access portal URL*. (Alternative if Identity Center is not wanted: an IAM
   user with console access + MFA, and `aws login` on the laptop. In both cases: **no access
   keys**.)
5. **Quotas (new accounts start low).** Switch to me-central-1 → *Service Quotas* → *Amazon
   EC2* → *Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances*: the demo needs
   4 vCPU (2 system nodes) + 2 per Karpenter t4g.large, the judge 2. If the value is below
   **16**, *Request increase* to 16 now (it can take a day).
6. **AWS CLI on the laptop** (PowerShell): `winget install --id Amazon.AWSCLI -e --version 2.42.4`
   (25 Nov 2026), and for the judge box's shell also
   `winget install --id Amazon.SessionManagerPlugin -e`. Then, with Identity Center:

   ```powershell
   aws configure sso --profile cashflow-admin      # portal URL from step 4, region me-central-1
   $env:AWS_PROFILE = "cashflow-admin"
   aws sso login
   aws sts get-caller-identity                     # an assumed-role ARN, NOT ...:root
   ```

   The script refuses to run as root.

## 2. Bootstrap session (once; ~10 minutes; ~$2.93 / month afterwards)

```powershell
$env:AWS_PROFILE = "cashflow-admin"; aws sso login
Copy-Item infra\aws\bootstrap\terraform.tfvars.example infra\aws\bootstrap\terraform.tfvars
notepad infra\aws\bootstrap\terraform.tfvars     # github_repository, budget_alert_emails (git-ignored)
make aws-cost
make aws-bootstrap CONFIRM=yes-i-accept-charges
```

What happens: the state bucket doesn't exist yet, so the first apply runs on **local** state
(a git-ignored `bootstrap_override.tf`), then `terraform init -migrate-state` copies the state
into `s3://cashflow-tfstate-<account>-me-central-1/bootstrap/terraform.tfstate` and writes the
git-ignored `backend.hcl`. Check, then delete the local copy:

```powershell
var\tools\windows\terraform.exe -chdir=infra/aws/bootstrap state list   # reads from S3 now
Remove-Item infra\aws\bootstrap\terraform.tfstate, infra\aws\bootstrap\terraform.tfstate.backup
```

Then, once:

- **GitHub** (the outputs print the ARNs; they contain the account id, so they go into GitHub
  variables, not into the repo):
  ```powershell
  gh variable set AWS_PLAN_ROLE_ARN    --body "<ci_role_arns.plan>"
  gh variable set AWS_RELEASE_ROLE_ARN --body "<ci_role_arns.release>"
  gh variable set AWS_APPLY_ROLE_ARN   --body "<ci_role_arns.apply>"
  ```
  and the environment the apply role trusts: *Settings → Environments → New environment*
  `aws-apply` → *Required reviewers*: you → *Deployment branches and tags*: *Selected* → `main`.
  The role's trust policy accepts only `repo:<owner>/<repo>:environment:aws-apply`, so a job
  outside that environment (and so outside main + review) can't assume it.
- **Budget e-mails** arrive from `budgets@costalerts.amazonaws.com`; no confirmation needed.
  The budget counts **gross** cost (credits excluded), so $10 means $10 of real usage even while
  the credit pays.
- **DNS** (only with `domain_name`): put the 4 `route53_zone.name_servers` as NS records at the
  domain's registrar. Once; the zone is kept.
- **Signing key**: the 6.6 switch-over is in `docs/runbooks/supply-chain.md` section 8.

## 3. A demo session (up → verify → down → cost check)

Before: one Compose profile at most on the laptop (the session itself needs nothing local but
the CLI). Check the price: `make aws-cost` (6 h ≈ $2.26).

```powershell
$env:AWS_PROFILE = "cashflow-admin"; aws sso login
make aws-demo-up CONFIRM=yes-i-accept-charges HOURS=6
```

It prints the hourly cost, refuses without the phrase, writes `backend.hcl`, sets the `expires`
tag to now + HOURS, allows the EKS API only from this machine's public IP (`/32`, from
checkip.amazonaws.com; override with `CIDR=x.x.x.x/32` or `api_allowed_cidrs` in the git-ignored
`envs/demo/terraform.tfvars`), saves the plan, applies exactly that plan, prints the outputs.
Expect ~20 minutes (EKS ~10, the node group ~3, RDS ~8 in parallel).

Verify:

```powershell
aws eks update-kubeconfig --region me-central-1 --name cashflow-demo --alias cashflow-demo
var\tools\windows\kubectl.exe get nodes -o wide                  # 2 x t4g.medium Ready (arm64)
var\tools\windows\kubectl.exe -n kube-system get pods            # coredns, kube-proxy, aws-node, eks-pod-identity-agent, ebs-csi
aws eks list-pod-identity-associations --cluster-name cashflow-demo --query "associations[].[namespace,serviceAccount]" --output table
aws rds describe-db-instances --db-instance-identifier cashflow-demo-pg --query "DBInstances[0].[DBInstanceStatus,EngineVersion,StorageEncrypted,PubliclyAccessible]"
aws elasticache describe-replication-groups --replication-group-id cashflow-demo-cache --query "ReplicationGroups[0].[Status,TransitEncryptionEnabled,AuthTokenEnabled]"
```

(6.6 installs Argo CD, the add-ons and the app onto this cluster; 6.6 also checks
`SELECT extversion FROM pg_available_extensions WHERE name = 'vector'` = 0.8.6.)

Down, the same day, always:

```powershell
make aws-demo-down                 # shows what will go, asks yes/no (CONFIRM=yes-destroy skips the question)
make aws-cost-check                # read-only; exit 1 if anything billable is left
```

`terraform destroy` leaves only the bootstrap. If a destroy fails half-way (e.g. a load balancer
6.6's controller created outside Terraform still holds an ENI), delete that object (6.6: delete
the Ingress / Service first), run `make aws-demo-down` again, then `make aws-cost-check`.

Write the real cost of the session into `CHECKPOINT.md` (Billing → Bills, the next day).

## 4. The judge box (only when approved)

One t4g.medium with k3s v1.37.2+k3s1 (installed by cloud-init from pinned, checksummed
downloads), the same Helm chart as k3d, images pulled from our ECR by the instance role.

```powershell
make aws-judge-up CONFIRM=yes-i-accept-charges
aws ssm start-session --target <instance_id>        # no SSH; port 22 is closed
sudo cloud-init status --long; sudo tail -n 30 /var/log/cashflow-k3s-install.log
sudo k3s kubectl get nodes
```

**Cost arithmetic** ($0.0408 t4g.medium + $0.005 public IPv4 + 30 GB × $0.0968 / 730 h gp3
= **$0.0498 / h**, $36.34 / month):

| Start | Hours to 6 May 2027 23:59 | Cost |
|---|---|---|
| 15 Dec 2026 | 143 days × 24 = 3,432 h | **$170.84** |
| 4 Jan 2027 (the submission deadline) | 123 days × 24 = 2,952 h | **$146.94** |

Against a $200 credit that also pays the bootstrap (~$15 to May) and every demo session
(~$2.26 each), **start the box as late as the competition allows**. A stopped instance costs
only its volume and address (~$6.55 / month): `aws ec2 stop-instances` between judging windows
if the rules allow.

The box patches itself (unattended-upgrades, reboot at 03:30 Dubai when needed). A newer Ubuntu
AMI does not replace it (`ignore_changes = [ami]`); a change to the cloud-init does (the box is
rebuilt; its data is synthetic and re-seeded).

## 5. CI

Workflow `.github/workflows/terraform.yml`, only when `infra/**`, the two scripts,
`.trivyignore.yaml` or the workflow change:

- job `check` (no cloud): `make infra-tools` + `make tf-check` = Trivy config (MEDIUM and
  above fail; waivers are inline `#trivy:ignore:<id>:exp:<date>` comments with a reason), fmt,
  `init -backend=false -lockfile=readonly` + validate for every root, tflint (+ AWS ruleset), the
  judge's cloud-init rendered, parsed and `bash -n`-checked.
- job `plan` (only when the variable `AWS_PLAN_ROLE_ARN` exists and the PR is not from a fork):
  OIDC → `cashflow-ci-plan` (ReadOnlyAccess minus every data read: no object, secret, parameter,
  log, image or decrypt reads) → `terraform plan` of `envs/demo`, posted as the job summary.
  **No apply in CI in 6.5.** The apply role exists for later (environment `aws-apply`).

The CI images job's repo-wide Trivy scan (HIGH/CRITICAL) also reads `infra/aws`; the same inline
waivers apply there.

## 6. What every resource costs (me-central-1, 10 Dec 2026)

| Resource | Price | Where |
|---|---|---|
| EKS cluster | $0.10 / h | demo |
| t4g.medium / t4g.large | $0.0408 / $0.0816 per h | demo nodes, judge / Karpenter |
| NAT gateway | $0.0528 / h + $0.0528 / GB | demo (one) |
| Public IPv4 (any, incl. Elastic IP) | $0.005 / h | NAT, judge, 6.6's ALB (2) |
| ALB | $0.028224 / h + $0.00896 / LCU-h | 6.6 |
| RDS db.t4g.micro / db.t4g.small | $0.019 / $0.038 per h | demo |
| RDS gp3 storage | $0.14 / GB-month | demo (20 GB) |
| ElastiCache cache.t3.micro (Valkey; no t4g in me-central-1) | $0.01584 / h | demo |
| EBS gp3 | $0.0968 / GB-month | node and judge volumes |
| EBS snapshot | $0.055 / GB-month | none by default |
| S3 Standard | $0.025 / GB-month | state, documents, backups |
| KMS key | $1 / key-month | bootstrap (2) |
| Secrets Manager | $0.40 / secret-month | demo (8, pro rata) |
| ECR storage | $0.10 / GB-month | bootstrap |
| Route 53 hosted zone | $0.50 / month | bootstrap (optional) |
| CloudWatch Logs ingestion | $0.63 / GB | EKS audit, RDS, flow logs (7-day retention) |
| AWS Budgets (monitoring) | free | bootstrap |

The demo's fixed $0.2904 / h: EKS 0.10 + nodes 0.0816 + node volumes 0.0080 + NAT 0.0528 +
its IPv4 0.005 + RDS 0.019 + RDS storage 0.0038 + Valkey 0.0158 + secrets 0.0044. A 6 h session
with 6.6's ALB (+$0.0472 / h), ~2 GB through the NAT and ~0.2 GB of logs: **~$2.26**. Partial
hours may bill as full hours (NAT, RDS minimum 10 minutes). Interface VPC endpoints are not
created: they cost per hour per AZ, more than a session's NAT data; the free S3 gateway
endpoint carries S3 and ECR layer traffic.

## 7. Teardown verification

`make aws-cost-check` (read-only Describe/List calls) prints what is kept on purpose (2 KMS
keys, the state bucket, the ECR repositories, the zone, and with `JUDGE=1` the judge box) and
lists as **STILL BILLABLE** anything else: EKS clusters, instances, NAT gateways, Elastic IPs,
unattached volumes, snapshots, interface endpoints, load balancers, RDS instances and manual
snapshots, ElastiCache, secrets, non-empty log groups, extra KMS keys, other buckets, and any of
our resources past its `expires` tag. Exit code 1 when the list is not empty.

Retiring the account (not a session): remove `prevent_destroy` in a reviewed PR, empty the ECR
repositories, destroy the bootstrap; KMS keys then wait 30 days before deletion.

## 8. Demo values vs production values

| Setting | Demo (default) | Production |
|---|---|---|
| NAT gateways | 1 (`one_nat_gateway_per_az = false`) | one per AZ |
| RDS | single-AZ, 1-day backups, deletion protection off, no final snapshot (`danger_*`) | `db_multi_az = true`, `db_backup_retention_days = 7`+, `danger_db_deletion_protection_off = false`, `danger_db_skip_final_snapshot = false`, a larger class |
| Valkey | 1 node, no snapshots | 2+ nodes, failover + multi-AZ, `cache_snapshot_retention_days >= 1` |
| S3 | `danger_force_destroy_buckets = true` | false, + Object Lock on backups |
| Secrets | deleted at once (`secrets_recovery_window_days = 0`) | 7-30 days |
| EKS API | public endpoint for one /32 + private | private only (VPN / SSM), or a small allowlist |
| Control-plane logs | audit | audit + authenticator (+ api when debugging) |

## 9. When something fails

| Symptom | Cause | Fix |
|---|---|---|
| `InvalidClientTokenId` / `UnrecognizedClientException` in me-central-1 | region not enabled | section 1 step 3 |
| `Refusing to run as the account ROOT user` | the CLI session is root | section 1 steps 4 and 6 |
| `VcpuLimitExceeded` | EC2 vCPU quota | section 1 step 5 |
| `REFUSED: ... needs CONFIRM=yes-i-accept-charges` | by design | read the printed cost, then add the phrase |
| `Error acquiring the state lock` | another run (or a killed one) holds the `.tflock` object | wait; if the other run is dead: `terraform force-unlock <id>` in that root |
| A secret name "is scheduled for deletion" | a secret created with a recovery window | `aws secretsmanager delete-secret --force-delete-without-recovery --secret-id <name>` |
| An add-on version "not supported" | AWS published new builds | `make aws-demo-up` prints the plan; pin the `addon_versions` output's values |
| Plan job: `AccessDenied` on a read | the plan role's data-read denies | intended for data; for a new resource type's `Describe*`, extend `ReadOnlyAccess` use, never the deny list |
