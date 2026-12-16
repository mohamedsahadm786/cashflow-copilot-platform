# Lesson 05b: Cloud architecture from zero

> **Goal of this lesson:** start from "AWS and Azure are two companies that rent servers" and end up understanding our full cloud setup:
> - regions, VPC, managed databases, storage, keys
> - ECS vs EKS vs AKS, and Kubernetes itself
> - Helm, Karpenter, KEDA
> - Terraform (what, why, who makes it, alternatives)
> - CI/CD, GitHub Actions, GitOps and ArgoCD
> - supply-chain security
> - disaster recovery across two clouds
> - **how to use free credits without a surprise bill**
>
> For every tool: **what it is, who makes it, the problem it solves, the alternatives, and why we chose it.** Real-world examples throughout.
>
> Prices and free-credit rules change. Every number marked *(check)* must be re-checked on the official pricing page before you spend money.

---

## Part A: What "the cloud" really is

### A1. The cloud = renting someone else's data center
AWS (Amazon Web Services) and Microsoft Azure own giant buildings full of computers, called **data centers**. You rent pieces of them by the hour, through a website or an API.

There are **three levels of renting**. Think of food:

| Level | Food analogy | Cloud name | Example | You manage |
|---|---|---|---|---|
| Rent the bare kitchen | Rent a kitchen, bring your own chef | **IaaS** (Infrastructure as a Service) | A virtual machine: AWS **EC2**, Azure **Virtual Machines** | The operating system, updates, the software, everything |
| Rent a kitchen **with** staff for some jobs | Kitchen plus a dishwasher team | **PaaS** (Platform as a Service) | Managed Postgres: AWS **RDS**, Azure **Database for PostgreSQL** | Only your data and settings. They patch, back up and fail over |
| Order ready food | Order from a restaurant | **SaaS** (Software as a Service) | Gmail, Salesforce, **Cashflow Copilot itself** | Nothing; you just use it |

**Our rule:** use **managed (PaaS)** services for the hard, boring, dangerous things (the database, storage, keys), and run **our own code** in containers on Kubernetes.

### A2. Regions and availability zones: where the computers physically are
- A **region** is a geographic area with several data centers. For example:
  - **AWS `me-central-1`** = UAE region
  - **Azure UAE North** = Dubai
  - **Azure UAE Central** = Abu Dhabi
- An **availability zone (AZ)** is one or more separate data centers inside a region, with its own power and network. `me-central-1` has 3 AZs.
- **Why it matters:**
  - **Residency:** UAE customers (especially banks and government) want data **inside the UAE**. So we pick UAE regions.
  - **Survival:** spread your app across 3 AZs, and one AZ burning down doesn't stop you.
  - **The March 2026 lesson:** drone strikes hit **2 of the 3** AZs of `me-central-1` (research, section F). Multi-AZ wasn't enough, which is why we also have a **second cloud** (Azure UAE North) for disaster recovery.

### A3. Correction: RunPod is not part of AWS
You wrote "if we want a GPU server, we use RunPod in AWS". Let's fix that:

| Provider | What it is | GPUs | UAE region? | Good for |
|---|---|---|---|---|
| **AWS** | Full cloud (hundreds of services) | EC2 **G** and **P** instances (e.g. g6 = NVIDIA L4, p5 = H100) | Yes (`me-central-1`), but which GPU types exist there must be *(checked)* | Production, enterprise customers |
| **Azure** | Full cloud | **NC / ND** series VMs | UAE North / Central *(check GPU availability)* | Production, Microsoft-heavy customers |
| **RunPod** | A **separate company**: a GPU-only cloud | Many GPU types, often cheaper, per-second billing | No | Learning, experiments, fine-tuning on **synthetic** data |
| Also: Lambda, Vast.ai, Modal, Google Colab, Kaggle | GPU clouds / notebooks | Varies | No | Learning, cheap experiments |

**For us:**
- **Customer data** may only touch AWS / Azure UAE regions (residency).
- **Learning and fine-tuning on synthetic data** can use Colab, Kaggle or RunPod, whichever is cheapest.
- The **interview proof** ("GPU node pool on Kubernetes, scale to zero") must be on **EKS or AKS**, because that's the skill job posts ask for.

---

## Part B: The building blocks, AWS vs Azure side by side

Every cloud offers the same basic Lego pieces with different names. Learn the **idea** once, then the two names.

| Idea | Analogy | AWS name | Azure name | Our use |
|---|---|---|---|---|
| Private network | Your company's private compound with gates | **VPC** (Virtual Private Cloud) | **VNet** (Virtual Network) | Everything lives inside; the database is **never** reachable from the internet |
| Subnets | Buildings inside the compound: public lobby vs private offices | Public / private subnets | Subnets | Load balancer in public; app and DB in private |
| Virtual machine | A rented computer | **EC2** | **Virtual Machines** | The worker nodes of Kubernetes |
| Managed Postgres | A database with a full-time expert attached | **RDS for PostgreSQL** | **Azure Database for PostgreSQL – Flexible Server** | Our main database |
| Object storage | An infinite, cheap warehouse of files | **S3** | **Blob Storage** | Bank files, contract PDFs, backups, lakehouse |
| Container registry | A shelf for Docker images | **ECR** | **ACR** | Our built images |
| Managed Kubernetes | Hired manager for your food-truck fleet | **EKS** | **AKS** | Runs our containers |
| Encryption keys | A master key in a bank vault | **KMS** | **Key Vault** (keys) | Encrypts the DB, files and customer credentials |
| Secrets | A locked drawer for passwords | **Secrets Manager** | **Key Vault** (secrets) | DB passwords, API keys |
| Identity and permissions | Staff ID cards and door access | **IAM** | **Entra ID** + RBAC | Who/what may do what |
| Load balancer | The receptionist sending visitors to free desks | **ALB / NLB** | **Application Gateway / Load Balancer** | Public entry to the app |
| Outbound internet for private machines | A guarded exit gate | **NAT Gateway** | **NAT Gateway** | Lets private nodes download images *(a cost trap, see Part J)* |
| Monitoring | CCTV | CloudWatch | Azure Monitor | Basics; our main stack is Grafana (ADR-020) |
| Budgets | A spending alarm | **AWS Budgets** | **Cost Management budgets** | AWS (as built, 6.5b): alerts at $10 / $40 / $80 of **gross** spend (credits excluded, or the alarm reads $0 while the credit pays) |

**Real-world note:** UAE job posts are split almost evenly between AWS and Azure (29 vs 30 in our tally of 75 posts). Banks and government lean toward Azure (Microsoft relationships, Core42/G42); startups and e-commerce lean toward AWS. Knowing both, with one mapping table like this, is a real advantage.

---

## Part C: How to run containers in the cloud (ECS vs EKS vs AKS vs others)

From lesson 04 you know our app is a set of containers. In the cloud, **who runs them?** Five options, simplest first:

| Option | What it is | Made by | Good | Bad |
|---|---|---|---|---|
| **1. One VM + Docker Compose** | Rent one EC2 machine and run `docker compose up` on it | You | Cheapest, simplest | One machine = one point of failure; no auto-scaling; manual updates |
| **2. Serverless functions** (AWS Lambda, Azure Functions) | Upload a function; it runs per request | AWS / Microsoft | Pay per call, zero servers | Bad fit for long workers, Temporal and Kafka consumers |
| **3. ECS (Elastic Container Service), usually with Fargate** | AWS's **own** container runner. **Fargate** means you don't even see the servers | AWS | Much simpler than Kubernetes; very common in AWS-only companies | **AWS only.** Its config doesn't work anywhere else |
| **4. Azure Container Apps** | Azure's simple container runner (the ECS-like option) | Microsoft | Simple | **Azure only** |
| **5. Kubernetes**, managed: **EKS** (AWS) / **AKS** (Azure) | The open-source standard for running containers; the cloud runs the hard "brain" part for you | Kubernetes is open source (from Google, now CNCF); EKS/AKS are the clouds' managed versions | **The same setup works on AWS, Azure, Google Cloud and a customer's own data center** | Steeper learning curve; more moving parts |

### Why we chose EKS + AKS (and when ECS would be right)
- Our **BYOC** promise: "we install inside **your** cloud, AWS **or** Azure". With ECS we'd need a second, totally different setup for Azure. With Kubernetes, **one Helm chart** (Part D) installs on both.
- Kubernetes appears in **every** UAE DevOps/platform job post we checked.
- **Honest trade-off (ADR-011):** if BYOC turned out to be unneeded, the right answer for a SaaS-only startup would be **ECS Fargate**, and we'd say so. Saying that in an interview is a sign of maturity.

---

## Part D: Kubernetes, just enough

### D1. The core idea: you describe what you want; Kubernetes makes it so
You don't say "start a container on machine 3". You say:
> "I want **3 copies** of `cashflow-api:v1.4`, each with 512 MB of RAM, reachable at `api.cashflow.ae`."

Kubernetes then **keeps it that way, forever**: a copy crashes → it starts a new one; a machine dies → it moves the copies elsewhere. This is called the **desired state**.

### D2. The words
| Word | Meaning | Food-truck version |
|---|---|---|
| **Cluster** | The whole Kubernetes system | The festival grounds |
| **Control plane** | Kubernetes' brain (stores the desired state, makes decisions). **EKS/AKS run this for you** | The festival manager's office |
| **Node** | One machine (a VM) that runs containers | One parking spot with power |
| **Pod** | The smallest unit: one container (sometimes a few tightly linked ones) | One food truck |
| **Deployment** | "Keep N copies of this pod running, and update them gradually" | "Always keep 3 biryani trucks open" |
| **Service** | A stable internal address for a group of pods | The festival map sign "Biryani →" |
| **Ingress** | The front gate: routes internet traffic to services, handles HTTPS | The main entrance with a guard |
| **Namespace** | A folder to separate things | Zones of the festival |
| **ConfigMap / Secret** | Settings / passwords given to pods | The instructions envelope / locked envelope |
| **Node pool** | A group of similar nodes (e.g. normal ones, GPU ones) | Normal parking vs the special refrigerated parking |
| **Operator** | A robot admin for complex software (e.g. **Strimzi** for Kafka) | A specialist manager just for the ice-cream trucks |

All of this is written in **YAML files** ("manifests").

### D3. Helm: the package manager for Kubernetes
Our app needs ~20 YAML files (Deployments, Services, Ingress, ConfigMaps…), and the values differ between laptop, AWS and Azure.

**Helm** (open source, CNCF) bundles them into one **chart**: templates plus one `values.yaml` per environment.
```
helm install cashflow ./deploy/helm/cashflow -f values-aws.yaml
helm install cashflow ./deploy/helm/cashflow -f values-azure.yaml
```
Same chart, different values. **This chart is our BYOC product.** It's what a customer's IT team installs.

Like `apt` or `pip`, but for whole applications on Kubernetes. Kafka (Strimzi), Temporal and vLLM all also come as Helm charts.

### D4. Scaling: Karpenter and KEDA
Two different "grow and shrink" problems:

| Tool | Scales | Made by | Example |
|---|---|---|---|
| **KEDA** (Kubernetes Event-Driven Autoscaling) | **Pods**, based on real work waiting: queue depth, Kafka lag, even **down to zero** | Microsoft + Red Hat, now CNCF | 2,000 bank lines waiting in Temporal → start 8 worker pods. Nothing to do → 0 vLLM pods |
| **Karpenter** | **Nodes (machines)**: when pods can't fit, it rents the right-size machine within seconds; removes empty ones | Created by AWS, open source (Azure uses it too, as AKS Node Auto-Provisioning) | KEDA wants a vLLM pod → no GPU machine exists → Karpenter rents one → later, idle → returns it |

Together they give **"GPU scale-to-zero"**: the expensive GPU machine exists only while there's AI work. Phase 8.2b proves it with a measured cold-start time.

### D5. On the laptop: k3d
**k3d** runs a small Kubernetes (k3s) **inside Docker** on your laptop. It's free and lets you practise Helm and ArgoCD without spending a dirham (the `k3d` profile, ~4–5 GB RAM). Everything is learned locally first; the cloud is only for the final proof.

---

## Part E: Terraform. Building the cloud with code

### E1. The problem
To run our app on AWS you need to create, in the right order with the right settings:
- a VPC and subnets, a NAT gateway;
- an EKS cluster and node pools;
- an RDS database, S3 buckets, KMS keys, ECR;
- IAM roles, budgets…

That's **about 60 resources**. Doing it by clicking in the web console (people call this **"ClickOps"**):
- takes hours, and you'll forget a setting;
- can't be **reviewed** by a colleague;
- can't be **repeated** exactly for Azure, or for a customer;
- and, worst for us, you can't **delete everything cleanly** after a demo, so forgotten pieces keep billing you.

### E2. The idea: Infrastructure as Code (IaC)
Write the infrastructure in **text files**, keep them in **Git**, and let a tool create, change and delete the real cloud resources to match.

### E3. What Terraform is
- **Terraform** is the most widely used IaC tool.
- It's made by **HashiCorp**, a separate company (owned by IBM since 2025). **It is not made by AWS or Azure.** It talks to them through **providers**: plugins like `aws` and `azurerm`, plus `kubernetes`, `helm`, `github` and thousands more.
- You write files in **HCL** (HashiCorp Configuration Language). Example:

```hcl
resource "aws_s3_bucket" "bank_files" {
  bucket = "cashflow-demo-bank-files"
}

resource "aws_db_instance" "main" {
  engine            = "postgres"
  instance_class    = "db.t4g.micro"
  allocated_storage = 20
  storage_encrypted = true
  # ...
}
```

### E4. The four commands you'll use
| Command | What it does | Analogy |
|---|---|---|
| `terraform init` | Downloads the providers | Getting your tools out |
| `terraform plan` | **Shows** what it would create, change or delete. Changes nothing | The architect shows you the drawing before building |
| `terraform apply` | Does it for real | Build it |
| `terraform destroy` | **Deletes everything it created** | Demolish it, leaving nothing behind |

`destroy` is **why Terraform protects your free credits**: build for a 2-hour demo session, then destroy, and the meter stops. No forgotten NAT gateway billing you for a month.

### E5. State: Terraform's memory
Terraform keeps a **state file** listing everything it created, so it knows what to change or delete.
- On a team (and in CI), the state lives in **remote storage with a lock**: an S3 bucket (or Azure Storage), so two people can't change the same infrastructure at once.
- The state can contain secrets, so it's encrypted and private.
- **Never** edit cloud resources by hand that Terraform manages; the state and reality would disagree ("drift").

### E6. Modules: reusable blocks
We write **modules** (`infra/terraform/modules/network`, `.../eks`, `.../rds`…) and combine them per environment (`infra/terraform/envs/aws-demo`, `envs/azure-dr`). Like functions in code.

### E7. Alternatives and why Terraform
| Tool | Made by | Clouds | Language | Note |
|---|---|---|---|---|
| **Terraform** | HashiCorp (IBM) | All | HCL | Most job posts, biggest community. License changed in 2023 (BSL) |
| **OpenTofu** | Linux Foundation (a fork of Terraform after the license change) | All | HCL | Nearly identical commands; good to mention |
| CloudFormation / AWS CDK | AWS | **AWS only** | YAML / TypeScript, Python | Native to AWS |
| Bicep / ARM templates | Microsoft | **Azure only** | Bicep | Native to Azure |
| Pulumi | Pulumi | All | Real code (Python, TypeScript) | Nice for developers, smaller job demand |
| Clicking in the console | — | — | — | Fine for exploring, never for real systems |

**We picked Terraform** because we use **two clouds** (CloudFormation and Bicep each cover one) and it's the most requested IaC tool in UAE job posts. Everything you learn transfers directly to OpenTofu.

**Real world:** companies keep an `infra` repository. Engineers change a `.tf` file, open a pull request, CI posts the `terraform plan` output as a comment, a senior reviews "this will create 2 and delete 1", and after approval it's applied. **That exact flow is our phase 6.5.**

---

## Part F: CI/CD, GitHub Actions, GitOps and ArgoCD

### F1. CI and CD: two halves
| | CI: Continuous **Integration** | CD: Continuous **Delivery/Deployment** |
|---|---|---|
| Question | "Is this code change good?" | "How does the good code get onto the servers?" |
| Steps | Run lint, type checks, tests and **AI evals**; build the Docker image; scan it; push it to the registry | Update the running app in the cluster, safely, with a way to roll back |
| Our tool | **GitHub Actions** | **ArgoCD** |

So: **ArgoCD is the CD half of CI/CD.** It doesn't run tests or build images. It **deploys**.

### F2. GitHub Actions (CI)
- Made by **GitHub (Microsoft)**. Free for public repositories (and a monthly quota for private ones).
- A YAML file in `.github/workflows/` says: "on every pull request, run these steps on a fresh machine".
- Alternatives: GitLab CI, Jenkins (old, self-hosted, still common in UAE banks), Azure DevOps Pipelines, CircleCI.

### F3. Two ways to do CD: push vs pull
**Push (the old way):** at the end of CI, GitHub Actions logs into the cluster and runs `helm upgrade`.
- CI needs **admin keys** to your production cluster, which is dangerous if CI is ever hacked.
- If someone changes the cluster by hand, nobody notices. The cluster and Git slowly **drift** apart.

**Pull = GitOps (the modern way):**
- **Git is the single source of truth** for what should run.
- A robot **inside the cluster** watches the Git repository and **pulls** changes in: "Git says `cashflow-api:v1.5`; the cluster runs v1.4 → update."
- If someone changes the cluster by hand, the robot notices the **drift** and puts it back to what Git says.

### F4. ArgoCD
- **ArgoCD** is the most popular GitOps tool. Created at **Intuit**, now a graduated **CNCF** project (free, open source). It has a nice web UI showing every app as green "Synced" or yellow "OutOfSync".
- Alternative: **Flux** (also CNCF). Same idea, no built-in UI.
- **"App of apps":** one ArgoCD application that points to a folder of other applications (our app, Kafka, Temporal, monitoring). One commit can update the whole platform.

### F5. Why GitOps for us
- **Audit:** "who deployed what, when?" is answered by Git history. A finance customer's security questionnaire asks exactly that.
- **Rollback:** `git revert` → ArgoCD puts the previous version back.
- **Two clouds:** the same Git repo can drive **both** EKS and AKS.
- **BYOC:** a customer's ArgoCD can follow our release repo, so they control *when* they upgrade.

### F6. The whole pipeline
```
 You push code ──▶ Pull request
                      │
                      ▼  GitHub Actions (CI)
             lint · types · tests · AI eval gate · red-team suite
             build image · Trivy scan · SBOM · cosign sign
             terraform plan (as a PR comment, if infra changed)
                      │  merge
                      ▼
             image pushed to ECR:  cashflow-api:v1.5 (signed)
             CI bumps the image tag in the GitOps folder (a Git commit)
                      │
                      ▼  ArgoCD (CD), inside each cluster
             EKS (AWS) sees the new tag ──▶ rolls out v1.5 gradually
             AKS (Azure) sees the new tag ──▶ same
                      │
                      ▼
             Kyverno (in the cluster) checks: "is this image signed by us?" ── no ──▶ rejected
```

---

## Part G: Security for the pipeline (supply chain)

Finance buyers ask, "how do you know the code running in production is the code you reviewed?". These tools answer that:

| Tool | Made by | What it does | Analogy |
|---|---|---|---|
| **GitHub OIDC** | GitHub + AWS/Azure | CI logs into the cloud with a **short-lived token** per run. **No stored cloud keys** to steal | A one-time visitor pass instead of a copied master key |
| **Trivy** | Aqua Security (open source) | Scans images for known vulnerable libraries | A food-safety inspection |
| **SBOM** (made with **Syft**) | Anchore (open source) | A list of every ingredient (library and version) in the image | The ingredients label |
| **cosign** | Sigstore (Linux Foundation) | **Signs** the image cryptographically | A tamper-proof wax seal |
| **Kyverno** | Nirmata, now CNCF | A policy guard in the cluster: refuses unsigned images, pods running as root, etc. | The gate guard checking the seal |

Phase 6.4's proof: try to deploy an unsigned image, and **Kyverno rejects it**. That's a screenshot interviewers remember.

---

## Part H: Disaster recovery (DR) across two clouds

### H1. Two numbers every DR plan has
- **RPO (Recovery Point Objective):** how much data can we **lose**? "Up to 5 minutes of changes."
- **RTO (Recovery Time Objective):** how long until we're **back up**? "Within 1 hour."

### H2. Our setup
```
AWS me-central-1                                         Azure UAE North
RDS Postgres ──(1) automated backups + PITR (inside AWS)
     │
     ├──(2) hourly pg_dump (K8s CronJob) ──▶ S3 ──copy──▶ Blob Storage
     │                                                     │  restore drill
     │                                                     ▼
     └──(3) stretch: logical replication over VPN ──▶ Postgres Flexible + AKS (same Helm chart)
```
- **(1) Inside AWS:** RDS takes automatic backups and lets you restore to **any second** in the last 1–35 days (point-in-time recovery, PITR). AWS does this for us. It protects against "someone deleted a table", but **not** against the whole AWS region going down.
- **(2) Cross-cloud copy:** a small Kubernetes CronJob runs `pg_dump` every hour, saves the file to S3, and the file is copied to **Azure Blob**. An AWS outage doesn't take these backups with it. RPO ≈ 1 hour.
- **(3) Stretch goal:** Postgres **logical replication** streams every change from RDS to Azure's Postgres over a site-to-site VPN. RPO drops to seconds.
- **Why not WAL-G?** WAL-G and pgBackRest need access to Postgres's WAL files on disk. **RDS doesn't give you that access** (that's the price of "managed"). They're the right tools only for Postgres you run yourself (e.g. a BYOC customer running Postgres on Kubernetes). This is a good interview point: *managed services trade control for convenience.*
- **Drill (phase 6.8):** actually restore into Azure, start the app with the same Helm chart, and **measure** the real RPO and RTO for (2), and for (3) if done. Write it up in `docs/runbooks/dr-drill.md`.

**Why it matters:** "Have you ever restored a backup?" is a top interview question (number 7 in `INTERVIEW_PREP.md`). Most candidates say "we had backups". You'll say "I restored across clouds; RTO was X minutes; here's the runbook". And the March 2026 UAE outage makes it a real customer story, not decoration.

---

## Part I: Our full cloud picture

```
                         Internet (Priya's browser, the customer's AI via MCP)
                                        │ HTTPS
┌───────────────────────── AWS me-central-1 (primary) ─────────────────────────┐
│  VPC                                                                          │
│  ┌ public subnets ┐   Load balancer (ALB) ◀── TLS certificate                  │
│  └───────┬───────┘                                                            │
│  ┌ private subnets ───────────────────────────────────────────────────────┐   │
│  │  EKS cluster                                                          │   │
│  │    node pool "general" (Karpenter): api, mcp, web, temporal workers,   │   │
│  │        consumers, Temporal, Kafka (Strimzi), Debezium, ArgoCD, Kyverno │   │
│  │    node pool "gpu" (Karpenter, KEDA, scale-to-zero): vLLM             │   │
│  │  RDS Postgres (encrypted with KMS; no public access)                   │   │
│  └───────────────────────────────────────────────────────────────────────┘   │
│  S3 (files, backups, lakehouse) · ECR (images) · Secrets Manager · KMS        │
│  AWS Budgets → alerts at $10 / $40 / $80 (gross)                              │
└──────────────────────────────────────────────────────────────────────────────┘
          │ backups replicated                        ▲ ArgoCD syncs from Git
          ▼                                           │
┌──────── Azure UAE North (DR + BYOC proof) ────────┐   GitHub: code + Helm + GitOps
│ VNet · AKS (same Helm chart) · Postgres Flexible   │   GitHub Actions (CI, OIDC)
│ Blob (backup replica) · Key Vault                  │   Terraform (builds both clouds)
└────────────────────────────────────────────────────┘
```

All of the boxes above are created by **`terraform apply`** and removed by **`terraform destroy`**.

---

## Part J: Free credits, without a surprise bill

### J1. What you get (checked 1 Nov 2026, *check again at signup*)
| | AWS | Azure |
|---|---|---|
| Credits | $100 at signup + up to $100 for onboarding tasks | $200, valid for **30 days** |
| Plan | **Free plan** (up to 6 months) blocks expensive services. EKS and GPUs need the **Paid plan**. Credits still apply, but then **your card pays once the credits run out** | Free trial; GPU VMs and some services need **pay-as-you-go** (credits still apply) |
| GPU quota for new accounts | **0**: request an increase, which may be refused | **0**: request an increase |

### J2. The meters that run while you sleep *(check prices; UAE regions cost more than US regions)*
| Thing | Rough cost | Trap |
|---|---|---|
| EKS control plane | ~$0.10/hour ≈ $73/month | Runs even with zero pods |
| AKS control plane (free tier) | $0 | But the node VMs still cost |
| **NAT Gateway** | eu-north-1 (15 Dec 2026): $0.046/hour + $0.046/GB ≈ $33.58/month before data (me-central-1: $0.0528) | The **classic** forgotten bill (6.5 runs ONE for both AZs; the free S3 gateway endpoint keeps S3 and ECR layer traffic off it) |
| Public IPv4 address | $0.005/hour each (≈ $3.65/month), attached or not | Every NAT, load balancer node and Elastic IP has one |
| Load balancer | eu-north-1 ALB: $0.02394/hour + $0.0076/LCU-hour (me-central-1: $0.028224) | Left behind after deleting the cluster by hand (`make aws-cost-check` lists it) |
| RDS small instance | eu-north-1 db.t4g.micro: $0.016/hour ≈ $11.68/month + $0.12/GB-month | Snapshots also cost storage |
| Small GPU (L4) | Roughly $1/hour | Left on for a month ≈ $700+ |

### J3. The ten rules (a short version is in `TOOLS.md`)
1. **Before anything else:** set a **budget alert** (AWS Budgets / Azure Cost Management), sent to your email. AWS as built in 6.5b: $10 / $40 / $80, credits excluded (the bootstrap's first apply; the account has $91 of credit).
2. Turn on **MFA** on the root/admin account. Never use the root account day to day.
3. **Never** commit cloud keys to Git. CI uses OIDC; your laptop uses short-lived logins (`aws sso login`, `az login`).
4. **Create everything with Terraform.** No clicking (except to look).
5. Learn on **k3d on the laptop** first. The cloud is only for the final proof.
6. Plan each cloud session: "apply → demo / measure / screenshot → destroy", in **one sitting** of 2–3 hours.
7. Run `terraform destroy` **the same day**. Then check the billing console's "resources by region" page for leftovers.
8. Request GPU quota **weeks early** (milestone 6), not on demo day.
9. Use the **smallest** sizes (t4g/B-series machines, 1 Kafka broker for demos) unless measuring scale.
10. Treat the Azure $200 like a **30-day sprint**: start it only when the Azure phases (6.7, 6.8) are ready to run back to back.

### J4. Cheaper and free ways to learn first
| Skill | Free path |
|---|---|
| Kubernetes, Helm, ArgoCD, Kyverno, KEDA | **k3d on the laptop** |
| Terraform | First practise on the laptop with the `docker` / `kubernetes` providers (free), then `plan` against AWS (planning costs nothing) |
| vLLM | Colab / Kaggle free GPUs; your company's existing vLLM endpoint as a client |
| CI/CD | GitHub Actions is free for public repos |

---

## Part K: Which job skills this lesson covers

| Job post says… | You'll have built… | Phase |
|---|---|---|
| "AWS / Azure" | Both, with a mapping table and a DR drill between them | 6.5, 6.7, 6.8 |
| "Kubernetes, Helm" | An umbrella chart running on k3d, EKS and AKS | 6.2, 6.6, 6.7 |
| "Terraform / IaC" | Modules, remote state, `plan` on PRs, apply/destroy logs | 6.5, 6.7 |
| "CI/CD, GitHub Actions" | Test + eval gate + build + scan + sign | 0.2, 2.6, 6.4 |
| "GitOps, ArgoCD" | App-of-apps, drift correction, rollback by `git revert` | 6.3 |
| "DevSecOps" | OIDC, Trivy, SBOM, cosign, Kyverno | 6.4 |
| "Cost optimisation / FinOps" | Cost per environment and per tenant, scale-to-zero | 6.9, 8.2b |
| "DR / high availability" | Measured RPO/RTO across two clouds | 6.8 |

---

## Words you learned

| Word | Simple meaning |
|---|---|
| IaaS / PaaS / SaaS | Rent bare machines / rent managed services / use finished software |
| Region / AZ | A geographic cloud area / a separate data center inside it |
| VPC / VNet | Your private network in AWS / Azure |
| EC2 / RDS / S3 | AWS virtual machines / managed databases / file storage |
| ECR / ACR | Image registries in AWS / Azure |
| KMS / Key Vault | Encryption key services |
| IAM / Entra ID | Identity and permissions |
| NAT Gateway | Lets private machines reach the internet; a classic cost trap |
| ECS / Fargate | AWS-only container runner / its serverless mode |
| EKS / AKS | Managed Kubernetes on AWS / Azure |
| Cluster, node, pod, deployment, service, ingress | Kubernetes basics (see Part D2) |
| Helm chart | A package of Kubernetes files plus values per environment |
| Operator | A robot admin for complex software inside Kubernetes |
| KEDA / Karpenter | Scale pods by real work (even to zero) / scale machines |
| k3d | Small Kubernetes inside Docker on your laptop |
| IaC | Infrastructure written as code |
| Terraform / OpenTofu | The main multi-cloud IaC tool / its open-source fork |
| Provider (Terraform) | Plugin that lets Terraform talk to AWS, Azure, etc. |
| State / drift | Terraform's record of what exists / reality no longer matching the code |
| ClickOps | Building infrastructure by clicking in a web console |
| CI / CD | Check and build the code / deliver it to servers |
| GitHub Actions | GitHub's CI service |
| GitOps | Git is the truth; a robot in the cluster pulls changes |
| ArgoCD / Flux | GitOps tools (CD) |
| OIDC (in CI) | Short-lived cloud login for CI; no stored keys |
| Trivy, SBOM, cosign, Kyverno | Scan, ingredient list, signature, gate guard |
| RPO / RTO | Max data loss / max downtime |
| PITR / pg_dump / logical replication | Restore to any second (RDS built-in) / a full copy of the DB as a file / streaming every change to another Postgres |
| WAL-G / pgBackRest | Backup tools for self-run Postgres only (they need WAL file access, which RDS doesn't give) |
| BYOC | Installing our product inside the customer's own cloud |

---

## Check yourself

1. Is Terraform made by AWS? What is a "provider"? What do `plan` and `destroy` do?
2. Why is Terraform better than clicking in the console, especially for a free-credit account?
3. ECS vs EKS: which is simpler, and why did we still choose EKS (and AKS)?
4. What is a pod? What does a Deployment promise?
5. What does Helm add on top of plain Kubernetes files? Why is our Helm chart "the BYOC product"?
6. KEDA vs Karpenter: what does each one scale? How do they give "GPU scale-to-zero"?
7. Is ArgoCD CI or CD? Explain push vs pull deployment, and what "drift" means.
8. Walk through the pipeline from `git push` to a new version running on both EKS and AKS.
9. What are RPO and RTO? How will you prove ours?
10. Name three things that can quietly drain your free credits, and the rule that prevents each.
11. RunPod: is it AWS? When can we use it, and when not?

**Next:** lesson 06, the full tech stack tool by tool (the backend, frontend, AI and data tools).
