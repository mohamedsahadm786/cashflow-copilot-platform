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
kubectl get nodes -o wide        # 2 x m7i-flex.large Ready, amd64 (6.6)  (CloudShell's IP must be in api_cidr, or use the CI output)
aws eks list-pod-identity-associations --cluster-name cashflow-demo --query "associations[].[namespace,serviceAccount]" --output table
aws rds describe-db-instances --db-instance-identifier cashflow-demo-pg --query "DBInstances[0].[DBInstanceStatus,EngineVersion,DBInstanceClass]"
aws elasticache describe-replication-groups --replication-group-id cashflow-demo-cache --query "ReplicationGroups[0].[Status,TransitEncryptionEnabled,AuthTokenEnabled]"
```

If CloudShell has no `kubectl`, fetch the pinned one: `curl -fsSLo ~/bin/kubectl https://dl.k8s.io/release/v1.37.2/bin/linux/amd64/kubectl` and check it against `c04487523e7aa7d1493f7808174c899db93d7a9cf57531420cd76b9bd415f8f4` (`sha256sum`), then `chmod +x`. `kubectl` from CloudShell needs CloudShell's public address in `api_cidr` too (its address
changes per session: `curl -s checkip.amazonaws.com`); otherwise verify through the workflow's
outputs. **Destroy the same day**, then run `cost-check` (it exits non-zero if anything of ours
is left). 6.6: `down` deletes the cluster's PVCs (their EBS volumes) before the destroy and
sweeps any tagged leftover volume after it; the ALB and CloudFront are Terraform's. The full
6.6 session (the app at a public URL) is section 11.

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

**Resources past their `expires` tag** come from the Resource Groups Tagging API, whose index
keeps deleted resources for a while. Since P3-17 (21 Dec 2026) each one is looked up with a
read-only Describe/List call (EC2 `describe-tags`, EKS cluster/node group/add-on, RDS,
ElastiCache, Secrets Manager, KMS, CloudWatch Logs, load balancers / target groups): a deleted
one is counted on a "stale tag records" line under *Kept*, not as billable; a type it can't
check is still reported ("existence not checked"), to be safe.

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

## 10. The app on EKS: one-time tasks (6.6, ADR-042)

1. **Bootstrap re-run in CloudShell** (the apply role may now create the internal ALB, the
   CloudFront distribution + VPC origin and CloudFront's VPC-origin service-linked role): the
   section 2 command with `REF=main` after the 6.6 PR is merged. Plan: `~ aws_iam_role_policy
   ci_apply` (in place) only.
2. **GitHub environment secret** `OPENROUTER_API_KEY` in the environment `aws-apply`
   (*Settings → Environments → aws-apply → Add secret*; or
   `gh secret set OPENROUTER_API_KEY --env aws-apply`). Only the reviewed jobs see it; it is
   written into `cashflow/demo/app-env`, never printed.
3. **The first release** (images in ECR, signed with the KMS key):
   `gh workflow run ci.yml --ref main -f only=release` → open the run's summary, or run
   `scripts/release_digests.sh <run id>`: it prints
   - the `image:` block for `deploy/argocd/envs/eks-demo/cashflow.yaml` (tag + digest per image),
   - the KMS public key for `deploy/signing/cosign-kms.pub` and the `signing.publicKey` block
     of `deploy/helm/image-policy/values-eks-demo.yaml`.
   Put them in a **small PR** (CI never commits); `make helm-check` checks the two key copies
   are the same bytes. Until that PR, the eks-demo charts refuse to render (fail closed).
   The key alone, in CloudShell:
   `aws kms get-public-key --key-id alias/cashflow-signing --output text --query PublicKey | base64 -d | openssl pkey -pubin -inform DER -outform PEM`
4. A new release later = the same two steps (dispatch, small PR); Argo CD rolls it out within
   ~2 minutes of the merge. Each release keeps ~2.5 GB in ECR ($0.25/month; the lifecycle keeps
   the newest 15 tagged images per repository).
5. **Real systems (6.6 amendment): the GitHub environment `aws-apply` secrets**, copied from
   `.env` by `python scripts/set_aws_env_secrets.py` (values never printed):

   | Secret | What | Used by |
   |---|---|---|
   | `SF_CLIENT_ID`, `SF_CLIENT_SECRET` | the Salesforce **sync** app (client credentials, read-only integration user; docs/runbooks/salesforce.md) | the seed Job's crm-connect, sealed into the connection |
   | `SF_CONTRACT_DOMAIN` | the DE org's My Domain host (`<my-domain>.develop.my.salesforce.com`) | `crm-connect --domain` |
   | `GMAIL_WEB_OAUTH_CLIENT_ID`, `GMAIL_WEB_OAUTH_CLIENT_SECRET` | a **Web application** OAuth client (Google Auth Platform → Clients → Create → *Web application*; the laptop's Desktop client can't redirect to the cloud). Put both lines in `.env` first | the app's Settings → Mailbox |
   | `GMAIL_PUSH_SERVICE_ACCOUNT` | the push subscription's service account (docs/runbooks/gmail.md step 1.6) | the webhook's OIDC check |
   | `GMAIL_PUBSUB_TOPIC` | `projects/<project-id>/topics/gmail-push` (optional: the Connect form's default) | Settings → Mailbox |

   The Web client's consent screen keeps the same test user (the AR mailbox) and adds the scope
   `https://www.googleapis.com/auth/gmail.send` next to `gmail.readonly` (Data access). Empty
   secrets are reported by `up` and are not fatal: no Salesforce login = "CRM off" in the seed's
   log; no Web client = Settings → Mailbox says "no Google OAuth client configured".
   `GMAIL_PUSH_AUDIENCE` is **not** a secret on EKS: it is each session's `<app URL>/webhooks/gmail`.
6. **No Odoo preparation:** Odoo 19 runs in the cluster (namespace `odoo`, on the same RDS) and
   sets itself up each session (Terraform generates its admin password and both API keys into
   `cashflow/demo/odoo-admin`).

## 11. A 6.6 session: the app at a public URL

| Step | How | Notes |
|---|---|---|
| 0. RAM / credit | settings.aws.com | a 6 h session ≈ $2.94 |
| 1. release (only if the code changed) | section 10 step 3 | then merge the digest PR |
| 2. up | aws-apply `up`, env demo, `yes-i-accept-charges`, `hours`, `api_cidr` = your /32 | ~60-90 min: Terraform (CloudFront ~10-15 min), then Argo CD waits wave by wave |
| 3. check | the job summary's URL | sign in as `admin@<tenant domain>` (corpus/master_data.json) |
| 3a. Google, this session (~3 min) | below, "The morning Google steps" | the CloudFront host is new each session |
| 3b. connect Gmail | the app → Settings → Mailbox → Connect with Google | sign in **as the mailbox**, allow read + send |
| 3b'. connect the e-mail sender (6.6d) | `<app>/platform` → sign in as staff → E-mail sender → Connect with Google | sign in as the Gmail account platform e-mails come from, allow **send** only. Every session: the database is new. Until then invitations show a link to copy and password-reset e-mails are not sent (the form still answers normally) |
| 3c. Odoo | the summary's Odoo URL, user `admin`, password: `aws secretsmanager get-secret-value --secret-id cashflow/demo/odoo-admin --query SecretString --output text` (key `password`) | the credit note the saga makes appears under Invoicing → Credit Notes |
| 4. secrets (only to change them) | aws-apply `secrets` (`rotate` yes = new JWT pair + demo password) | after a rotate: restart the app's pods (Argo CD UI or kubectl) |
| 5. down | aws-apply `down`, `yes-destroy` | PVCs first (the runner's /32 joins the allowlist for that), then destroy, then the volume sweep |
| 6. cost-check | aws-apply `cost-check` | "Nothing of ours is billable that shouldn't be." |

What `up` does after Terraform: `gitops_values` → `var/aws/infra.json` (the runner only) →
`cashflow/demo/{app-env, jwt, demo, salesforce, gmail}` → the seed inputs to
`s3://<documents>/seed/` → Argo CD 3.6.2 + the eks-demo root → wait (every Application Synced +
Healthy; on failure the job prints the Applications, events, failing pods' logs (cashflow,
odoo, temporal, ...) and Kyverno's verdicts) → the app URL, Odoo's URL and this session's two
Google values in the summary (6.6d: three) → **always** the runner's /32 out of the EKS allowlist.

Inside the cluster, in waves: ... → Temporal (5) → **Odoo (6)**: its init container installs
`base`, the Rimalcrest company, `account` + `l10n_ae` and the integration user + the two API
keys from Secrets Manager (first time ~5-10 min; the Deployment turns Healthy after it) →
**the app (7)**: migrations, then the seed Job (`cashflow.demo.cloud_seed`): 1/4 the corpus
customers + 100 invoices + payments into Odoo, 2/4 the tenant with its **real** Odoo connection
(key sealed with KMS) and the first ERP sync from Odoo, documents, bank files, matching, 3/4
Salesforce (`crm-connect … CURRENCY=AED` + one CRM sync, when the login is set), 4/4 every
tenant's Temporal schedules (ERP sync, CRM sync, bank poll, collections scan).

### The morning Google steps (each session: the CloudFront host is new)

The `up` summary prints the values; `<app>` = `https://<id>.cloudfront.net`.

1. **OAuth client** (console.cloud.google.com → Google Auth Platform → Clients → the *Web
   application* client → Authorized redirect URIs → Add URI), **two** URIs:
   `<app>/api/v1/connections/gmail/callback` (the tenant mailbox) and
   `<app>/api/v1/platform/mailbox/callback` (6.6d, the platform e-mail sender) → Save.
   (Remove yesterday's; Google may take a few minutes to apply.) The consent screen must list
   the `gmail.send` scope (it already does for the tenant mailbox); `openid` and `email` are
   non-sensitive scopes.
2. **Push subscription** (Cloud Shell in the Google project; endpoint and audience identical):
   ```bash
   U=<app>/webhooks/gmail
   gcloud pubsub subscriptions modify-push-config gmail-push-to-webhook \
     --push-endpoint="$U" \
     --push-auth-service-account=<GMAIL_PUSH_SERVICE_ACCOUNT> \
     --push-auth-token-audience="$U"
   ```
3. **Connect** (the app, as `admin@…`): Settings → Mailbox → the mailbox address (+ the topic
   if not prefilled) → *Connect with Google* → sign in as the mailbox → allow *read* and *send*
   → back on Settings: "Mailbox connected. It reads new mail and sends approved replies."
   The mail sync and watch-renewal schedules are made at once (`schedules=pending` in the
   address = Temporal was unreachable: the next seed run makes them).

4. **E-mail sender** (6.6d; `<app>/platform`, as a platform admin): E-mail sender → *Connect
   with Google* → sign in as the sending Gmail account → allow *Send email on your behalf* →
   back on `/platform`: "E-mail sender connected." and "Sending as <address> (0 of 400
   today)". Test: sign out, "Forgot password?" with your staff e-mail → the reset e-mail
   arrives from "Cashflow Copilot". A wrong account? Connect again (one row, replaced).
   `?mailbox=refused&reason=scope` = Google granted more or less than send-only (an old
   grant: remove the app at myaccount.google.com/permissions, connect again).

Check: `curl -s -o /dev/null -w "%{http_code}\n" -X POST <app>/webhooks/gmail` → **401** (a push
without Google's token); 404 = the push settings are missing. A Testing-status consent lasts 7
days, longer than any session.

Checks (CloudShell; your laptop's kubectl needs your /32, which is the allowlist):

```bash
export AWS_REGION=eu-north-1 AWS_DEFAULT_REGION=eu-north-1
# The demo users' password (never in a log):
aws secretsmanager get-secret-value --secret-id cashflow/demo/demo --query SecretString --output text
# CloudFront and the ALB targets:
aws cloudfront list-distributions --query "DistributionList.Items[].[DomainName,Status]" --output table
aws elbv2 describe-target-health --target-group-arn "$(aws elbv2 describe-target-groups --names cashflow-demo-web --query 'TargetGroups[0].TargetGroupArn' --output text)"
```

With kubectl (from your /32): `kubectl -n argocd get applications`, `kubectl -n cashflow get pods,externalsecrets,targetgroupbindings`,
`kubectl -n cashflow logs job/cashflow-seed`, `kubectl -n cashflow logs job/cashflow-db-bootstrap`.
The Argo CD UI: `kubectl -n argocd port-forward svc/argocd-server 8444:443`, user `admin`, password
`kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d`.

**Re-run the seed** (it changes nothing when the tenant exists): sync the `cashflow` Application
again (Argo CD UI → cashflow → Sync, or `kubectl -n argocd patch application cashflow --type merge -p '{"operation":{"sync":{}}}'`).
To start from empty data, the next session starts with a new RDS anyway (`down` + `up`).

**Private repository later:** register the 6.3 read-only deploy key (`make argocd-repo-key`),
create the repository Secret in `argocd`, and run the deploy step with `--git github` and the SSH URL.

**Real systems on EKS (6.6 amendment):** `APP_ENV=prod` still refuses every fake (fake ERP,
fake mailbox, fake CRM, mock ASP), so the demo runs on real ones: the in-cluster **Odoo 19**
(payments and credit notes are written to it; see them in Odoo's UI), the **Salesforce DE org**
(sales holds), **real Gmail** (mail read through push + the 15-minute sync; approved replies
**sent** through `users.messages.send`, still only after approval, within the role limits,
maker-checker, the allowlist and the daily caps). **Not real: e-invoicing.** Accredited UAE ASPs
contract only with UAE-licensed businesses; prod refuses the mock ASP, so e-invoice submission
and MLS status do not run on EKS (the laptop's mock-ASP demo stays the proof of that flow).
The scheme the api sees is `http` (the ALB listener); URLs come from `PUBLIC_WEB_URL`, cookies
are always `Secure`. Odoo likewise sees `http` from the ALB (it redirects once through
CloudFront's HTTPS redirect); its links use the frozen `web.base.url` = its CloudFront URL.

## 11b. Onboarding a customer from the UI (6.6c, ADR-043)

Nothing here needs the CLI, kubectl or a Make target: a company is created in the platform
console, its admin joins from an invitation link, and connects everything in Settings.

**Its own Odoo books (P2-15, 21 Dec 2026).** The demo Odoo serves the seeded `rimalcrest`
database **and** a spare empty one, `company2` ("Demo Company 2 LLC", the list in
`deploy/argocd/envs/eks-demo/apps.yaml`; its first set-up adds ~5-10 min to `up`). For the
second company: open `<odoo URL>/web/login?db=company2`, sign in as `admin` (the same
password, Secrets Manager `cashflow/demo/odoo-admin`), add a customer + an invoice (and the
customer's contact), make an API key (avatar → Preferences → Account Security → New API Key),
then in the company's Settings → Connections → Odoo: the same URL, **database `company2`**,
user `admin`, that key. Nothing of Rimalcrest's books is visible there, and a credit note it
posts lands in `company2` only.

### Platform e-mails: the Gmail sender now, SES later (6.6d)

Platform e-mails (invitations, password-reset links, "your password was changed") leave from
the **Gmail sender** connected in `/platform` each session (section 11, Google step 4;
`PLATFORM_MAILER=gmail` is the eks-demo default). Limits: 400 a day (Gmail allows a personal
account about 500); every send and refusal is in the platform audit log (recipient domain
only). Not connected: invitations show their one-time link ("No e-mail was sent: give … this
one-time link yourself"); "Forgot password?" still answers normally but nothing is sent.

**Why not SES with the Gmail address:** DMARC passes only when the From domain is aligned
with SPF or DKIM; SES sends from amazonses.com and signs with its own domain, so a From
@gmail.com fails, and Google's sender guidelines say not to impersonate Gmail From headers.
SES needs a domain of our own.

**SES later (the switch path; not needed for the demo):**
1. Buy a domain; delegate the bootstrap's Route 53 zone (`domain_name`, section 2).
2. An SES **domain** identity with Easy DKIM in `infra/aws/bootstrap/ses.tf` (today it holds
   an optional e-mail identity, `ses_sender_email`, empty = none), its 3 DKIM CNAMEs and a
   DMARC record in the zone; bootstrap re-run in CloudShell (section 2) with
   `SES_SENDER_EMAIL=noreply@<domain>` (give the same value on every later re-run, or the plan
   removes the identity).
3. GitHub variable `SES_SENDER_EMAIL` (env `aws-apply`) = the same address: the next `up`
   reads the identity (`envs/demo/ses.tf`, a data source: the plan stops with "couldn't find
   SESv2 Email Identity" if the bootstrap has none), grants the app `ses:SendEmail` From that
   address only, and renders `PLATFORM_MAILER=ses`.
4. **Sandbox:** a new account sends only TO verified addresses (200 a day, 1 a second) until
   SES console → Account dashboard → **Request production access** (use case
   "transactional: account invitations and password resets").

Bootstrap IAM (6.6d): the apply role's `EnvSesIdentity` statement now only reads identities
(`ses:GetEmailIdentity`, `ses:ListTagsForResource`). Nothing to re-run for the Gmail sender.

### The platform console: the first platform admin (once per environment)

1. Read the one-time setup token in CloudShell (it is new each `up` / `secrets` run, and works
   only while no platform admin exists):
   `aws secretsmanager get-secret-value --secret-id cashflow/demo/app-env --query SecretString --output text | python3 -c "import json,sys; print(json.load(sys.stdin)['PLATFORM_BOOTSTRAP_TOKEN'])"`
2. Open `<app URL>/platform` → "Set up the first platform admin": the token, your name, your
   staff e-mail, a password (15+ characters).
   Afterwards the setup is closed for good (a second try answers "setup refused").
3. **Have an authenticator app on your phone** (Google Authenticator, Microsoft Authenticator
   or similar; P3-22a, ADR-045). Right after the setup: "Set up your authenticator app" →
   Show my set-up key → add an account in the app with that key (time-based), or tap the
   link on the phone → **save the 10 recovery codes** (password manager) → tick "I saved the
   recovery codes" → type the app's 6-digit code → Finish. Every later staff sign-in is
   e-mail + password, then the app's code. Within 5 minutes of the password, or sign in again.
   - 5 wrong codes lock the staff MFA for 15 minutes ("Too many wrong codes"): wait.
   - Lost phone: "Lost your phone? Use a recovery code" (each works once). Lost both: another
     platform admin uses Staff → Reset MFA. With only one admin, the database is new each
     session anyway (`up`): run the setup again with the new token.

### Live test for the next session: Company #2, end to end

| # | Where | What | Expect |
|---|---|---|---|
| 1 | `<app URL>/platform` | Create company: name `Harborline Trading LLC`, code `harborline`, AED, residency `uae_managed`, first admin = a second mailbox of yours | "Harborline Trading LLC was created" + the e-mail sent, or the one-time link (copy it) |
| 2 | a private browser window | open the link | "Join Harborline Trading LLC", the e-mail and role shown; the address bar loses `#token=…` |
| 3 | same | a password (15+), again, "Set password and sign in" | the dashboard with **Getting started** (ERP, first sync, bank account, mailbox, team) |
| 4 | Settings → Connections → Odoo | URL: the summary's Odoo URL (`https://<odoo id>.cloudfront.net`) **or** `http://odoo.odoo.svc.cluster.local:8069` (allowed inside the cluster by `CONNECTOR_PRIVATE_HOSTS`); database `rimalcrest`; an API key (below) → **Test connection** | "✓ Connected as …"; a wrong key says "Odoo refused the API key", a wrong database "no database with that name" |
| 5 | same | **Save**, then **Sync now** | "Started: running …"; after the worker's run the last sync time shows; Getting started ticks ERP + first sync |
| 6 | Settings → Bank accounts | add `AE070330000110123456001` (the first IBAN of `corpus/master_data.json`: unique per company, so Rimalcrest having it too is fine) | 201 |
| 7 | Review queue → Upload | one corpus MT940 file | lines matched against Harborline's own copy of the invoices |
| 8 | **Isolation check** | sign in as Rimalcrest's admin in another window; compare | each company sees only its own customers, invoices, bank lines, audit log; Harborline's audit log starts with `user.invited`, `tenant.created` (actor: platform); a platform token on `/api/v1/invoices` is 401 |
| 9 | Settings → Users | invite a colleague as analyst; change a role; deactivate them | "Invited" then "Active"; a deactivated user's session ends at its next refresh |

**The API key for step 4:** the integration user's key, in CloudShell:
`aws secretsmanager get-secret-value --secret-id cashflow/demo/odoo-admin --query SecretString --output text | python3 -c "import json,sys; print(json.load(sys.stdin)['connector_key'])"`
(or sign in to Odoo as that user → Preferences → Account Security → New API key). A second database is not possible in the cluster (the
`odoo` database role has no CREATEDB, by design), so Company #2 reads the same `rimalcrest`
database with its own key: that still proves the point, because Harborline's copy lives in
Harborline's rows only. A truly separate set of customers needs a second Odoo (a customer's
own, reachable over https) or a second Odoo company whose integration user may see only it.

### Claude (claude.ai, Desktop, mobile): the connector, click by click

Labels as on claude.com/docs/connectors/custom/remote-mcp (18 Dec 2026); check if renamed.

1. claude.ai → **Settings → Connectors** (Team / Enterprise: an owner adds it under
   Organization settings → Connectors) → **Add custom connector**.
2. Name `Cashflow Copilot`, URL **`<app URL>/mcp`**.
3. **Advanced settings:** either leave it on automatic registration (Claude registers itself
   through our `/api/v1/oauth/register`: the callback host `claude.ai` is on the allowlist), or
   "Your own OAuth client" with client ID **`claude-ai`** and the secret blank (a confidential
   client only if the operator set `MCP_CLIENT_SECRET_HASHES`). This can't be changed later:
   remove and re-add the connector to switch.
4. **Add** → **Connect** → our sign-in page (company code + e-mail + password, or SSO) → the
   consent page ("Claude wants to access your receivables", the redirect host `claude.ai`) →
   **Allow** → back in Claude, connected.
5. Ask: "What's overdue for TechMart?" A tenant admin can switch Claude off in Settings →
   AI apps: the next question is refused and the consent page says it is switched off.

### ChatGPT: a developer-mode connector, click by click

Labels as on developers.openai.com/apps-sdk (18 Dec 2026); check if renamed.

1. ChatGPT → **Settings → Apps & Connectors → Advanced settings → Developer mode** on (a
   workspace admin may have to allow it).
2. **Create** (connector / app): name `Cashflow Copilot`, MCP server URL **`<app URL>/mcp`**,
   authentication **OAuth**. ChatGPT reads our metadata, registers itself (its callback
   `https://chatgpt.com/connector_platform_oauth_redirect` is pre-registered too, as client
   `chatgpt`, and on the registration allowlist).
3. Sign in on our page → consent → **Allow** → back in ChatGPT; ask about overdue invoices.

If a connector says it can't reach the server: Anthropic and OpenAI connect from the
internet; the CloudFront URL is public, and `/.well-known/oauth-protected-resource` (mcp pods)
and `/.well-known/oauth-authorization-server` + `/api/v1/oauth/*` (api, through web's nginx)
are routed by the existing ALB rules: nothing to add.

## 12. Adding a domain later (no rebuild)

With a domain the morning Google steps go away: the redirect URI and the push endpoint are
registered once for `https://app.example.com` (the same names every session).

1. An **ACM certificate in us-east-1** (CloudFront reads certificates only there) for e.g.
   `app.example.com`, validated by DNS.
2. The envs/demo variables `app_domain_aliases = ["app.example.com"]` and
   `app_certificate_arn = "<the certificate ARN>"` (from CloudShell / a laptop: `terraform.tfvars`;
   from the workflow: a small change passes them from GitHub repository variables into
   `aws_infra.py up`, the way `EKS_ADMIN_ARNS` is passed today) → `up`: the distribution gets the alternate
   name and TLSv1.2_2021; `app_url` / `gitops_values.appUrl` become `https://app.example.com`,
   and Argo CD rolls the app's URL settings.
3. DNS: a CNAME (or a Route 53 alias in the bootstrap's zone) `app.example.com` → the
   distribution's `*.cloudfront.net` name.
4. Production hardening that comes with a domain: an ACM certificate on an HTTPS listener of the
   ALB and `origin_protocol_policy = "https-only"` on the VPC origin; AWS WAF (managed common
   rules) and CloudFront access logs to a dedicated bucket (the Trivy waivers AVD-AWS-0010 /
   0011 / 0054 then go).
