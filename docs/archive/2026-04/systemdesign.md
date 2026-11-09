# systemdesign.md — Cashflow Copilot System Design

---

## 1. Overview

- **Type:** Multi-tenant B2B SaaS — Invoice-to-Cash automation
- **Target:** 500 concurrent users, 10+ tenants, ~10K business events/day
- **Pattern:** Event-driven microservices + AI agents + hybrid RAG
- **Deployment:** Docker Compose (dev) → K3s on AWS t3.xlarge (prod)
- **LLM:** OpenAI API default; vLLM + Llama 3.1 8B behind `LLM_BACKEND` flag

---

## 2. Request Flow (top to bottom)

```
Browser
  → Nginx (TLS, IP rate limit, static assets, reverse proxy)
    → FastAPI replica (JWT validation, tenant injection, per-user rate limit)
      → Business logic / agent trigger
        → Celery task (async) OR direct DB read
          → Kafka event published (if business event)
            → Kafka consumer reacts
              → Response returns up the same chain
```

---

## 3. Multi-Tenancy

- Every Postgres table has `tenant_id` column
- SQLAlchemy base model auto-injects `WHERE tenant_id = X` on every query
- Postgres Row-Level Security (RLS) as safety net — DB itself enforces isolation
- `tenant_id` extracted from JWT on every request; set as Postgres session variable
- **Per store isolation:**
  - Postgres / MongoDB → `tenant_id` column/field
  - Qdrant → separate collection per tenant per content type (`emails_<tid>`, `resolutions_<tid>`, `semantic_cache_<tid>`, `customer_notes_<tid>`)
  - Neo4j → separate database per tenant
  - Redis → namespaced keys `t:<tenant_id>:...`
  - MinIO/S3 → bucket per tenant
  - Kafka → shared topics, `tenant_id` in event headers

---

## 4. Authentication & Authorization

### JWT flow
- `POST /auth/login` → validates credentials → issues:
  - **Access token** (JWT, HS256, 15 min TTL) — returned in response body
  - **Refresh token** (64-char random, SHA-256 hashed in Postgres) — returned in `httpOnly Secure SameSite=Strict` cookie
- Every request: `Authorization: Bearer <access_token>`
- Middleware validates signature + expiry → extracts `user_id`, `tenant_id`, `role`
- On access token expiry: `POST /auth/refresh` → verifies cookie hash against DB → issues new pair
- Logout: marks refresh token revoked in DB

### Google OAuth (second login path)
- Redirect → Google consent → callback → match/create user → issue same JWT pair

### RBAC (5 roles)
```
platform_superadmin  →  full cross-tenant access (you)
platform_support     →  read-only cross-tenant (you, for debugging)
tenant_admin         →  configure integrations, invite users
controller           →  approve decisions > AED 25K/50K
analyst              →  daily AR work, approve < AED 25K
viewer               →  read-only dashboard
```
- Enforced via `require_role(*roles)` FastAPI dependency on every endpoint
- JWT carries role as custom claim; no DB call needed per request
- Threshold checks (e.g., analyst can't approve dispute > AED 25K) enforced in handler logic

### Credential storage
- Salesforce / Odoo / Gmail tokens stored in Postgres `tenants` table → encrypted with Fernet symmetric key
- Key stored in AWS Secrets Manager (prod) / `.env` (dev)

---

## 5. API Design

### GraphQL (Strawberry) — client-facing
- Single endpoint: `POST /graphql`
- Used for: dashboard queries, dispute detail, dunning queue, customer pages, KPIs
- Why: frontend fetches nested data (customer + invoices + disputes + payments) in one round-trip
- Auth middleware injects tenant context into GraphQL execution context
- Mutations for: approve dispute, send dunning, apply payment, update settings

### REST — internal + webhooks
- `POST /auth/*` — authentication endpoints
- `POST /invoices/upload` — manual PDF upload
- `POST /disputes/{id}/approve` — dispute resolution
- `POST /dunning/{id}/send` — send approved email
- `POST /ai/ask` — conversational agent
- `POST /webhooks/gmail` — Gmail Pub/Sub push (HMAC verified)
- `POST /webhooks/salesforce` — Salesforce outbound messages (HMAC verified)
- `POST /webhooks/odoo` — Odoo webhook (signature verified)
- `GET /health` — system health check

### Why GraphQL + REST (not one or the other)
- GraphQL: nested reads, field-level control, fewer round-trips for the dashboard
- REST: webhooks (standard), auth (simpler cookie handling), file upload, simple mutations

---

## 6. Rate Limiting (two layers)

### Layer 1 — Nginx (edge, IP-based)
```nginx
limit_req_zone $binary_remote_addr zone=api_per_ip:10m rate=200r/m;
```
- Per-IP, crude abuse protection regardless of auth state

### Layer 2 — FastAPI + Redis (application, user-based)
- Library: `slowapi` (Redis token bucket)
- Per-user, per-endpoint limits:

| Endpoint | Limit | Reason |
|---|---|---|
| `POST /graphql` queries | 120/min | Dashboard usage |
| `POST /graphql` mutations | 60/min | Writes |
| `POST /ai/ask` | 30/hour | Each costs $0.01–0.05 |
| `POST /invoices/upload` | 20/hour | Expensive |
| `POST /auth/login` | 10/min per **(IP, email)** pair | Brute-force + shared WiFi safe |

- **Login endpoint:** keyed on `(IP, email)` not just IP → different users on same WiFi each get their own bucket
- **Tenant daily cap:** Redis counter per tenant, resets midnight → caps total LLM calls and emails sent per tenant/day

---

## 7. Caching (7 layers)

### Cache 1 — LLM response (Redis + Qdrant two-tier)
- **Tier 1 exact-match:** `sha256(normalize(model + prompt + temp + context_hash))` → Redis, 6h TTL
- **Tier 2 semantic:** embed prompt → search `semantic_cache_<tid>` Qdrant → if cosine ≥ 0.97, return cached
- Normalization: strip, collapse whitespace, lowercase → prevents whitespace-only cache misses
- Context hash in key → if retrieved chunks change, key changes → automatic invalidation

### Cache 2 — Embedding (Redis)
- Key: `sha256(text + model_name)` → TTL 30 days
- Deterministic: same text + model = same vector, always
- Caches both ingestion embeddings and query embeddings

### Cache 3 — Retrieval result (Redis)
- Key: `sha256(query + retriever + top_k) + index_version`
- TTL: 15 min
- Invalidation: `INCR index_version:vector_db:<tid>` on every new content ingestion → old keys become unreachable

### Cache 4 — External API reads (Redis)
- Wraps Salesforce, Odoo, Gmail read calls → 60s TTL
- Explicit invalidation: when we write to Salesforce/Odoo, immediately delete the cached read key
- Prevents hitting Salesforce governor limits during multi-step agent runs

### Cache 5 — Aggregation (Postgres materialized views)
- `dashboard_kpis_mv` → DSO, overdue totals, aging buckets → refreshed hourly via Celery Beat
- `REFRESH MATERIALIZED VIEW CONCURRENTLY` → non-blocking
- Dashboard reads this view, not the raw invoice table → 10ms vs 300ms per query

### Cache 6 — In-process (Python `lru_cache`)
- Tokenizer instances, compiled regex, Guardrails validator objects, config lookups
- Lifetime: Celery worker process lifetime; resets on restart

### Cache 7 — Static assets (Nginx + browser)
- Vite builds with content-hashed filenames (`main.a7b3c2.js`)
- `Cache-Control: max-age=31536000, immutable` for hashed assets
- `index.html` → `Cache-Control: no-cache` (must always be fresh to pick up new asset filenames)

---

## 8. Circuit Breakers (pybreaker)

One breaker per external dependency. Pattern: CLOSED → OPEN (after 5 failures) → HALF-OPEN (after 60s) → CLOSED.

| Dependency | Open fallback |
|---|---|
| OpenAI | Cache hit → retry queue → 503 to user |
| Salesforce | Stale cache up to 10 min → error |
| Odoo | Same as Salesforce |
| Gmail (send) | Queue email in Redis → retry when closed |
| vLLM | Auto-fallback to OpenAI (when flag allows) |

- Breaker state exposed as Prometheus metric `circuit_breaker_state{service="openai"}`
- Grafana alert: any breaker OPEN for > 5 min

---

## 9. Event Bus — Kafka

**Mode:** KRaft (no Zookeeper). Dev: 1 broker, 1 partition. Prod: 3 brokers, 6 partitions, replication 2.

**Why Kafka (not just Celery):**
- Multiple independent consumers read the same event (fan-out)
- Durable — replay events if a consumer has a bug and needs to reprocess
- `tenant_id` in event headers → consumers filter by tenant

**10 topics:**
```
invoice.ingested       → dispute_detector, dunning_scheduler, analytics, audit
email.received         → email_classifier
email.classified       → dispute_detector (if dispute), cash_applier (if remittance)
dispute.detected       → notification, analytics, audit
dispute.resolved       → salesforce_writer, odoo_writer, email_sender, analytics
payment.applied        → odoo_writer, analytics, audit
bank.line.received     → cash_applier
dunning.scheduled      → dunning_drafter
dunning.sent           → analytics, audit
audit.event            → audit_logger
```

**Event envelope:**
```json
{ "event_id": "uuid", "event_type": "invoice.ingested", "tenant_id": "uuid",
  "occurred_at": "iso8601", "producer": "service_name",
  "schema_version": "1.0", "payload": {} }
```

---

## 10. Task Queue — Celery + Redis

**Why Celery alongside Kafka:**
- Celery = "run this Python function in the background" (retries, scheduling, DLQ built-in)
- Kafka = "broadcast this business event so multiple services can react"
- They serve different jobs; Celery broker is Redis, not Kafka

**Workers (dev: 1 worker, concurrency 1; prod: 5 workers, concurrency 4):**
```
celery-worker-sync     pulls Salesforce, Odoo, bank SFTP
celery-worker-docs     PDF parsing, chunking, embedding ingestion
celery-worker-email    outbound email sending
celery-worker-agents   LangGraph agent runs (LLM-heavy)
celery-worker-analytics matview refresh, aggregations
```

**Celery Beat (always exactly 1 process):**
```
Every 15 min    pull_salesforce, pull_odoo
Daily 06:00     pull_bank_sftp
Every 60s       gmail_imap_fallback (catches missed webhooks)
Daily 05:00     dunning_scheduler (plan today's dunning)
Every 30 min    reindex_new_vector_content
Every 4h        refresh_neo4j_graph
Hourly          refresh_matviews
Daily 02:00     nightly_full_reaggregation
Daily 03:00     cleanup_old_traces (TTL 90 days)
```

---

## 11. AI Agents (LangGraph)

**LLMClient abstraction (`src/llm/client.py`)**
- ALL LLM calls go through this single class
- Routes by `LLM_BACKEND` env var: `openai` | `anthropic` | `vllm_local`
- Circuit breaker wraps each backend
- Two-tier cache checked before any real call

### Dispute Detection Agent (8 nodes)
```
email arrives → extract_facts → fetch_invoice_context → retrieve_similar_disputes (vector)
→ retrieve_msa_clause (PageIndex) → retrieve_group_exposure (GraphRAG)
→ generate_recommendation → guardrail_check → persist + publish dispute.detected
```

### Cash Application Agent
```
bank.line.received → parse_reference → find_candidate_invoices
→ score_matches (rule-based + LLM fallback for ambiguous refs)
→ confidence ≥ 0.95 → auto_apply | < 0.95 → analyst_queue
```

### Dunning Drafter Agent
```
dunning.scheduled → fetch_customer_profile → determine_tone (bucket logic)
→ generate_draft (LLM via DPO adapter when vllm_local) → guardrail_check → persist draft
```

### /ai/ask Conversational Agent (11 tools)
```
Tools: query_invoices, query_customer_profile, query_dispute_history, query_payment_history,
       search_emails_semantic, search_dispute_resolutions, lookup_contract_clause,
       traverse_customer_graph, get_salesforce_record, get_odoo_invoice_live,
       draft_dunning_email
```
- LangGraph tool-calling loop: plan → call tool → reason → repeat → synthesize
- **Memory:** short-term buffer (Redis, last 10 turns, 2h TTL) + rolling summary + persistent user preferences (Postgres)

---

## 12. Hybrid RAG (three retrieval modes)

### Vector RAG (Qdrant + BGE embeddings)
- Content: email chunks, dispute resolution notes, customer notes
- Model: `BAAI/bge-large-en-v1.5` (CPU-runnable, 1024 dims)
- Query: semantic similarity → cosine distance
- Best for: "find similar past disputes", "find related emails by topic"

### PageIndex (vectorless tree-navigation)
- Content: 10 MSA PDFs + 3 internal policy PDFs
- Structure: builds hierarchical tree from document TOC → LLM navigates by reasoning
- Best for: "what does section 7.3 say", "what is TechMart's damage window"
- Invalidation: event-driven on document change (not scheduled)

### GraphRAG (Neo4j Cypher)
- Content: customer nodes, contact nodes, invoice nodes, payment edges, dispute edges, subsidiary relationships
- Best for: group exposure, corporate structure, "is TechMart a subsidiary of X?"
- Refresh: every 4 hours via Celery Beat (relationships change slowly)

**Router:** agent LLM decides which tool to call based on tool description. No hardcoded routing.

---

## 13. Data Stores & Why

| Store | What lives here | Why this and not another |
|---|---|---|
| Postgres 16 | Customers, invoices, payments, disputes, users, tenants | ACID, relational joins, RLS, strong typing |
| MongoDB 7 | Agent execution traces, extracted doc metadata | Deeply nested, variable schema, write-heavy, no joins |
| Qdrant | Vector embeddings (emails, disputes, semantic cache) | Per-collection isolation, payload filtering, snapshots |
| Neo4j 5 | Customer relationship graph (parent/subsidiary) | Native graph traversal; Cypher queries |
| Redis 7 | LLM cache, embedding cache, retrieval cache, ext API cache, Celery broker, rate-limit counters, session data | Sub-ms latency, TTL, atomic increment |
| MinIO / S3 | Binary blobs — MSA PDFs, invoice PDFs, policy docs, MT940 archives | Binary files are not queryable; object storage is the right abstraction |

**Postgres scaling path:**
- Dev: single primary
- Prod: primary + 1 read replica; PgBouncer splits reads/writes in app code
- Scale beyond: connection pooling first, partitioning second, sharding only at petabyte scale (not needed here)

---

## 14. Observability Stack

| Tool | What it measures |
|---|---|
| Prometheus | Request rate, latency, error rate, queue depth, cache hit rate, circuit breaker state, LLM cost/tenant |
| Grafana | 4 dashboards: system health / agent performance / business KPIs / LLM economics |
| Loki + Promtail | Structured JSON logs from all containers, queryable from Grafana |
| Jaeger + OpenTelemetry | Distributed traces: one request → FastAPI → Celery → Kafka → LLM call → DB write |
| Langfuse | Per-LLM-call: prompt, response, tokens, cost, latency, model — for every call through LLMClient |
| Ragas (CI) | RAG quality: context_precision, context_recall, faithfulness, answer_relevance — 30-question eval set |
| Locust | Load test: 500 concurrent users, realistic 70/15/10/5 mix (reads/mutations/AI/webhooks) |

**Alerting (Prometheus Alertmanager):**
- p95 latency > 2s for 5 min
- Error rate > 1% for 5 min
- Any circuit breaker OPEN > 5 min
- Celery queue depth > 1000
- Kafka consumer lag > 10,000
- Daily LLM spend > $50/tenant

---

## 15. Deployment & Scaling

### Dev (laptop, 8 GB RAM)
- Docker Compose with profiles — never run everything at once
- Postgres on host port **5433** (5432 taken by native install)
- 1 FastAPI replica, 1 Gunicorn worker, 1 Celery worker (concurrency 1), 1 Kafka broker

### Prod (AWS t3.xlarge, K3s)
- 3 FastAPI replicas × 4 workers = 12 parallel HTTP handlers
- 5 Celery workers × 4 concurrency = 20 parallel tasks
- Kafka: 3 brokers, 6 partitions, replication factor 2
- Postgres: primary + read replica via PgBouncer
- Same Kubernetes manifests work on EKS if upgrade needed (K3s is fully K8s-compatible)

### vLLM sprint (Azure GPU VM, 1 week only)
- `requirements-vllm.txt` installed on Azure VM ONLY
- vLLM serves Llama 3.1 8B + DPO LoRA adapter on port 8000
- App points at it via `LLM_BACKEND=vllm_local` + `VLLM_URL`
- VM shut down after benchmarking — not left running permanently
- Benchmark: 300-prompt replay, latency p50/p95, cost crossover analysis

### Scale levers (100 → 500 concurrent users)
| Component | 100 users | 500 users |
|---|---|---|
| FastAPI | 1 replica × 4 workers | 3 replicas × 4 workers |
| Celery | 2 workers × 2 concurrency | 5 workers × 4 concurrency |
| Kafka | 1 broker, 3 partitions | 3 brokers, 6 partitions, RF=2 |
| Postgres | Primary only | Primary + read replica + PgBouncer |
| Redis | Single node | Primary + replica (Sentinel) |
| MongoDB | Single node | 3-node replica set |

---

## 16. DPO Fine-Tuning

- **What:** Llama 3.1 8B fine-tuned on 300 (prompt, chosen, rejected) dunning email preference pairs
- **Method:** DPO (Direct Preference Optimization) — no reward model, no PPO, single training loop
- **Where:** Google Colab free T4 GPU (~3 hours) — NOT laptop, NOT AWS
- **Output:** LoRA adapter (~60 MB) uploaded to HuggingFace Hub
- **Usage:** loaded by vLLM for dunning drafter agent when `LLM_BACKEND=vllm_local`
- **Fallback:** base model with tone-calibrated prompts when `LLM_BACKEND=openai`

---

## 17. Security Hardening

- TLS everywhere (Let's Encrypt / ACM)
- All secrets in AWS Secrets Manager (prod) / `.env` gitignored (dev)
- Third-party credentials (Salesforce, Odoo, Gmail) Fernet-encrypted at rest in Postgres
- CORS restricted to known frontend origins
- CSP + HSTS headers on all responses
- CSRF: `SameSite=Strict` httpOnly cookie for refresh token
- Webhook signatures verified (HMAC) before processing
- No PII in logs (structlog redactor)
- Guardrails AI on every agent LLM call: DetectPII, GroundedNumbers, ValidJson, JailbreakDetect

---

## 18. Key Design Decisions (interview-ready)

| Decision | Reason |
|---|---|
| Kafka + Celery (not one or the other) | Kafka for fan-out business events; Celery for background task execution. Different jobs. |
| Three RAG modes | Each document type needs different retrieval: vector for noisy unstructured, PageIndex for long structured, graph for relationships |
| DPO not PPO | DPO: single training loop, no reward model, stable, works on 300 pairs in 3 hours. PPO needs weeks and thousands of labeled examples. |
| PgBouncer not connection-per-process | 12 Gunicorn workers × 3 replicas = 36 connections. PgBouncer multiplexes to 20 real DB connections. |
| Row-level tenancy not schema-per-tenant | Schema-per-tenant requires schema migration per new tenant (operational nightmare). Row-level scales to thousands of tenants. |
| Two-tier LLM cache | Exact-match hits templated/programmatic prompts (free). Semantic hits paraphrased user queries (0.97 threshold prevents false positives). |
| K3s not EKS | No $72/month EKS control plane fee. Same Kubernetes API — manifests are portable. |
| vLLM behind flag not always-on | GPU costs ~$500/month sustained. Flag lets us demo self-hosted capability without the cost. |
