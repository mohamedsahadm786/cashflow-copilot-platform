# Cashflow Copilot — Complete Project Brief (self-contained)

> **Purpose of this file:** one portable document that explains the whole Cashflow Copilot project to someone (or another AI session) who has **no access to its repository**. It covers what it is, why it exists, the pitch, every feature, the full design, every tool, the status and the rules for talking about it.
>
> **Owner:** Mohamed Sahad, AI engineer, Dubai · [LinkedIn](https://www.linkedin.com/in/mohamed-sahad-m/) · mohamedsahadm786@gmail.com
> **Public showcase:** https://github.com/mohamedsahadm786/cashflow-copilot (README only)
> **Source code:** a private repository (`cashflow-copilot-platform`)
> **Written:** 10 Nov 2026

---

## 1. One-paragraph summary

Cashflow Copilot is a **multi-tenant B2B SaaS for UAE mid-market companies**, built on top of the **UAE e-invoicing mandate (PINT AE / Peppol, going live for the mid-market in 2027)**. It handles receivables ("AR", the money customers owe a company) and cash application (matching incoming bank payments to invoices):
- It reads the company's **bank statements, ERP invoices, e-invoice statuses and customer emails**.
- **AI agents do the first pass:** they match payments, investigate disputes against contracts, and draft bilingual (English/Arabic) reminders.
- **Humans approve every action**, within per-role amount limits.

It can run as shared SaaS or be **installed in the customer's own AWS or Azure UAE cloud**, with a residency-aware AI gateway that keeps a UAE tenant's data in the UAE.

---

## 2. Why it exists

### 2.1 The business problem
A mid-market UAE distributor issues hundreds of invoices a month, and the accounts-receivable (AR) team does a lot by hand:
- **Matching payments:** bank transfers arrive with references like `PAYMENT` or `INV 0042 + 0063`. The team matches them to invoices in Excel.
- **Disputes:** customers dispute deliveries by email (English and Arabic). Someone must read the email, find the invoice, look up the contract clause and decide on a credit note.
- **E-invoice rejections:** from 2027 every invoice passes through an e-invoicing provider (an ASP), and the buyer's side can **reject** it (for example, the buyer's tax number is wrong). Today the company finds out weeks later, when the customer says "we never received a valid invoice".
- **Reminders:** chasing overdue customers with copy-pasted emails, in the right tone and language.

The result: late payment is common in the region, DSO (days sales outstanding, the average days to get paid) is high, and cash sits uncollected.

### 2.2 Why now (the "wedge")
- **The UAE e-invoicing mandate** forces every company onto structured e-invoices, so invoice data and accept/reject statuses become available in a machine-readable form.
- **The opening:** existing ERPs and ASPs handle *sending* invoices. Few handle *what happens after*: payment matching, disputes, collections. That gap is the product.

### 2.3 The three goals of the project
1. **Learn senior production engineering hands-on:** multi-tenancy, events, workflows, AI safety, cloud, DR.
2. **The flagship portfolio piece for 2027 UAE roles:** Forward Deployed Engineer (FDE), AI engineer, cloud, data and backend.
3. **A product that can be pitched and sold**, through e-invoicing providers (ASPs) and ERP partners.

---

## 3. The pitch

**One line:** *"Your e-invoices tell you what you're owed. Cashflow Copilot gets it collected: it matches payments, resolves disputes and chases overdue invoices, with AI doing the first pass and your team approving every action."*

**For a CFO:**
- Fewer days to get paid.
- Rejected e-invoices caught the same day.
- Fewer hours of manual matching.
- Every action audited.
- Your data stays in the UAE.

**For an ASP / ERP partner:** *"Add a receivables layer to your e-invoicing product without building it. It installs in your or your customer's cloud and integrates with Odoo, SAP Business One and Dynamics 365 Business Central."*

**Channel:** sell through ASPs and ERP implementation partners (they already have the customers), plus direct sales to mid-market finance teams.

**Business model:**
- **SaaS:** subscription per tenant.
- **BYOC (install in the customer's own cloud):** annual licence, paid in advance, with:
  - a signed licence file: when it expires the app warns, gives a grace period, then becomes read-only (never a hidden kill switch, never deleting data);
  - updates through a licensed private container registry;
  - a support SLA.

**Honest risks:**
- AR may get bundled into ERPs or ASPs.
- Mid-market sales cycles are slow.
- Trust in AI for money decisions has to be earned. That's why humans approve, thresholds come from evals, and everything is audited.

---

## 4. Who uses it (personas and roles)

Story cast used throughout the design. The demo tenant is a fictional company, **Rimalcrest Distribution LLC**; the teaching material calls it "Zayan".

| Person | Role in the system | Can do |
|---|---|---|
| Priya, AR analyst | `analyst` | Approve payment matches up to AED 25,000, credit notes up to AED 5,000, and reminder emails |
| Omar, finance controller | `controller` | Approve payments up to AED 250,000 and credit notes up to AED 50,000; the second signature on big items |
| Rashid, CFO | `viewer` | Dashboards only; can ask his own AI assistant questions via MCP (read-only) |
| Company IT admin | `tenant_admin` | Users, connections, approval limits (does **not** approve money) |
| Us (the vendor) | `platform_admin`, `platform_support` | Run the platform; **cannot** see a tenant's data without a time-limited support grant from that tenant |

**Approval rules:**
- **Limits:** per tenant, per role, per action type (payments are lower-risk than credit notes, which give money away).
- **Maker–checker:** when two signatures are needed, the final approver must be a different person.
- **Above the highest limit:** handled manually in the ERP.
- **Enforcement:** in the API, not just hidden in the UI.

---

## 5. Full functionality

### 5.1 Cash application (the core)
- **Ingest bank files:**
  - formats: MT940, camt.053 (XML) and CSV;
  - sources: SFTP, upload or a folder;
  - each file is stored in object storage, fingerprinted with SHA-256 and **processed once** (a unique constraint).
- **Parse** into bank lines. Only credit lines go to matching.
- **Rules first** (no AI; cheap, explainable, repeatable):

| Rule | Condition | Confidence (v1) |
|---|---|---|
| R1 | Invoice number in reference + exact amount + payer matches the customer | 0.99 |
| R2 | Invoice number + exact amount, payer unknown | 0.95 |
| R3 | Several invoice numbers whose amounts sum exactly | 0.97 |
| R4 | Invoice number but a lower amount (partial payment) | 0.85 |
| R5 | No number; payer → one customer; exactly one invoice with that amount | 0.93 |
| R6 | No number; exactly one combination of 2–5 open invoices sums to the amount (bounded subset-sum) | 0.90 |

- **AI only for the ambiguous rest:** the LLM gets the candidate invoices plus *validated* facts from remittance emails (never raw email text). It returns a structured verdict that code then checks.
- **Auto-apply threshold:** default 0.98 per tenant, set from the eval suite as the lowest threshold that keeps auto-apply precision ≥ 0.99. Below it, the line goes to a **review queue**.
- **Money invariants:**
  - never apply more than the payment;
  - never push an invoice below zero;
  - overpayments become "unapplied cash" tasks;
  - applying is idempotent.
- **Corrections feed the evals:** every human correction becomes a labelled eval example.

### 5.2 E-invoice status
- The ASP sends MLS (accept/reject) webhooks, which are **HMAC-verified**.
- A rejection opens an AR task the same day ("buyer TRN invalid — reissue").
- **Credit notes:** they are e-invoices too. Their acceptance is tracked as part of the dispute saga.

### 5.3 Disputes
1. **Ingest the email:**
   - the mailbox (Microsoft 365 / Gmail) sends a change notification;
   - we verify the notification's secret and dedupe it;
   - the raw email is stored in object storage.
2. **Classify** (dispute / remittance / promise to pay / query / spam).
3. **Quarantined extractor:** an LLM call with **no tools and no tenant data** turns the email into a strict schema (invoice refs, amounts, claim type, quantity, what they ask for). Invalid output → human review, never a guess.
4. **Investigate.** A dispute agent sees only the validated fields and uses read-only tools:
   - invoice + e-invoice status;
   - the contract clause, found by navigating a section tree of the customer's agreement (e.g. "§7.3: damage must be reported within 7 days");
   - similar past cases (hybrid keyword + vector search);
   - group exposure (parent/subsidiary).
5. **Recommend with citations:** reject / full credit / partial credit / request evidence / escalate. Every claim cites an evidence ID that code verifies.
6. **Approve, then the saga:**
   1. create the credit note in the ERP (idempotency key = dispute ID);
   2. the ERP issues it as an e-invoice through the ASP; wait for its status;
   3. resolve the dispute;
   4. draft a reply;
   5. send it after approval. **The email goes last because it can't be undone.**

### 5.4 Collections (reminders)
- **Daily overdue scan:** one long-running workflow per overdue invoice.
- **Tone by days overdue:**

| Days overdue | Tone |
|---|---|
| ≤ 7 | Friendly |
| 8–30 | Firm / professional |
| 31–60 | Urgent (hard deadline, no legal language) |
| 61–90 | Legal-formal final notice, signed by the Finance Controller |
| 90+ | Escalate to the controller (no automatic email) |

- **Language:** from the contact's preference (English/Arabic).
- **Before anything is sent:**
  - every draft is approved by a human;
  - the recipient must be on the **allowlist** (known contacts only) and within a **daily send cap**;
  - sending happens only on business days and hours.
- **Pauses:** on an open dispute, or on a CRM "sales hold" (a big open deal → the account owner decides).
- **Stops:** on payment.
- **Waiting is durable:** "wait 7 days or until paid" is a durable timer that survives crashes and deploys.

### 5.5 Dashboards and AI-assistant access
- **Dashboard:** DSO, aging buckets, cash collected today, review-queue health, auto-apply rate.
- **MCP server:** a CFO's Claude or ChatGPT can ask "what's overdue more than 60 days?". OAuth with audience-bound tokens, the tenant taken from the token, read-only tools. Write tools only *propose* (they create pending approvals).

### 5.6 Integrations (it connects to these; it never replaces them)

| System | Examples | Direction |
|---|---|---|
| ERP | Odoo first; SAP Business One and Dynamics 365 BC designed | Read customers/invoices; write payments and credit notes |
| E-invoicing ASP | Any accredited UAE ASP | Receive accept/reject statuses |
| Bank | MT940 / camt.053 / CSV via SFTP or upload | Read statements |
| Mailbox | Microsoft 365 (Graph), Gmail | Read customer emails; send approved emails as the company's own address |
| CRM (optional) | Salesforce | Account owner, tier, open deals → sales holds |
| AI assistants | Claude, ChatGPT | Via the MCP server |

---

## 6. Architecture

### 6.1 Shape
- **A modular monolith:** one Python codebase, one container image, **several processes** that scale independently. Microservices were rejected because one engineer can't run ten services, and separate processes already give independent scaling.
- **Postgres is the single source of truth.** Kafka, Redis, Temporal's view and the ERP copies are messengers, caches or other systems' truth.
- **Three rules that explain most of the design:**
  1. Postgres is the truth.
  2. Every state change writes its event to an **outbox in the same transaction**.
  3. **AI suggests, a human approves, the system acts.** Every action is safe to retry (idempotent).

### 6.2 Context diagram
```mermaid
flowchart LR
  subgraph CUST[Customer's systems]
    ERP[ERP<br/>Odoo / SAP B1 / Dynamics BC]
    ASP[E-invoicing ASP<br/>PINT AE accept/reject]
    BANK[Bank files<br/>MT940 / camt.053 / CSV]
    MAIL[AR mailbox<br/>M365 / Gmail]
    AIA[AI assistant<br/>Claude / ChatGPT]
  end
  subgraph CC[Cashflow Copilot]
    WEB[React app]
    API[API · FastAPI]
    MCP[MCP server]
    TS[Temporal<br/>durable workflows]
    WK[Workers<br/>rules · agents]
    GW[LLM gateway<br/>residency tiers]
    PG[(Postgres<br/>RLS · pgvector · outbox)]
    K[(Kafka)]
    CON[Consumers<br/>ERP writer · signaller ·<br/>notifications · audit · analytics]
  end
  LLM[Model providers]
  WEB <--> API
  AIA <--> MCP --> API
  ASP -- signed webhooks --> API
  MAIL -- change notifications --> API
  BANK --> WK
  API --> PG
  API -- start workflows --> TS
  TS <--> WK
  WK <--> PG
  WK --> GW --> LLM
  PG -- outbox · CDC --> K --> CON
  CON --> ERP
  CON -- signals --> TS
```

### 6.3 Runtime processes
| Process | Job | Scales on |
|---|---|---|
| `api` | REST, SSE (live updates), webhooks, auth | Request rate |
| `mcp` | MCP server for AI assistants | Request rate |
| `worker-workflows` | Temporal workflow code + I/O activities (DB, files, ERP, mail) | Workflow queue depth |
| `worker-agents` | Activities that call the LLM gateway | Agent queue depth |
| `consumer-*` | ERP writer, signaller (events → Temporal signals), notifications, audit, analytics | Consumer lag |
| `outbox-poller` | Only in Postgres-only mode | — |
| `debezium` | Outbox → Kafka (CDC) | — |
| `web` | Static React build | — |

### 6.4 One payment, end to end
1. **Find and parse the file:**
   - a Temporal schedule polls the bank folder/SFTP every 10 minutes;
   - each new file is stored in S3 and its SHA-256 checked for duplicates;
   - one workflow per file parses the lines (lines + outbox rows in one transaction);
   - **one child workflow per bank line**, so each line fails, retries and waits independently.
2. **Rules** → confident? **Apply** in one transaction (allocation + invoice update + hash-chained audit row + outbox event).
3. **Not confident?** The LLM (via the gateway) scores the candidates → a proposal in the review queue → the workflow **durably waits** for an approval signal. No process is held while it waits; it can wait for weeks.
4. **The human approves:**
   - the API checks the role, the amount limit and maker–checker;
   - it writes the approval + audit + outbox event in one transaction;
   - the **signaller** consumer turns that event into a Temporal signal. This avoids a DB + workflow-engine dual write.
5. **The workflow resumes** → applies the payment → outbox `ar.payment.applied`.
6. **Into the ERP:**
   - Debezium streams the outbox into Kafka (keyed `tenant:invoice`, so the order per invoice is kept);
   - the ERP writer registers the payment in Odoo using **`ref = event_id`** as an idempotency key, plus an `inbox` table, so duplicates are impossible;
   - if the ERP is down, the events wait in Kafka and are retried with backoff.

### 6.5 A user request, end to end
1. **Reaching us:** DNS → load balancer (TLS 1.3, ends at the ALB and is re-encrypted to the pods) → Ingress rules → `api` pod.
2. **Login:**
   - **SSO** via Microsoft Entra ID / Google (OIDC + PKCE). We never see passwords.
   - We issue a **15-minute access JWT** (ES256, verified without a DB lookup), plus a **rotating refresh token** in an httpOnly, Secure, SameSite=Strict cookie, stored only as a hash.
   - Reusing an old refresh token = theft → revoke the whole token family.
3. **Each request:** trace ID → authenticate → rate limit (Redis) → permission check → `SET LOCAL app.tenant_id` (from the token, never from the URL or body) → query under **row-level security** → JSON response.
4. **Live updates:** over SSE, fanned out across pods with Redis pub/sub.
5. **Money-changing POSTs** require an **Idempotency-Key** header, so double-clicks and retries are safe.

---

## 7. Key design decisions (with the reasoning)

| # | Decision | Why | Rejected |
|---|---|---|---|
| 1 | **Postgres** for everything relational + **pgvector** + full-text search | One store, one tenancy model, enough for under 10M vectors | MongoDB, Neo4j, Qdrant |
| 2 | **Pool multi-tenancy + RLS**; silo (dedicated install) for BYOC | Cheap at scale; isolation enforced by the DB even if a developer forgets a filter. Proof test: no tenant set → 0 rows | Schema-per-tenant |
| 3 | Pre-tenant lookups (login, webhooks) via narrow `SECURITY DEFINER` functions | Never give the app role BYPASSRLS | A privileged app role |
| 4 | **Temporal** for workflows | Durable waits for humans (days/weeks), timers, retries, crash recovery, schedules | Celery (no durable waits), cron |
| 5 | **Transactional outbox → Debezium → Kafka**, with a Postgres-only mode | Money events never lost or duplicated; replay, fan-out, lakehouse feed. Kafka is optional per deployment; a load test measures where the poller falls behind | Writing to Kafka directly (dual write) |
| 6 | **Idempotent consumers** (inbox table + external idempotency keys), retries + DLQ | At-least-once delivery made safe | — |
| 7 | **LLM gateway with residency tiers** (`global` / `uae_managed` / `uae_selfhosted`) | UAE buyers ask where data goes; fallback **only inside the tier** | Calling provider SDKs directly |
| 8 | **Quarantined extractor** + read-only agent tools + approval gates + allowlist + red-team CI | Customer email is untrusted input to an AI that can propose money actions (prompt injection / goal hijack) | Output filtering only |
| 9 | **Rules before AI** in matching; AI matches go to review until calibration is proven | Cheaper, explainable, repeatable; AI only for ~25% ambiguous cases | LLM for everything |
| 10 | **Evals as a release gate** (golden sets, CI fails on regression, judges calibrated with kappa ≥ 0.7) | AI quality must be measured, not demoed | — |
| 11 | **PageIndex section trees** for contracts; hybrid retrieval (FTS + pgvector + RRF) for past cases | Contracts are structured documents; past cases need keywords + meaning, in Arabic too | GraphRAG |
| 12 | Similar-case search returns **structured fields**, never old email text | Stops an old malicious email injecting through search results | — |
| 13 | **Our own bounded tool loop for the dispute agent** (changed from LangGraph in 3.6, ADR-026), inside one Temporal activity | Temporal owns durability; the gateway owns every model call; the loop owns only the reasoning steps and their limits | LangGraph (a second checkpoint layer, CVE-laden); long-running state inside an agent framework |
| 14 | **REST + OpenAPI + SSE** | One first-party frontend; generated TypeScript client | GraphQL |
| 15 | **Kubernetes + Helm + ArgoCD**, Compose for dev | BYOC = install identically into many clusters | ECS (can't install into a customer's Azure) |
| 16 | **AWS me-central-1 primary, Azure UAE North for DR + BYOC** | Regional outage risk; UAE job market split between AWS and Azure; government and banks lean Azure | Single cloud |
| 17 | **Supply-chain security:** OIDC CI, Trivy, SBOM, cosign, Kyverno admits only signed images | Finance security questionnaires ask for it | — |
| 18 | **Hash-chained append-only audit log** | Tampering is detectable (each row includes the previous row's hash) | Plain log table |
| 19 | **Modular monolith** | One engineer can operate it | Microservices |

**Every big decision has an ADR with a "removal trigger"**: the evidence that would make us undo it (e.g. drop Kafka for shared SaaS if fan-out needs stay at 2 or fewer consumers).

---

## 8. Data model (main tables)

```
tenants, users, approval_limits, refresh_tokens, sso_identities, tenant_sso_config
platform_users, support_grants, idempotency_keys
connections (encrypted credentials, sync cursors, BYOK model keys), webhook_subscriptions, webhook_receipts
customers, contacts (= the email allowlist), customer_relationship (CRM)
invoices, invoice_lines, e_invoice_status (append-only history), ar_tasks
bank_statements (unique SHA-256), bank_lines (a received credit line IS the payment)
payment_allocations (grouped by proposal_id; confidence, method, approved_by)
credit_notes, disputes, dispute_evidence
collection_cases, outbound_messages
email_messages, extracted_email_facts (the only form email content reaches agents)
documents, document_nodes (contract section trees), embeddings (pgvector)
approvals, audit_log (hash-chained), outbox, event_deliveries, inbox, llm_usage
```

**Conventions:**
- Money is `NUMERIC(18,2)` + currency, never float. The API sends amounts as strings.
- Timestamps are stored in UTC and shown in Asia/Dubai.
- Every tenant table has `tenant_id` + RLS (enabled and forced).
- Every status follows a defined state machine, with a test for every transition.

**Events** (topic = event type; key = `tenant:invoice`; "fat" payloads, never secrets or raw email text):
- `ar.invoice.synced`, `ar.einvoice.status_changed`, `ar.bank_line.received`, `ar.payment.applied`, `ar.credit_note.issued`
- `ar.dispute.opened`, `ar.dispute.resolved`, `ar.message.sent`, `ar.approval.recorded`, `audit.event`

**Workflows:**
- `ErpSync` (every 15 min + webhooks), `BankStatementPoll`, `BankStatementIngest`, `CashApplication` (one per bank line)
- `EmailIngest`, `DisputeTriage`, `CreditNoteSaga`
- `OverdueScan`, `CollectionCase`, `EInvoiceStatus`, `MailSubscriptionRenew`

---

## 9. AI layer in detail

- **One entry point:** `gateway.complete(task, tenant_id, prompt, variables, schema, ctx)`. No other code imports a provider SDK.
- **Task classes:** `extract` and `classify` use a small, cheap model; `reason` and `draft` use a mid-tier model.
- **Tiers:**

| Tier | Providers |
|---|---|
| `global` | Anthropic, OpenAI |
| `uae_managed` | Azure OpenAI UAE North (**regional** deployment, not global), Core42 Compass |
| `uae_selfhosted` | vLLM in a UAE cluster |
| BYOK | The tenant's own key, only if that provider is allowed in their tier |

- **Gateway features:**
  - structured output validated with Pydantic, plus one repair attempt;
  - versioned prompt files;
  - provider prompt caching;
  - per-tenant budgets and metering (`llm_usage`);
  - circuit breakers with fallback inside the tier only;
  - OpenTelemetry GenAI spans + Langfuse traces;
  - **record/replay fixtures**, so tests never call a real model.
- **Output schemas:** `EmailClassification`, `EmailFacts`, `MatchVerdict`, `DisputeRecommendation`, `DunningDraft`. Code checks every answer after the model returns it: amounts within limits, evidence IDs exist, invoices belong to this tenant.
- **Eval suites:**

| Suite | Gate |
|---|---|
| Cash matching | Precision ≥ 0.99 at auto-apply |
| Disputes | Accuracy, correct clause, correct recommendation |
| Dunning | Rubric judge calibrated against human labels, kappa ≥ 0.7 |
| Retrieval | Recall@k / MRR, including Arabic queries |
| Red team (promptfoo) | 0 successful attacks |

  Every suite also reports cost and p50/p95 latency.
- **Later experiments:**
  - self-hosted vs API benchmark (quality, latency, cost per 1K tasks, break-even volume);
  - a bilingual LoRA fine-tune for reminders, with a pre-registered success bar: within 2 points of a frontier model **and** ≥ 5× cheaper, published either way.

---

## 10. Security summary

- **Tenant isolation:** Postgres RLS everywhere, plus tenant-scoped Redis keys (`t:{tenant}:…`), storage prefixes (`tenants/{tenant}/…`), event envelopes and workflow IDs.
- **Auth:**
  - OIDC SSO, short JWTs, rotating hashed refresh tokens with reuse detection;
  - RBAC with amount-based approval limits + maker–checker, enforced in the API.
- **Secrets:** envelope-encrypted with KMS / Key Vault; never returned by the API, never logged.
- **Webhooks:** HMAC / client-state checks, timestamp window, dedupe table.
- **AI safety:** quarantined extractor, read-only agent tools, approval gates, recipient allowlist, daily send caps, red-team suite in CI.
- **Audit:** hash-chained, append-only log (the DB blocks UPDATE/DELETE).
- **Web defaults:** CSP, HSTS, CORS allowlist, rate limits, PII redaction in logs.
- **Supply chain:** OIDC CI (no stored cloud keys), Trivy scans, SBOM, cosign-signed images, Kyverno admission policy.

---

## 11. Deployment and operations

| Environment | What |
|---|---|
| Laptop | Docker Compose profiles: `core` (Postgres on host port 5433, Redis, Temporal dev server, RustFS as S3), `erp` (Odoo), `events` (Kafka KRaft + Debezium), `obs` (OTel, Prometheus, Grafana, Loki, Tempo). One extra profile at a time (8 GB RAM) |
| Local Kubernetes | k3d for Helm and ArgoCD work |
| Primary cloud | AWS me-central-1: EKS + Karpenter, RDS Postgres (Multi-AZ, PITR), S3, KMS, Secrets Manager, ECR |
| DR + BYOC proof | Azure UAE North: AKS, Postgres Flexible Server, Blob, Key Vault, deployed from the same Helm chart |
| Delivery | GitHub Actions (lint, types, tests, eval gate, build, scan, SBOM, sign) → ECR → GitOps repo → ArgoCD rolling update |
| Autoscaling | KEDA on Temporal queue depth and Kafka lag (and GPU scale-to-zero); Karpenter for nodes |
| DR | RDS PITR for mistakes. For a region outage: an hourly `pg_dump` CronJob → S3 → replicated to Azure Blob → restore drill into Azure, with RPO/RTO measured. Stretch: logical replication over a site-to-site VPN |
| Observability | OpenTelemetry → Prometheus / Loki / Tempo / Grafana; Langfuse for LLM traces and cost |
| Alerts and SLOs | SLOs: API availability 99.5%, p95 < 300 ms. Alerts: consumer lag, DLQ not empty, circuit breaker open > 5 min, tenant AI spend over budget, auto-apply rate dropping |
| Cost discipline | Cloud environments exist only for demo sessions (`terraform apply` → demo → `terraform destroy`); budget alerts at $25 and $50 |

**Design targets (to be verified by load tests, not yet measured):**
- 50 tenants, 500 concurrent users, ~50K business events per day
- API p95 under 300 ms
- agent first pass under 60 s

---

## 12. Complete tool and software list

| Area | Tools |
|---|---|
| Language and tooling | Python 3.12+, uv, ruff, mypy, pytest, Hypothesis, testcontainers, pre-commit, Make |
| Backend | FastAPI, Uvicorn, SQLAlchemy 2, Alembic, Pydantic v2, pydantic-settings, PyJWT, Argon2, Authlib (OIDC) |
| Data | PostgreSQL 16+ (RLS, JSONB, full-text search), pgvector, pg_trgm, Redis, RustFS (laptop S3) / S3 / Azure Blob |
| Workflows and events | Temporal, transactional outbox, Debezium (Kafka Connect), Apache Kafka (KRaft; Strimzi on Kubernetes) |
| AI | Own LLM gateway; Anthropic API (Haiku/Sonnet-class), OpenAI API, Azure OpenAI UAE North, Core42 Compass, vLLM; own bounded agent tool loop (not LangGraph, ADR-026); PageIndex; multilingual CPU embeddings (Qwen3-Embedding-0.6B or BGE-M3); MCP Python SDK; Langfuse; promptfoo; Ragas; PEFT/TRL (GPU machines only) |
| Frontend | React 19, TypeScript, Vite, TanStack Router + Query, Tailwind, generated OpenAPI client |
| Integrations | Odoo, Salesforce, Microsoft Graph (M365), Gmail API, SFTP, PINT AE (UBL XML) |
| Platform | Docker, Docker Compose, Kubernetes (EKS, AKS, k3d), Helm, ArgoCD, KEDA, Karpenter, Kyverno, External Secrets Operator |
| Cloud | AWS (EKS, RDS, S3, KMS, Secrets Manager, ECR, Route 53, ALB, IAM/OIDC), Azure (AKS, Postgres Flexible, Blob, Key Vault) |
| Infrastructure as code | Terraform (or OpenTofu) |
| CI/CD and supply chain | GitHub Actions, OIDC, Trivy, Syft (SBOM), cosign |
| Observability | OpenTelemetry SDK + Collector, Prometheus, Grafana, Loki, Tempo |
| Analytics (later) | Apache Iceberg, dbt-duckdb, DuckDB |
| Load testing | k6 or Locust |

**Dropped on purpose:**
- MongoDB, Neo4j, Qdrant (Postgres covers them)
- Celery (replaced by Temporal)
- GraphQL (REST is enough)
- LlamaIndex, GPTCache
- Jaeger (replaced by Tempo)
- K3s on one EC2 (replaced by EKS/AKS)

---

## 13. Build plan and current status

**Status (10 Nov 2026):** design complete; the build is starting (milestone M0).

**Already written:**
- the full spec (every table, state machine, rule, workflow, event and endpoint);
- 21 ADRs;
- a step-by-step build guide;
- a testing strategy.

| Milestone | Scope | Demo at the end |
|---|---|---|
| M0 | Repo, CI, PINT AE spec notes, synthetic data repair, Compose `core` | `make check` + healthy stack |
| M1 | Schema, **RLS isolation (with proof test)**, auth + approval limits, hash-chained audit, Odoo connector, bank parsers, rules matching, review queue UI | Upload a bank file → auto-applied + queued lines → approve → audit entry |
| M2 | LLM gateway, Temporal workflows, AI matching with calibration, tracing, eval CI gate, SSO | An ambiguous payment matched by AI with explanation and cost |
| M3 | Email ingestion, quarantined extractor, retrieval, dispute agent with citations, credit-note saga, red-team suite | A prompt-injection-resistant dispute agent (first write-up) |
| M4 | CRM connector, collections workflow, e-invoice status + mock ASP, MCP server, observability stack | Rejected e-invoice → collections → bilingual draft → sent; CFO asks via MCP |
| M5 | Outbox → Debezium → Kafka, consumers, DLQ, schema versioning, chaos drill | Broker/consumer failure drill + incident note |
| M6 | Dockerfiles, Helm, ArgoCD, supply chain, Terraform AWS + Azure, DR drill, cost report | Live on EKS, the same chart on AKS, measured RPO/RTO |
| M7 | Lakehouse marts, forecast, load test, Kafka-vs-poller crossover, KEDA autoscaling | Load-test report |
| M8 | UAE residency tiers live, self-hosted vs API benchmark, bilingual fine-tune | Benchmark write-up |
| M9 | README, FDE-style case study, interview prep, pitch deck | — |

**In parallel (Track B):**
- 10 conversations with UAE finance controllers;
- 2 with ASPs / ERP partners;
- find one design partner;
- local AI meetups;
- an article per milestone;
- job applications.

---

## 14. Constraints and working rules

- **Developer machine:** Windows 11, 8 GB RAM, **no GPU**. Torch only from the CPU index; GPU work runs on Colab or short cloud GPU sessions only.
- **Local ports:** Docker Postgres on host port **5433** (5432 is taken).
- **Optional extra:** an existing vLLM endpoint on the developer's employer's GPU server may be **called** for benchmarks with synthetic data. Nothing is ever copied to or left on that server, and the project is **never** described as built for the employer. It is a personal product.
- **Data:** all demo data is **synthetic** (fictional companies, invoices, bank files, emails, contracts). No real customer data, ever.
- **Building style:** every phase ends with a proof (test, metric, screenshot). No placeholders or TODO stubs. A new major component needs an ADR first.

---

## 15. How to talk about this project (rules for any session that writes about it)

- **Framing:** an **independent commercial product** in active development. The source is private (commercial reasons); live code walkthroughs are offered in interviews.
- **Never claim:**
  - that it is finished or deployed to customers;
  - that it was built for an employer or a client;
  - any measured result (precision, latency, cost, time saved) until it has actually been measured.

  Design targets must be labelled as targets.
- **Safe verbs:** "architecting", "designed", "building", "engineered for".
- **If asked "is it live?":** *"It's in active development as my own product. The design is complete, and I can screen-share the code that's built and walk through the architecture end to end."*
- **CV entry (current):** *"Cashflow Copilot – Multi-Tenant Agentic AR & Cash Application Platform for UAE E-Invoicing (Nov 2026 – Present)."* Two bullets: (1) the matching flow with rules first, LLM for the ambiguous rest, an eval-calibrated threshold and human approval with limits; (2) RLS, outbox → Debezium → Kafka, Temporal, the residency-aware LLM gateway, the quarantined extractor, and one Helm chart for AWS UAE / Azure UAE.

---

## 16. The 2-minute explanation

> "Take one bank payment. Overnight a Temporal schedule finds the bank file, stores it in S3 and dedupes it by hash. One workflow per bank line runs deterministic rules first. Only ambiguous lines go to the LLM, through our gateway, which enforces the tenant's UAE residency tier and only ever sees validated fields, never raw email text. Above the eval-proven threshold the payment is applied; below it, the workflow durably waits for a human.
>
> Every state change commits together with an outbox row. Debezium streams the outbox into Kafka, keyed by tenant and invoice, and idempotent consumers write to the customer's ERP using the event ID as an idempotency key.
>
> The analyst logs in through Microsoft SSO. We issue a short-lived JWT, and every query runs under Postgres row-level security with the tenant from the token. Approvals are checked against per-role, per-action amount limits with maker–checker, recorded with an outbox event, and that event signals the waiting workflow. Disputes run as a saga with the irreversible email last.
>
> It all runs on EKS from one Helm chart that also installs into a customer's Azure, deployed by ArgoCD from signed images, with Azure UAE as the DR target."
