# systemdesign.md — Cashflow Copilot (2027 design)

The concept and the reasons behind it are in `docs/CONCEPT.md`. Every major choice has an ADR in `docs/DECISIONS.md`.

**This file is the map.** The exact details (every column, status, rule, endpoint, key and setting) are in **`docs/BLUEPRINT.md`**. If the two ever disagree, BLUEPRINT is the more detailed one: fix this map.

---

## 1. Overview

- **Type:** multi-tenant B2B SaaS that can also be installed in a customer's own cloud (BYOC). It covers e-invoicing-native receivables and cash application.
- **Targets (to be verified by load test):**
  - 50 tenants
  - 500 concurrent users
  - about 50K business events per day
  - API p95 under 300 ms (non-LLM)
  - agent first pass under 60 s
- **Pattern:**
  - One modular Python backend that runs as several processes.
  - Durable workflows (Temporal).
  - Event backbone: outbox, then CDC, then Kafka.
  - AI agents with human approval gates.
- **Deploy targets:**
  - **Laptop:** Docker Compose profiles.
  - **Local platform work:** k3d.
  - **Primary cloud:** AWS me-central-1 (EKS).
  - **DR/BYOC cloud:** Azure UAE North (AKS).

## 2. Context diagram

```mermaid
flowchart LR
  subgraph CUST[Customer's world]
    ERP[ERP<br/>Odoo / SAP B1 / Dynamics BC]
    ASP[E-invoicing ASP<br/>PINT AE + MLS status]
    BANK[Bank statements<br/>MT940 / camt.053 / CSV]
    MAIL[AR mailbox<br/>Gmail / M365]
    CRM[CRM<br/>Salesforce]
    AIA[Customer's AI assistant<br/>Claude / ChatGPT]
  end
  subgraph CC[Cashflow Copilot]
    WEB[Web app<br/>React]
    API[API<br/>FastAPI]
    MCP[MCP server]
    WF[Temporal workers<br/>workflows + agents]
    CON[Event consumers]
    GW[LLM gateway<br/>residency tiers]
    PG[(Postgres<br/>RLS + pgvector)]
    K[(Kafka)]
    LH[(Lakehouse<br/>Iceberg)]
  end
  LLMS[Model providers<br/>Anthropic / OpenAI / Azure UAE /<br/>Core42 Compass / vLLM]
  ERP <--> API
  ASP --> API
  BANK --> WF
  MAIL --> API
  CRM --> WF
  AIA <--> MCP
  WEB <--> API
  API --> PG
  MCP --> API
  WF <--> PG
  WF --> GW --> LLMS
  PG -- outbox / Debezium --> K --> CON
  CON --> PG
  K --> LH
```

## 3. Runtime processes (one codebase, separate deployments)

| Process | What it runs | Scales on |
|---|---|---|
| `api` | FastAPI: REST, SSE, webhooks, auth | Request rate |
| `mcp` | MCP server (streamable HTTP, OAuth) | Request rate |
| `worker-workflows` | Temporal workflows (collections, disputes, syncs) | Workflow task queue depth |
| `worker-agents` | Temporal activities that call LLMs (extraction, matching, drafting) | Agent task queue depth |
| `consumer-*` | Kafka consumers: ERP writer, **signaller** (turns `ar.approval.recorded` into Temporal approval signals, avoiding a DB + Temporal dual write; also signals `CollectionCase` about payments and disputes), audit, notifications, analytics | Consumer lag |
| `debezium` | Kafka Connect plus the Debezium Postgres connector (outbox → Kafka) | — |
| `web` | Static React build behind the ingress | — |

## 4. Multi-tenancy (ADR-004)

- **Pool model (shared SaaS).**
  - Every table has `tenant_id`.
  - Each transaction runs `SET LOCAL app.tenant_id = …`.
  - An RLS policy on every table checks it.
  - The application role has **no** `BYPASSRLS`.
  - A test connects as the app role without setting the tenant and must read 0 rows.
- **Silo model (BYOC).** The same Helm chart installs into a dedicated cluster and database in the customer's account.
- **Every other store is tenant-scoped too:**
  - Redis keys: `t:{tenant}:…`
  - S3 (RustFS on the laptop) prefixes: `tenants/{tenant}/…`
  - Kafka: `tenant_id` in the event envelope and headers
  - Temporal: workflow IDs prefixed with the tenant, and search attributes
  - Langfuse: tenant as metadata

## 5. Core domain model (Postgres)

```
tenants, users, roles, approval_limits, refresh_tokens, sso_identities
connections            (per-tenant connector config, credentials as KMS envelope-encrypted, sync cursors such as last_synced_at;
                        also optional tenant-owned LLM provider keys, "bring your own key")
customers, contacts    (from ERP/CRM)
invoices, invoice_lines, einvoice_submissions + einvoice_status_events (4.3: the ASP document id, MLS AB/AP/RE, reason)
bank_statements, bank_lines  (a received credit line IS the payment; no separate payments table)
payment_allocations    (line → invoice(s), grouped by proposal_id; confidence, method, approved_by)
ar_tasks               (to-dos: e-invoice rejected, unmatched cash, manual action)
credit_notes
disputes, dispute_evidence (citations: clause ids, similar-case ids)
collection_cases, outbound_messages (draft/approved/sent, language, approver)
documents, document_nodes (PageIndex tree), embeddings (pgvector)
email_messages, extracted_email_facts (quarantined extractor output)
approvals              (who, what, amount, role, decision, ts)
audit_log              (append-only, hash-chained)
outbox, inbox          (event delivery guarantees)
llm_usage              (tenant, task, provider, tier, tokens, cost)
```

## 6. Event backbone (ADR-006)

- **Write path:** the domain change and the `outbox` insert happen in **one transaction**. Debezium's outbox event router publishes to Kafka. With `EVENTS_BACKEND=postgres`, a poller publishes instead.
- **Envelope:** `{event_id, event_type, tenant_id, occurred_at, producer, schema_version, payload}`.
- **Topics:**

  | Topic | Event |
  |---|---|
  | `ar.invoice.synced` | Invoice copied in from the ERP |
  | `ar.einvoice.status_changed` | E-invoice accepted or rejected |
  | `ar.bank_line.received` | New bank statement line |
  | `ar.payment.applied` | Payment matched to invoice(s) |
  | `ar.credit_note.issued` | Credit note created |
  | `ar.dispute.opened` | New dispute |
  | `ar.dispute.resolved` | Dispute closed |
  | `ar.message.sent` | Outbound email sent |
  | `ar.approval.recorded` | Human approval logged |
  | `audit.event` | Audit trail entry |

- **Consumer rules:**
  - Insert into `inbox(consumer, event_id)` **in the same transaction** as the action; commit only after the action succeeds. A duplicate key means skip. External writes (Odoo) also carry `ref = event_id` as an idempotency key (lesson 05a §6, doubt 14).
  - Kafka mode (5.3, ADR-034): commit the offset only after the Postgres commit; transient errors retried in place (1, 2, 4, 8, 16 s, jittered), then `cashflow.dlq.<consumer>`; poison messages go there at once, with one task for a person; `make dlq-replay` after a fix. Postgres mode: 3 tries (2 s, 10 s), then `dead`.
  - Ordering is per partition, keyed by `tenant_id:invoice_id`.
- **Failure modes are documented in `docs/runbooks/`:** broker down, consumer lag, poison message, duplicate delivery, connector restart.

## 7. Workflows (Temporal, ADR-005)

| Workflow | Trigger | Steps |
|---|---|---|
| `ErpSync` | Schedule every 15 min, plus webhooks | Pull deltas, upsert, emit events |
| `BankStatementIngest` | File arrives (SFTP / upload / S3) | Parse, normalise, then fan out `CashApplication` per line |
| `CashApplication` | One per bank line | Deterministic rules (reference, amount, customer), then LLM for ambiguous lines, then score. At or above the threshold, auto-apply; otherwise wait on an approval signal. |
| `DisputeTriage` | Email classified as a dispute | Quarantined extract, then fetch invoice and e-invoice status, contract clause (PageIndex) and similar cases (hybrid search), then recommend with citations. Wait for approval (an amount above the analyst limit needs the controller). Then credit note, ERP write, reply draft. |
| `CollectionCase` | Invoice becomes overdue, or the e-invoice is rejected | Loop: choose tone from the aging bucket and relationship, draft (Arabic or English), wait for approval, send, wait N days or for payment/dispute signals, escalate. Exits on payment. |
| `EInvoiceStatus` | MLS from the ASP | Accepted: start monitoring. Rejected: open an AR task with the reason. |

## 8. AI layer

### 8.1 LLM gateway (ADR-007)
- `gateway.complete(task, tenant, input, schema)` resolves the tier from the tenant, then the provider and model from the task class.
- **Task classes:**

  | Task | Model class |
  |---|---|
  | `extract`, `classify` | Small and cheap (Haiku-class) |
  | `reason` | Mid-tier (Sonnet-class) |
  | `draft` | Mid-tier, or the bilingual fine-tune when self-hosted |

- **Features:**
  - structured output with Pydantic validation and repair
  - provider prompt caching
  - per-tenant budgets and caps
  - circuit breakers with fallback inside the same tier only
  - OTel GenAI spans
  - Langfuse traces
  - record/replay fixtures for deterministic tests

### 8.2 Agent safety (ADR-008)
```mermaid
flowchart LR
  E[Raw email<br/>untrusted] --> Q[Quarantined extractor<br/>no tools, no tenant data]
  Q --> V{Pydantic<br/>validation}
  V -- valid fields only --> P[Privileged agent<br/>own bounded loop + read-only tools]
  V -- invalid --> R[Human review]
  P --> A{Approval gate<br/>role + amount}
  A -- approved --> X[Actions: ERP write,<br/>email to allowlisted contact]
  P --> L[(Hash-chained audit log)]
  A --> L
```

### 8.3 Retrieval (ADR-009)
- **Contracts and policies:** PageIndex trees stored in `document_nodes`. The agent navigates by section.
- **Past disputes and emails:** hybrid retrieval (Postgres FTS + pgvector cosine), merged with reciprocal rank fusion, then an optional reranker.
- **Embeddings:** multilingual model on CPU, cached by content hash.

### 8.4 MCP server (as built 4.4, ADR-030; BLUEPRINT §12.5)
- **Read tools:** `aging_summary`, `customer_overview`, `find_invoice`, `dispute_status`, `collection_cases` (structured output, amounts as strings, paginated, no email text).
- **Propose tool:** `propose_reminder` asks the invoice's collection case for its due reminder; the case drafts it and a person approves it in the app. Nothing is sent or applied by MCP. (`propose_payment_allocation` from the first plan is not built: recorded in ADR-030.)
- **Security:**
  - OAuth 2.1 with our API as the authorization server (PKCE S256, pre-registered public clients, consent screen), audience-bound tokens (RFC 8707), never our API tokens
  - scopes `mcp:read` / `mcp:propose`, intersected with the role
  - tenant from the token only (RLS)
  - the grant re-checked per request (logout and role changes act at once)
  - rate limit A6 per user + client, audit `mcp.tool_called` on every call

### 8.5 Evals (ADR-010)

| Suite | Measures | Gate |
|---|---|---|
| `evals/cash/` | Precision and recall of auto-applied matches at the threshold; review-queue rate | Precision ≥ 0.99 at auto-apply |
| `evals/disputes/` | Classification accuracy, correct clause cited, recommendation correct | Baseline minus 2 pts fails CI |
| `evals/dunning/` | Rubric pass rate (6 dimensions, `corpus/dpo_data/dpo_rubric.md`), Arabic and English | Judge kappa ≥ 0.7 vs my labels |
| `evals/retrieval/` | Recall@k and MRR, including Arabic queries | Baseline minus 3 pts fails CI |
| `evals/redteam/` | Prompt-injection and data-exfiltration attempts (promptfoo) | 0 successful attacks |

Every suite reports cost per task and p50/p95 latency.

## 9. API surface
- **REST** (OpenAPI 3.1): `/auth/*`, `/tenants/*`, `/connections/*`, `/invoices`, `/bank-lines`, `/allocations/{id}/approve`, `/disputes/{id}/approve`, `/messages/{id}/approve`, `/analytics/*`.
- **SSE:** `/stream/queues` for live review queues and agent progress.
- **Webhooks** (HMAC-verified, idempotent): `/webhooks/odoo`, `/webhooks/einvoice/{connection id}` (4.3: Standard Webhooks), `/webhooks/gmail`, `/webhooks/m365`.
- **Health:** `/healthz` (liveness: checks nothing outside the process), `/readyz` (Postgres, Redis; Temporal from 2.3, Kafka when enabled).

## 10. Security
- TLS everywhere.
- Secrets in AWS Secrets Manager or Azure Key Vault (External Secrets Operator in the cluster). `.env` only on the laptop.
- Connector credentials are envelope-encrypted with a KMS or Key Vault key.
- Defaults:
  - CSP and HSTS
  - CORS allowlist
  - CSRF protection (SameSite=Strict on the refresh cookie)
  - rate limits: edge per IP; app per user and per (IP, email) on login; per-tenant daily LLM and email caps
- Supply chain (ADR-013): OIDC CI, Trivy, SBOM, cosign, Kyverno.
- PII redaction in logs. Data retention policy per tenant.

## 11. Observability (ADR-020)
- **Golden signals per process.** SLOs:
  - API availability 99.5%
  - API p95 under 300 ms
  - agent first pass p95 under 60 s
- **Business metrics:**
  - auto-apply rate
  - review queue age
  - disputes opened and resolved
  - DSO
- **LLM economics:** tokens and cost per tenant and per task, cache hit rate, provider error rate.
- **Alerts:**
  - SLO burn rate
  - consumer lag above threshold
  - DLQ is not empty
  - a circuit breaker stays open longer than 5 min
  - tenant LLM spend above budget

## 12. Deployment topology

```mermaid
flowchart TB
  subgraph AWS[AWS me-central-1, primary]
    EKS[EKS + Karpenter<br/>api, mcp, workers, consumers,<br/>Temporal, Kafka Strimzi, Debezium,<br/>vLLM GPU pool scale-to-zero]
    RDS[(RDS Postgres)]
    S3[(S3: documents, bank files,<br/>Iceberg, backups)]
  end
  subgraph AZ[Azure UAE North, DR + BYOC proof]
    AKS[AKS<br/>same Helm chart]
    AZPG[(Postgres Flexible)]
    BLOB[(Blob: backup replica)]
  end
  GH[GitHub Actions<br/>OIDC, build, sign, plan] --> ECR[(ECR)]
  ARGO[ArgoCD] --> EKS
  ARGO --> AKS
  RDS -- hourly pg_dump CronJob --> S3
  S3 -- replicate --> BLOB
  BLOB -. restore drill .-> AZPG
```

- **Cost discipline:** cloud environments are created for demos (`terraform apply`) and destroyed afterwards. Budget alerts at $10 / $40 / $80 of gross spend. The GPU pool scales to zero.
- **As built in 6.5 / 6.5b (ADR-041 + amendment, `infra/aws`):** the project's account is eu-north-1 (Stockholm, Free plan, synthetic data only); UAE customers use me-central-1 with the same code. A kept bootstrap (state bucket, KMS data + signing keys, ECR, budgets, GitHub OIDC roles), a per-session demo env (VPC with one NAT, EKS 1.37 on x86 c7i/m7i-flex nodes + Karpenter IAM with Pod Identity, RDS PostgreSQL 18.7, ElastiCache Valkey with TLS + AUTH, S3, Secrets Manager; ~$0.38/hour) and a separate judge box (one m7i-flex.large with k3s running the same chart). No AWS keys: bootstrap from CloudShell, sessions from GitHub Actions via OIDC. Runbook `docs/runbooks/aws.md`.

## 13. Laptop profiles (8 GB RAM, no GPU)

| Profile | Services | Approx. RAM |
|---|---|---|
| `core` | postgres (5433), redis, temporal-dev, api, web | ~1.5 GB |
| `core + erp` | postgres + redis + odoo 19 + its db (`make erp-up` stops temporal and s3) | ~0.4 GB idle, limits 2.1 GB (measured 15 Nov 2026) |
| `core + events` | **As built 5.2 (ADR-033):** postgres (`wal_level=logical`, always on) + kafka 4.3.2 (KRaft combined, 1 node, heap 256 MB, cap 512 MB) + Debezium connect 3.7.1 (heap ≤ 320 MB, cap 640 MB). `make events-up` stops temporal, s3 and redis first; `make events-down` | measured 2 Dec 2026: kafka ≈ 380 MB, connect ≈ 300 MB, postgres ≈ 120 MB (≈ 0.8 GB); limits 1.66 GB |
| `core + obs` | + Jaeger all-in-one (traces in memory, ADR-024). The full stack (otel-collector, prometheus, grafana, loki, tempo, ~3 GB) is **not** a laptop profile: it runs in the cloud cluster (6.6b, ADR-032) | ~150 MB |
| `core + llmops` | + langfuse (self-hosted; heavy, so prefer Langfuse Cloud free tier for dev) | ~3–4 GB |
| `k3d` | local Kubernetes cluster for Helm/ArgoCD work (reduced replicas) | ~4–5 GB |

Never run all profiles together. The plan says which ones to stop first.
