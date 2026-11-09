# Cashflow Copilot — Master Build Prompt

## How to use this document

Paste **Part A (Sections 1–8)** plus **Part C (Rules)** at the start of any new chat with any capable LLM. This gives the LLM full context about the project, the tech stack, the architecture, my hardware constraints, my project path, the data files I already have, and how I want to be helped. Then tell the LLM which phase from **Part B** you want to work on. If you've already completed earlier phases, say so — the LLM will pick up from where you are. If the LLM needs a file you've already created, paste it when asked.

Each phase in Part B is a small, focused unit of work — usually 1–3 hours of focused effort. **There are no weeks.** You progress at your own pace, one phase per session if you want, multiple phases in a long session if you have time. When the last phase is done, the project is officially complete.

---

# PART A — CONTEXT (always paste this)

## Section 1 — The project

**What it is:** Cashflow Copilot. A multi-tenant B2B SaaS platform that automates the Invoice-to-Cash (Accounts Receivable) workflow for UAE mid-market companies. It plugs into the customer's CRM (Salesforce) and ERP (Odoo), reads their AR mailbox, ingests their bank statements, and uses AI agents to detect disputes, apply incoming payments, draft dunning emails, and surface review items to human analysts.

**Business problem:** UAE B2B late payment is severe. AR analysts spend 2–4 hours/day on manual cash application, dispute handling, and dunning composition. Target outcome: reduce that to 30–60 min, cut DSO by 12+ days.

**Why I'm building it:** Senior-level portfolio piece. Demonstrates real CRM/ERP integration, hybrid RAG, production-grade observability, multi-tenancy, DPO fine-tuning. Defensible architecture in interviews.

## Section 2 — Who I am and how I want help

- Name: **Sahad**. Early-career AI/ML engineer. Based in Abu Dhabi, UAE. Job-hunting in UAE market.
- I am a **fresher in industry**. I do not assume I know things. I learn by being shown step-by-step.
- **OS:** Windows 10/11. Editor: VS Code. I always use Python virtual environments.
- **Hardware:** 8 GB RAM, 512 GB SSD, NO GPU.
- **Project root path on my laptop:** `C:\code_projects\CRM_ERP_System\CRM_ERP_Application`
  - All folder/file paths the LLM gives me must be relative to this root, OR absolute starting from this path.
  - All terminal commands assume PowerShell on Windows.
- **Existing software:** Native PostgreSQL on **port 5432**. ANY Postgres in Docker MUST use host port **5433**.
- **I cannot run all containers at once.** Compose profiles will be used to run only the subset needed for the current phase.

How the LLM should help me:
1. **Click-by-click instructions** for everything. VS Code, browser, terminals — tell me what to click, where, and what to type.
2. **View any file before modifying it.** Never edit blindly.
3. **No GPU library installs on my laptop.** Ever.
4. **Push back on me** when I'm wrong. I value correction over agreement.
5. **Search the web** when uncertain. Don't guess.
6. **Write code that runs.** No placeholders.
7. **Memory discipline.** Tell me which containers to shut down before bringing new ones up.
8. **At end of each session**, produce a Handover Note (template in Part D).
9. If you need a file I already created, **ask me to paste it** — I will.
10. **Windows path conventions:** use backslashes in paths the LLM mentions (e.g. `C:\code_projects\CRM_ERP_System\CRM_ERP_Application\src\main.py`); inside PowerShell commands or Python code, forward slashes also work.

## Section 3 — Tech stack with versions and 1-line reasons

**Frontend**
- React 18 + TypeScript + Vite + Tailwind 3 + Apollo Client — standard modern SaaS frontend.

**Edge & app server**
- Nginx (alpine) — reverse proxy, edge rate limit, static asset cache.
- FastAPI 0.110+ + Gunicorn + Uvicorn — async-native Python for I/O-heavy AI workloads.
- Strawberry GraphQL — type-safe GraphQL inside FastAPI.

**Async & events**
- Celery 5.3+ with Redis broker — task queue with built-in retries, scheduling, DLQ.
- Celery Beat — single scheduler process for all periodic jobs.
- Apache Kafka 3.6+ (KRaft mode, no Zookeeper) — durable event log with fan-out and replay.

**Data stores**
- PostgreSQL 16 — relational, ACID, customers/invoices/payments.
- PgBouncer — connection pooler in front of Postgres.
- MongoDB 7 Community — flexible nested documents (agent execution traces).
- Qdrant 1.7+ — vector database; collection-per-tenant per content type.
- Neo4j 5 Community — graph DB; database-per-tenant for GraphRAG.
- MinIO (dev) / AWS S3 (prod) — object storage for binary blobs.
- Redis 7 — cache + Celery broker + rate-limit counters + sessions.

**LLM stack**
- OpenAI API (production default: gpt-4o-mini for cheap, gpt-4o for quality calls).
- vLLM 0.3+ serving Llama 3.1 8B + DPO LoRA on Azure GPU VM (alternative behind LLM_BACKEND flag).
- BAAI/bge-large-en-v1.5 — open-source embedding model, runs on CPU.
- LangGraph — multi-step agent orchestration.
- LlamaIndex — vector RAG framework.
- PageIndex (vectifyai) — vectorless tree-navigation for long structured docs.
- Guardrails AI 0.4+ — output validation (PII, grounded numbers, schema, jailbreak).
- TRL — DPO fine-tuning on Google Colab T4 (NOT laptop, NOT AWS).

**Auth & security**
- python-jose JWT + passlib bcrypt — JWT access + refresh token rotation.
- Google OAuth — second login path.
- Fernet — encrypts third-party credentials at rest.

**Limits & resilience**
- slowapi — Redis-backed rate limiting in FastAPI.
- pybreaker — circuit breaker pattern around external dependencies.

**Observability**
- Prometheus + Grafana — metrics and dashboards.
- Loki + Promtail — log aggregation, queryable from Grafana.
- Jaeger + OpenTelemetry — distributed tracing.
- Langfuse (self-hosted) — LLM-specific observability per call.
- Ragas — CI-time RAG quality evaluation.
- Locust — load testing.

**Container & deployment**
- Docker + Docker Compose v2 — dev.
- K3s — lightweight Kubernetes for production demo (same manifests as EKS).
- GitHub Actions — CI/CD.

## Section 4 — Three requirements files (critical)

- **`requirements-dev.txt`** — installs on my laptop. CPU-only. Contains FastAPI, Celery, LangChain, sentence-transformers, etc. CPU-only PyTorch from PyTorch's CPU index URL.
- **`requirements-prod.txt`** — installs on AWS production EC2. Same as dev (still CPU-only because we have no GPU EC2 on AWS).
- **`requirements-vllm.txt`** — installs ONLY on the Azure GPU VM. Contains: torch with CUDA, vllm, flash-attn, bitsandbytes, peft. NEVER installs on my laptop or AWS.

**Rule:** when adding a Python dep, the LLM must tell me which file it goes into. Default = `requirements-dev.txt`. GPU deps go ONLY in `requirements-vllm.txt`.

## Section 5 — Two compose files

- **`docker-compose.yml`** — base service definitions, networks, volumes.
- **`docker-compose.dev.yml`** — laptop overrides:
  - 1 FastAPI replica × 1 Gunicorn worker.
  - 1 Celery worker × concurrency 1.
  - Kafka: 1 broker, 1 partition, replication 1.
  - Postgres: single primary, **host port 5433**.
  - Reduced memory limits.
  - Compose **profiles** for selective service startup (`core`, `integration`, `rag`, `agents`, `observability`).
- **`docker-compose.prod.yml`** — production overrides:
  - 3 FastAPI replicas × 4 workers.
  - 5 Celery workers × concurrency 4.
  - Kafka: 3 brokers, 6 partitions, replication 2.
  - Postgres primary + read replica.
  - Production memory limits.

**Rule:** any change to one compose file → check the other. Same env var keys in both, different values per environment.

## Section 6 — Architecture quick reference

**Multi-tenancy:** row-level `tenant_id` on every Postgres/Mongo record. Qdrant: separate collection per tenant per content type. Neo4j: database per tenant. Redis: namespaced keys `t:{tenant_id}:...`. MinIO: bucket per tenant. Kafka: shared topics, `tenant_id` in event headers.

**Roles (5):** `platform_superadmin` (me, creator), `platform_support` (me, support), `tenant_admin`, `controller` (approves big financial decisions), `analyst` (daily AR work), `viewer` (read-only).

**Kafka topics (10):** `invoice.ingested`, `email.received`, `email.classified`, `dispute.detected`, `dispute.resolved`, `payment.applied`, `bank.line.received`, `dunning.scheduled`, `dunning.sent`, `audit.event`.

**Consumers (9):** 3 LLM agents (`dispute_detector`, `dunning_drafter`, `ai_ask_handler`), 1 hybrid (`cash_applier`), 1 small ML (`email_classifier` DistilBERT), 4 pure Python (`salesforce_writer`, `odoo_writer`, `analytics_aggregator`, `audit_logger`).

**Caches (7 layers):**
1. LLM exact-match (Redis, 6h TTL, key includes context-hash → auto-invalidates).
2. LLM semantic (Qdrant, 0.97 cosine threshold) — second tier on top of #1.
3. Embedding (Redis, 30d TTL, deterministic so no real invalidation).
4. Retrieval result (Redis, 15min TTL, version-counter invalidation).
5. External API read (Redis, 60s TTL, explicit invalidate on write).
6. Aggregation (Postgres materialized views, 1h refresh).
7. In-process (Python memory, process lifetime).
+ Static asset (Nginx + browser, 1y, content-hash filenames).

**Rate limiting:** Nginx edge per-IP + FastAPI/Redis per-user post-auth + per-(IP, email) for login (defeats shared-WiFi false positives) + tenant-level daily caps on LLM calls and emails.

**Circuit breakers (pybreaker):** wrap OpenAI, Salesforce, Odoo, Gmail, vLLM. Each has its own fallback (cache, queue, alt provider).

**Auth:** JWT (15 min) + refresh token (httpOnly cookie, hashed in DB) + Google OAuth path. RBAC enforced via FastAPI dependencies. All third-party credentials encrypted at rest with Fernet.

**LLM_BACKEND flag:** every LLM call routes through one `LLMClient` abstraction. `LLM_BACKEND=openai|anthropic|vllm_local`. Production default = `openai`. NEVER bypass the abstraction.

**Observability:** Prometheus (metrics), Grafana (4 dashboards: system / agents / business KPIs / LLM economics), Loki (logs), Jaeger (traces), Langfuse (LLM-specific), Ragas (CI eval).

**Deployment:**
- **Dev:** my laptop with Docker Compose profiles.
- **Production demo:** K3s on a single t3.xlarge EC2 (AWS).
- **vLLM:** Azure GPU VM, spun up only for benchmarks/senior demos. Shut down 95%+ of time.
- **DPO fine-tuning:** Google Colab T4 (free), NOT my laptop, NOT AWS.

## Section 7 — Final folder structure (target end state)

When the project is complete the repo will look like this. Don't try to create it all at once — each phase below builds a focused subset. Project root is `C:\code_projects\CRM_ERP_System\CRM_ERP_Application`.

```
CRM_ERP_Application/
├── README.md
├── .gitignore
├── .env.example
├── requirements-dev.txt
├── requirements-prod.txt
├── requirements-vllm.txt
├── docker-compose.yml
├── docker-compose.dev.yml
├── docker-compose.prod.yml
├── docs/
│   ├── ARCHITECTURE.md
│   ├── SAP_INTEGRATION_DESIGN.md
│   ├── DEPLOYMENT.md
│   └── RUNBOOK.md
├── benchmarks/
│   ├── vllm_vs_openai.md
│   └── load_test_500_users.md
├── evals/
│   ├── rag_quality/
│   ├── agent_decisions/
│   └── dpo_evaluation/
├── training/
│   └── dpo_finetune.ipynb
├── corpus/                    ← pre-generated demo data, see Section 8
│   ├── master_data.json
│   ├── msas/
│   ├── policies/
│   ├── emails/
│   ├── disputes/
│   ├── bank_statements/
│   ├── salesforce_imports/
│   ├── odoo_seeds/
│   ├── dpo_data/
│   └── eval_data/
├── nginx/
├── infra/
│   ├── k8s/
│   ├── prometheus/
│   ├── grafana/
│   ├── loki/
│   └── alembic/
├── scripts/
├── frontend/
│   └── src/
│       ├── pages/
│       │   ├── LandingPage.tsx
│       │   ├── LoginPage.tsx
│       │   ├── RegisterPage.tsx
│       │   ├── SetupWizard.tsx
│       │   ├── DashboardPage.tsx
│       │   ├── DisputeDetailPage.tsx
│       │   ├── DunningQueuePage.tsx
│       │   ├── CashApplicationPage.tsx
│       │   ├── AiAskPage.tsx
│       │   ├── CustomersPage.tsx
│       │   ├── CustomerDetailPage.tsx
│       │   ├── SettingsIntegrationsPage.tsx
│       │   ├── SettingsUsersPage.tsx
│       │   ├── SettingsPoliciesPage.tsx
│       │   ├── PlatformAdminPage.tsx
│       │   └── PlatformSupportPage.tsx
│       └── components/
└── src/
    ├── main.py
    ├── config.py
    ├── api/
    │   ├── graphql/
    │   ├── rest/
    │   └── webhooks/
    ├── auth/
    ├── tenancy/
    ├── llm/
    │   ├── client.py
    │   ├── openai_backend.py
    │   ├── anthropic_backend.py
    │   └── vllm_backend.py
    ├── cache/
    │   ├── llm_cache.py
    │   ├── embedding_cache.py
    │   ├── retrieval_cache.py
    │   └── external_api_cache.py
    ├── retrieval/
    │   ├── vector_search.py
    │   ├── pageindex_tools.py
    │   └── graphrag_tools.py
    ├── agents/
    │   ├── dispute_detector.py
    │   ├── cash_applier.py
    │   ├── dunning_drafter.py
    │   └── ai_ask.py
    ├── consumers/
    │   ├── email_classifier.py
    │   ├── salesforce_writer.py
    │   ├── odoo_writer.py
    │   ├── analytics_aggregator.py
    │   └── audit_logger.py
    ├── workers/
    │   ├── celery_app.py
    │   ├── celery_beat_schedule.py
    │   └── tasks/
    ├── integrations/
    │   ├── salesforce.py
    │   ├── odoo.py
    │   ├── gmail.py
    │   └── bank_sftp.py
    ├── guardrails/
    ├── circuit_breakers/
    ├── observability/
    └── shared/
        ├── models/
        ├── schemas/
        ├── kafka/
        └── utils/
```

## Section 8 — Pre-generated demo data files (already created and downloaded)

I already have all the demo data files created and placed under `C:\code_projects\CRM_ERP_System\CRM_ERP_Application\corpus\`. The LLM does NOT need to regenerate any of these — they exist and the build phases reference them. If the LLM needs to inspect a specific file's structure, ask me to paste a sample.

The corpus is the **single source of truth** for the demo: every fictional company name, invoice number, contact email, and document filename is consistent across all files. All 10 customer companies are referenced consistently across CRM, ERP, MSAs, emails, disputes, and bank statements.

### `corpus/master_data.json`
The canonical definition of all demo entities. Contains:
- **1 demo tenant** (Al Futtaim Distribution LLC) — the company that "uses" our platform.
- **10 customer companies** with full details: name, industry, size, annual revenue, employees, billing address, contacts (primary + secondary, names + emails + phones), payment terms, credit limit, damage-claim window, late-payment penalty, jurisdiction, parent company, payment behavior archetype.
- **Corporate relationships:** TechMart Electronics LLC and Dubai Fashion Mart are subsidiaries of Emirates Retail Holdings — this is what GraphRAG queries will traverse.

The 10 customers are: TechMart Electronics LLC, Gulf Stars Trading Co., Al Rahma Foodstuff LLC, Dubai Fashion Mart, Emirates Retail Holdings, Sharjah Industrial Supplies, Abu Dhabi Hospitality Group, Al Noor Medical Supplies, Oasis Building Materials, Nova Logistics FZE.

### `corpus/msas/` — 10 Master Service Agreement PDFs
- One per customer (`msa_01_techmart.pdf`, `msa_02_gulfstars.pdf`, ... `msa_10_novalogistics.pdf`).
- Each is 8–15 pages with consistent structure (numbered sections 1–12) and customer-specific variation in payment terms, damage-claim windows, jurisdictions, liability caps, late-payment penalties.
- **Used in:** Phase 28 (PageIndex tree generation). The structural consistency lets PageIndex reliably navigate to "Section 7.3 — Damaged Goods Claims" across all 10 documents.
- **Used in:** Phase 15 — uploaded as attachments to Salesforce Account records during demo setup.

### `corpus/policies/` — 3 internal policy PDFs (for the demo tenant Al Futtaim Distribution)
- `policy_collections.pdf` (Collections Policy, ~10 pages) — dunning schedule, escalation triggers, write-off thresholds.
- `policy_credit.pdf` (Credit Policy, ~8 pages) — credit limits, approval matrix, country risk.
- `policy_dispute_handling.pdf` (Dispute Handling SOP, ~7 pages) — dispute categorization, resolution timelines, credit note rules.
- **Used in:** Phase 28 (PageIndex). These are tenant-wide rule lookups the agents reference.

### `corpus/salesforce_imports/`
- `salesforce_accounts.csv` — 10 rows ready for Salesforce Data Import Wizard (Phase 15).
- `salesforce_contacts.csv` — 25 contact rows (primary + secondary contact per customer plus extras).
- **Used in:** Phase 15 — bulk-import via Salesforce UI.

### `corpus/odoo_seeds/`
- `invoices.json` — 100 invoices distributed across the 10 customers with realistic aging (~35% paid, ~22% not yet due, ~20% overdue 1-30d, ~15% overdue 31-60d, ~8% overdue 60+d). Each invoice has invoice number, customer, amount AED, issued date, due date, paid date (if paid), line items per industry.
- `invoices.csv` — same data as flat CSV for inspection.
- `seed_odoo.py` — Python script that takes `invoices.json` and populates Odoo via XML-RPC.
- **Used in:** Phase 18 — running `seed_odoo.py` populates Odoo with the customers and 100 invoices.

### `corpus/emails/` — 50 customer email JSONs
- `emails.json` — array of 50 email records distributed: 20 payment confirmations, 10 disputes (4 damaged-goods, 3 pricing-errors, 2 delivery-delays, 1 quantity-mismatch), 10 remittance advices, 5 general queries, 5 noise/marketing.
- Each email has: from, to, subject, body, date, thread_id, references invoice numbers from `invoices.json` and customer names from `master_data.json`.
- `send_emails_demo.py` — script that, given a Gmail connection, sends these emails to the demo AR mailbox spaced over time, simulating arrival.
- **Used in:** Phase 27 (email ingestion to vector DB), Phase 36 (dispute detection agent end-to-end test), Phase 41 (email classifier training/evaluation).

### `corpus/disputes/` — 25 historical dispute records
- `disputes.sql` — INSERT statements for 25 historical disputes tied to specific customers and invoice numbers, each with resolution_notes (free-text, 100–200 words written in analyst voice). Some customers have multiple historical disputes (TechMart: 5, Al Noor: 4) for GraphRAG to find patterns.
- `disputes.json` — same data as JSON for non-SQL ingestion paths.
- **Used in:** Phase 30 (retrieval result eval), Phase 31 (Ragas baseline), Phase 36 (dispute detection agent has past examples to retrieve).

### `corpus/bank_statements/` — 7 days of MT940 bank statement files
- `statement_2026-04-22.mt940` through `statement_2026-04-28.mt940`.
- Realistic MT940 format used by UAE banks (Emirates NBD style). Each file has 15–30 lines: customer payments (some with clear references like "TT TRF - TechMart - INV0445", some ambiguous like "Payment AED 78500", some bulk covering multiple invoices), supplier payments out, bank charges, internal transfers.
- 5 deliberately ambiguous lines per file to make cash application non-trivial.
- All payment references match invoice numbers from `invoices.json`.
- **Used in:** Phase 20 (drop into fake SFTP), Phase 37 (cash application agent end-to-end test).

### `corpus/dpo_data/`
- `preference_pairs.jsonl` — 300 (prompt, chosen, rejected) triplets for DPO fine-tuning of the dunning email model. Each prompt is an invoice context; chosen/rejected are two dunning email drafts judged by rubric.
- `dpo_rubric.md` — the rubric used to judge: tone-match for aging bucket, no legal threats, professional UAE English, clarity, appropriate CTA.
- **Used in:** Phase 60 (DPO data validation), Phase 61 (Colab fine-tuning).

### `corpus/eval_data/`
- `rag_eval_set.json` — 30 (query, expected_chunks, expected_answer) triplets covering all three retrieval modes (vector, PageIndex, GraphRAG).
- `agent_eval_scenarios.json` — 30 scenarios with expected agent decisions: 10 dispute cases (correct resolution % and escalation), 10 cash application cases (correct match or escalation), 10 dunning cases (correct escalation level).
- **Used in:** Phase 31 (Ragas baseline), Phase 36–38 (agent end-to-end testing), CI eval.

### Total file inventory
- 1 `master_data.json`
- 13 PDFs (10 MSAs + 3 policies)
- 2 Salesforce CSVs
- 2 Odoo JSON/CSV + 1 seed script
- 1 emails JSON + 1 send script
- 2 disputes files (SQL + JSON)
- 7 MT940 statement files
- 1 DPO JSONL + 1 rubric
- 2 eval JSONs

**~34 data files total. They are NOT generated by the project's build phases — they are inputs the build phases consume.** When a phase says "ingest the demo emails," it means reading from `corpus/emails/emails.json`, not generating new data.

---

# PART B — PHASES (paste only the phase you're working on, with Part A and Part C)

> Phases are sequential. Each builds on the previous. If you've already done phases 1–N, tell the LLM "I've completed phases 1 through N, start me on phase N+1." Be ready to paste any earlier file the LLM asks for.

---

## Phase 1 — Project setup and Python environment

**Goal:** project folder exists, Python venv works, git initialized, three requirements files in place.

**Deliverable:** `python -c "import fastapi"` works inside the activated venv.

**LLM walks me through:** opening VS Code, opening the project root `C:\code_projects\CRM_ERP_System\CRM_ERP_Application` via File → Open Folder, opening terminal, creating Python venv with `python -m venv venv`, activating on PowerShell, creating `requirements-dev.txt` / `requirements-prod.txt` / `requirements-vllm.txt` with correct initial contents, installing dev requirements, running `git init`, creating `.gitignore`. Confirm `corpus/` folder is present and contains the pre-generated data files.

---

## Phase 2 — Folder scaffolding and Docker Compose base files

**Goal:** repo skeleton matches Section 7 layout, empty placeholder files in place, base compose files exist with no services yet.

**Deliverable:** `docker compose config` runs without errors.

**LLM walks me through:** creating the full directory tree under the project root (excluding `corpus/` which is already populated), creating `__init__.py` placeholders, writing valid YAML headers in `docker-compose.yml` and `docker-compose.dev.yml` with networks and volumes only, creating `.env.example`.

---

## Phase 3 — Postgres in Docker (port 5433) with Alembic

**Goal:** Postgres 16 runs in Docker on host port **5433**, Alembic configured, first empty migration valid.

**Deliverable:** I can connect to `localhost:5433` from DBeaver and run `alembic upgrade head` without errors.

**LLM walks me through:** adding Postgres service to compose with healthcheck, overriding host port to 5433 in dev override, setting up `infra/alembic/`, running `docker compose --profile core up -d postgres`, running `alembic init`, generating the initial empty migration, applying it.

---

## Phase 4 — Redis in Docker + Pydantic Settings config module

**Goal:** Redis runs in Docker; `src/config.py` reads env vars cleanly with type validation.

**Deliverable:** a smoke-test script connects to Redis and sets/gets a key.

**LLM walks me through:** adding Redis service to compose under profile `core` with 256MB memory limit, creating `src/config.py` with pydantic-settings defining all env vars, creating actual `.env`, running smoke test.

---

## Phase 5 — FastAPI skeleton with /health endpoint

**Goal:** FastAPI runs, `/health` returns 200 with system info (DB, Redis status).

**Deliverable:** `uvicorn src.main:app --reload` works; browser visit shows JSON.

**LLM walks me through:** creating `src/main.py`, `/health` endpoint, structlog setup, CORS middleware, request-ID middleware.

---

## Phase 6 — Postgres schema (tenants, users, refresh_tokens) with RLS

**Goal:** core platform tables exist via Alembic, with Row-Level Security policies active.

**Deliverable:** running migrations creates the tables. RLS visible in psql `\d+`.

**LLM walks me through:** creating SQLAlchemy models in `src/shared/models/`, generating Alembic auto-migration, manually adding RLS SQL in the migration, applying.

---

## Phase 7 — JWT + refresh token authentication

**Goal:** working `/auth/register-tenant`, `/auth/login`, `/auth/refresh`, `/auth/logout`. JWT (15 min) + refresh token rotation.

**Deliverable:** I can register a tenant, log in, get JWT pair, refresh, log out.

**LLM walks me through:** passlib bcrypt hashing, python-jose JWT setup, refresh-token cookie pattern (httpOnly, Secure, SameSite=Strict), implementing the four endpoints, testing with curl/HTTPie.

---

## Phase 8 — Multi-tenant middleware and tenant context injection

**Goal:** every authenticated request automatically has tenant context; ORM queries auto-filter by `tenant_id`.

**Deliverable:** test verifies user A can't see user B's tenant data through any endpoint.

**LLM walks me through:** `src/tenancy/middleware.py` extracting tenant_id and setting Postgres session variable, SQLAlchemy auto-filter base, FastAPI dependencies `get_current_user()` / `get_current_tenant()`.

---

## Phase 9 — RBAC with 5 roles

**Goal:** role-based access control on every protected endpoint.

**Deliverable:** analyst can hit analyst endpoints; viewer cannot. Cross-tenant admin blocked.

**LLM walks me through:** roles enum, `require_role(*roles)` factory, applying to sample endpoints, testing all role boundaries.

---

## Phase 10 — React frontend scaffold (Vite + Tailwind + Apollo)

**Goal:** `frontend/` builds with Vite, Tailwind works, Apollo Client connects.

**Deliverable:** `npm run dev` shows a styled "Hello, Cashflow Copilot" page.

**LLM walks me through:** click-by-click `npm create vite@latest`, Tailwind install + config, Apollo Client install, wiring providers in `main.tsx`, running dev server.

---

## Phase 11 — Login + Register pages

**Goal:** working login and register UI calling FastAPI auth endpoints.

**Deliverable:** I can register a tenant and first user from the UI, then log in.

**LLM walks me through:** `LoginPage.tsx`, `RegisterPage.tsx` with Tailwind forms, fetch calls to FastAPI auth endpoints, JWT storage in React state, refresh-cookie auto-handling, React Router setup.

---

## Phase 12 — GraphQL skeleton with Strawberry + empty Dashboard query

**Goal:** backend exposes `/graphql`, frontend Apollo fires `dashboard` query that returns empty placeholders.

**Deliverable:** dashboard page loads without errors.

**LLM walks me through:** Strawberry setup, `src/api/graphql/schema.py` with placeholder Query type, frontend `DashboardPage.tsx` firing the query.

---

## Phase 13 — Nginx reverse proxy + edge rate limiting

**Goal:** Nginx fronts both backend and frontend; per-IP rate limit configured.

**Deliverable:** `localhost:8080` serves frontend; `/api/*` and `/graphql` route to FastAPI; abuse gets 429.

**LLM walks me through:** `nginx/nginx.conf` and `conf.d/default.conf` with upstreams, locations, `limit_req_zone`, building frontend with `npm run build`, serving from Nginx.

---

## Phase 14 — Salesforce Developer Edition + Connected App

**Goal:** I have a Salesforce DE org with OAuth Connected App configured.

**Deliverable:** I have Consumer Key, Consumer Secret, and a refresh token.

**LLM walks me through:** click-by-click registration at developer.salesforce.com, Setup → App Manager → New Connected App, OAuth callback URL, scopes `api`/`refresh_token`/`offline_access`, waiting 10 min for activation, one-time OAuth flow with Postman or Python script.

---

## Phase 15 — Import master customer list to Salesforce

**Goal:** Salesforce has 10 customers + 25 contacts matching our master list.

**Deliverable:** all accounts visible in Salesforce UI.

**LLM walks me through:** click-by-click using the existing CSVs at `corpus/salesforce_imports/salesforce_accounts.csv` and `salesforce_contacts.csv`. Setup → Data → Data Import Wizard → Accounts and Contacts → upload → map → import. Then attaching the MSA PDFs from `corpus/msas/` to each Account's Files tab.

---

## Phase 16 — Salesforce sync Celery task (read-only)

**Goal:** Celery task pulls Salesforce accounts + contacts every 15 min and upserts into Postgres `customers` table.

**Deliverable:** running task manually populates Postgres customers table; Celery Beat schedules it.

**LLM walks me through:** `src/integrations/salesforce.py` (thin wrapper around `simple-salesforce`), `src/workers/celery_app.py` with Redis broker, sync task implementation, adding Celery + Beat services to compose under profile `integration`, Beat schedule entry.

---

## Phase 17 — Odoo Community in Docker

**Goal:** Odoo runs on `localhost:8069` with Accounting + Contacts modules enabled.

**Deliverable:** I can log into Odoo's web UI as admin.

**LLM walks me through:** adding Odoo + dedicated Postgres-for-Odoo to compose under profile `integration`, click-by-click database creation in Odoo UI, module activation. Tells me which other services to shut down for memory.

---

## Phase 18 — Seed Odoo with 100 invoices

**Goal:** Odoo has 10 customers + 100 invoices with realistic aging from `corpus/odoo_seeds/invoices.json`.

**Deliverable:** Odoo invoice list shows 100 invoices spread across the 10 customers.

**LLM walks me through:** running the existing `corpus/odoo_seeds/seed_odoo.py` script which uses `odoorpc` library to populate Odoo from the JSON. Verifying in Odoo UI.

---

## Phase 19 — Odoo sync Celery task

**Goal:** Celery task pulls Odoo invoices and upserts to Postgres `invoices` table every 15 min.

**Deliverable:** Postgres `invoices` table populated from Odoo.

**LLM walks me through:** `src/integrations/odoo.py`, sync task, Beat schedule, manual run + verify.

---

## Phase 20 — Fake bank SFTP server + load pre-generated MT940 files

**Goal:** SFTP server runs on `localhost:2222`; the 7 pre-generated statement files from `corpus/bank_statements/` are loaded into the SFTP volume.

**Deliverable:** running pull task at 6 AM consumes them.

**LLM walks me through:** adding `atmoz/sftp` to compose, copying files from `corpus/bank_statements/` into the mounted volume, `src/integrations/bank_sftp.py` with paramiko, pull task.

---

## Phase 21 — Gmail API + OAuth + Pub/Sub push subscription

**Goal:** my demo Gmail wired up via Gmail API; inbound webhooks fire on new emails.

**Deliverable:** sending an email to my demo Gmail triggers `/webhooks/gmail`.

**LLM walks me through:** click-by-click in Google Cloud Console (enable Gmail API + Pub/Sub, OAuth consent screen, add test users, create credentials), one-time OAuth to get refresh tokens, Pub/Sub topic and push subscription pointing to ngrok URL, Gmail watch on the mailbox.

---

## Phase 22 — Webhook endpoints (Gmail, Salesforce, Odoo)

**Goal:** three webhook endpoints with HMAC verification, producing Kafka events.

**Deliverable:** webhook delivery from each source publishes to correct Kafka topic.

**LLM walks me through:** adding Kafka to compose (KRaft single-broker for dev), creating `src/api/webhooks/{gmail,salesforce,odoo}.py`, signature verification, event publishing, testing with ngrok.

---

## Phase 23 — Tenant Setup Wizard frontend (5 steps)

**Goal:** multi-step wizard for connecting Salesforce, Odoo, Gmail, Bank SFTP, dunning rules.

**Deliverable:** stepping through saves all credentials encrypted to Postgres.

**LLM walks me through:** `frontend/src/pages/SetupWizard.tsx` with 5-step state machine, OAuth-triggering buttons for SF/Gmail, forms for Odoo/Bank/Rules, backend endpoints encrypting with Fernet and storing in `tenants.*_config` JSONB.

---

## Phase 24 — Upload demo policies + MSAs to MinIO

**Goal:** the 13 PDFs from `corpus/msas/` and `corpus/policies/` are uploaded to MinIO buckets so PageIndex can later access them.

**Deliverable:** files visible via MinIO Console.

**LLM walks me through:** adding MinIO to compose, creating tenant bucket, upload script that reads from `corpus/msas/` and `corpus/policies/`.

---

## Phase 25 — Qdrant + per-tenant collections

**Goal:** Qdrant runs in Docker; init script creates 4 collections per tenant.

**Deliverable:** collections exist for demo tenant, empty but configured.

**LLM walks me through:** adding Qdrant to compose under profile `rag`, telling me which containers to shut down first, init script creating `emails_{tenant}`, `resolutions_{tenant}`, `customer_notes_{tenant}`, `semantic_cache_{tenant}` with `VectorParams(size=1024, distance=COSINE)`.

---

## Phase 26 — Embedding pipeline + embedding cache (Cache 2)

**Goal:** `embed(text)` returns a vector; hits Redis cache on repeats. Uses BAAI/bge-large-en-v1.5 locally.

**Deliverable:** running same text twice — second call from cache, observable in logs.

**LLM walks me through:** adding sentence-transformers to dev requirements, `src/cache/embedding_cache.py` with Redis SHA256 keys, lazy model load.

---

## Phase 27 — Email embedding ingestion

**Goal:** the 50 demo emails from `corpus/emails/emails.json` are loaded into Postgres, chunked, embedded, and stored in `emails_{tenant}` Qdrant collection.

**Deliverable:** sample query against Qdrant returns relevant chunks.

**LLM walks me through:** load script that reads `corpus/emails/emails.json` and bulk-inserts to Postgres `email_messages` table, Celery task `ingest_emails_to_vector`, sample query.

---

## Phase 28 — PageIndex tree generation for MSAs and policies

**Goal:** for each PDF in `corpus/msas/` and `corpus/policies/`, a PageIndex tree is built and persisted.

**Deliverable:** querying "damaged goods notification window" against TechMart's MSA returns the correct clause.

**LLM walks me through:** PageIndex client setup, `src/retrieval/pageindex_tools.py`, build task for all 13 corpus PDFs, persistence, sample queries.

---

## Phase 29 — Neo4j + per-tenant database + entity population

**Goal:** Neo4j runs; separate database per tenant; customer/contact/invoice nodes + relationships from Postgres.

**Deliverable:** Cypher `MATCH (c:Customer)-[:IS_SUBSIDIARY_OF]->(p) RETURN c, p` returns Emirates Retail Holdings → TechMart, Dubai Fashion Mart relationships.

**LLM walks me through:** adding Neo4j to compose under profile `rag` (1GB heap), telling me to shut down Odoo first, init script per tenant, populate task, Neo4j Browser verification.

---

## Phase 30 — Three retrieval tools with consistent interface

**Goal:** `vector_search`, `pageindex_query`, `graphrag_query` callable with consistent shape; retrieval result cache (Cache 3) with version-counter invalidation.

**Deliverable:** sample queries demonstrate all three modes.

**LLM walks me through:** finalizing the three tools, version-counter cache logic in Redis, sample queries.

---

## Phase 31 — Ragas baseline evaluation

**Goal:** the existing eval set at `corpus/eval_data/rag_eval_set.json` runs through Ragas.

**Deliverable:** `evals/rag_quality/baseline_metrics.json` with context_precision, context_recall, answer_relevance, faithfulness.

**LLM walks me through:** `evals/rag_quality/run_eval.py` reading the existing eval set, running baseline.

---

## Phase 32 — LLMClient abstraction with LLM_BACKEND flag

**Goal:** every LLM call goes through `LLMClient.generate()`; switching `LLM_BACKEND` env routes to different provider with no code change.

**Deliverable:** flipping `.env` to `LLM_BACKEND=anthropic` and restarting routes calls to Anthropic.

**LLM walks me through:** `src/llm/client.py` abstract interface, `openai_backend.py`, `anthropic_backend.py`, `vllm_backend.py` (HTTP client to vLLM endpoint), pybreaker wrapping each.

---

## Phase 33 — LLM exact-match cache (Cache 1a)

**Goal:** identical normalized prompts return cached responses within 6h TTL.

**Deliverable:** identical prompt twice → second call <50ms, $0 cost, observable in logs.

**LLM walks me through:** `src/cache/llm_cache.py` with normalization (strip, collapse whitespace, lowercase) + SHA256, key includes (model, temperature, prompt, context-hash, prompt-version), wrapping LLMClient.

---

## Phase 34 — LLM semantic cache (Cache 1b)

**Goal:** paraphrased prompts (cosine ≥ 0.97) return cached responses.

**Deliverable:** "Summarize TechMart's dispute history" then "Give me a summary of TechMart's dispute" → semantic cache hit.

**LLM walks me through:** using `semantic_cache_{tenant}` Qdrant collection, on exact-miss embed prompt and search, threshold 0.97, on real LLM call store both tiers.

---

## Phase 35 — Guardrails AI integration

**Goal:** every critical LLM call passes through validators (PII, JSON schema, grounded numbers, jailbreak).

**Deliverable:** adversarial input (PII leak, hallucinated invoice number) caught and re-asked or escalated.

**LLM walks me through:** `src/guardrails/validators.py` with DetectPII, ValidJson, custom GroundedNumbers, custom JailbreakDetect, optional config on LLMClient.

---

## Phase 36 — Dispute Detection Agent (LangGraph)

**Goal:** `email.classified` (dispute) → 8-step graph runs → Postgres dispute record created. Use the existing dispute emails from `corpus/emails/emails.json` for testing.

**Deliverable:** sending a synthetic dispute email triggers the agent end-to-end.

**LLM walks me through:** `src/agents/dispute_detector.py` LangGraph state machine, Kafka consumer process, MongoDB trace persistence (adds MongoDB to compose if not yet), end-to-end test using one of the 10 dispute emails from the corpus.

---

## Phase 37 — Cash Application Agent

**Goal:** `bank.line.received` triggers matching to invoices; ≥0.95 confidence auto-applies, below goes to review queue. Test with the pre-generated MT940 files from `corpus/bank_statements/`.

**Deliverable:** seeded bank lines auto-apply where references match; ambiguous lines queued.

**LLM walks me through:** `src/agents/cash_applier.py` (mostly rule-based, LLM fallback for unparseable refs), writing `payment_applications` rows.

---

## Phase 38 — Dunning Drafter Agent

**Goal:** Beat-scheduled at 5 AM identifies overdue invoices, generates draft emails per invoice with tone calibrated to aging.

**Deliverable:** scheduler creates `dunning_emails` rows in `draft` status.

**LLM walks me through:** `src/agents/dunning_drafter.py`, tone logic (0-7 friendly / 8-30 firm / 31-60 urgent / 60+ final), LLMClient call, Guardrails (no legal threats, tone check), persisting drafts.

---

## Phase 39 — `/ai/ask` Conversational Agent with memory

**Goal:** chat-style agent uses 11 tools (RAG + Postgres queries + external + draft) to answer questions.

**Deliverable:** asking "What's TechMart's group exposure?" returns synthesized answer pulling Postgres + Neo4j.

**LLM walks me through:** `src/agents/ai_ask.py` LangGraph tool-calling agent, tool registration with descriptions, memory layers (Redis short-term buffer, rolling summary, Postgres user prefs), frontend chat UI in `AiAskPage.tsx`.

---

## Phase 40 — Outbound email sending via Gmail API

**Goal:** approved dunning drafts sent from tenant's connected Gmail mailbox.

**Deliverable:** clicking "Send" delivers email to customer's inbox.

**LLM walks me through:** `src/integrations/gmail.py` send function, `src/workers/tasks/send_email.py` Celery task with circuit breaker, frontend Send button → REST → Celery task.

---

## Phase 41 — Email classifier (DistilBERT)

**Goal:** new inbound emails classified into `dispute` / `payment_confirmation` / `remittance` / `general` / `noise`. Validate against the 50 labeled emails in `corpus/emails/emails.json`.

**Deliverable:** different email types correctly classified within 5 seconds.

**LLM walks me through:** pre-trained DistilBERT classifier (or fine-tune on synthetic set), `consumer-email-classifier` process subscribed to `email.received`, publishes `email.classified`.

---

## Phase 42 — All remaining caches (4, 5, 6, static)

**Goal:** external API cache, aggregation matviews, in-process cache, static asset cache all in place.

**Deliverable:** materialized views refresh hourly, lru_cache active, Nginx serves static with 1y Cache-Control.

**LLM walks me through:** Cache 4 (Salesforce/Odoo wrappers with 60s Redis TTL + invalidate-on-write), Cache 5 (`dashboard_kpis_mv` matview + Beat refresh), Cache 6 (lru_cache on tokenizer/regex/validators), Cache 7 (Nginx + Vite content-hash builds).

---

## Phase 43 — All circuit breakers

**Goal:** pybreaker wraps every external dep with service-specific fallbacks.

**Deliverable:** simulated OpenAI outage trips breaker; subsequent requests fast-fail and use fallback.

**LLM walks me through:** wrapping OpenAI/Salesforce/Odoo/Gmail/vLLM, fallback strategies (cache → queue, stale cache, alt provider), exposing breaker state as Prometheus metric, testing.

---

## Phase 44 — Two-layer rate limiting

**Goal:** Nginx edge + FastAPI/Redis per-user + per-(IP, email) for login + per-tenant daily caps.

**Deliverable:** various abuse scenarios get correct 429 responses without false-positive on shared WiFi.

**LLM walks me through:** Nginx `limit_req_zone`, slowapi per-user limits per endpoint, login limited by `(IP, email)`, per-tenant counters in Redis with midnight rollover.

---

## Phase 45 — Postgres read replica + PgBouncer split

**Goal:** in `docker-compose.prod.yml`, streaming replica exists; app uses separate read/write pools.

**Deliverable:** dashboard reads route to replica; mutations to primary.

**LLM walks me through:** postgres-replica service, streaming replication config, PgBouncer pools, `src/shared/db.py` exposing `read_db` and `write_db`, GraphQL resolvers using `read_db`.

---

## Phase 46 — Frontend page: Dashboard with real data

**Goal:** `DashboardPage.tsx` shows real KPIs, pending disputes, dunning drafts, payment review queue.

**Deliverable:** logged-in analyst sees live data from their tenant.

**LLM walks me through:** GraphQL queries for `kpis`, `pendingDisputes`, `dunningDrafts`, `paymentApplications`, resolvers reading matview + Postgres, frontend cards/lists/click-throughs.

---

## Phase 47 — Frontend page: Dispute detail + approval

**Goal:** `DisputeDetailPage.tsx` shows agent's recommendation with cited context; approve/modify/reject buttons.

**Deliverable:** approving updates Postgres, fires Kafka event, downstream consumers act.

**LLM walks me through:** `dispute(id)` GraphQL query, page UI, REST `POST /disputes/{id}/approve`, full-loop test.

---

## Phase 48 — Frontend page: Dunning queue + send

**Goal:** `DunningQueuePage.tsx` lists drafts with review-and-send drawer.

**Deliverable:** I can review and send dunning emails from UI.

**LLM walks me through:** GraphQL `dunningDrafts`, list + drawer with subject/body/edit/send/skip, wiring Send to Celery task.

---

## Phase 49 — Frontend page: Cash application review

**Goal:** `CashApplicationPage.tsx` shows ambiguous bank lines for analyst review.

**Deliverable:** analyst can approve auto-suggested matches or pick custom invoices.

---

## Phase 50 — Frontend pages: Customer list + detail

**Goal:** `CustomersPage.tsx` and `CustomerDetailPage.tsx` show master data, history, group exposure (Neo4j).

---

## Phase 51 — Frontend pages: Settings (integrations, users, policies)

**Goal:** tenant_admin can manage integrations (re-run wizard), users (invite, change role), credit/collections policies.

---

## Phase 52 — Frontend pages: Platform admin and support

**Goal:** `PlatformAdminPage.tsx` (superadmin) and `PlatformSupportPage.tsx` (support, read-only) for cross-tenant administration.

---

## Phase 53 — Public landing page

**Goal:** `LandingPage.tsx` at `/` is the marketing front. Pitch, features, CTA, my contact info.

**Deliverable:** unauthenticated visitors see a polished SaaS landing page.

---

## Phase 54 — Prometheus + custom metrics

**Goal:** Prometheus scrapes FastAPI/Celery/Kafka/Postgres/Redis; custom metrics for cache hit rate, breaker state, agent run duration, LLM cost per tenant.

**Deliverable:** `localhost:9090` shows live metrics.

**LLM walks me through:** adding Prometheus to compose under profile `observability` (tells me what to disable for memory), instrumenting FastAPI with prometheus-client, instrumenting Celery, custom metrics.

---

## Phase 55 — Grafana with 4 dashboards

**Goal:** dashboards: system health, agent performance, business KPIs, LLM economics.

**Deliverable:** all four populated with real data.

**LLM walks me through:** adding Grafana to compose, file-provisioning datasources and dashboards, building each dashboard's panels with PromQL.

---

## Phase 56 — Loki + Promtail log aggregation

**Goal:** all container logs flow to Loki, queryable in Grafana.

---

## Phase 57 — Jaeger + OpenTelemetry distributed tracing

**Goal:** single user request traces end-to-end through FastAPI → Celery → Kafka → external APIs.

---

## Phase 58 — Langfuse for LLM observability

**Goal:** every LLM call logged with prompt, response, tokens, cost, latency.

**Deliverable:** Langfuse UI shows live LLM calls.

**LLM walks me through:** self-hosting Langfuse via compose, updating LLMClient to send each call's data.

---

## Phase 59 — Locust load test at 500 concurrent users

**Goal:** Locust scenario at 500 concurrent with realistic mix; SLA targets met.

**Deliverable:** `benchmarks/load_test_500_users.md` with charts.

**LLM walks me through:** writing `tests/load/locustfile.py`, running against deployed environment (not laptop), identifying bottlenecks, tuning, documenting.

---

## Phase 60 — DPO preference dataset (already generated)

**Goal:** verify `corpus/dpo_data/preference_pairs.jsonl` exists with 300 (prompt, chosen, rejected) triplets and the rubric `corpus/dpo_data/dpo_rubric.md`.

**Deliverable:** I manually spot-check 20 pairs.

**LLM walks me through:** loading the JSONL, sampling 20, reviewing per the rubric, confirming or flagging issues.

---

## Phase 61 — DPO fine-tuning on Google Colab

**Goal:** LoRA adapter (~60 MB) uploaded to HuggingFace Hub.

**Deliverable:** I can download the adapter and load with peft.

**LLM walks me through:** `training/dpo_finetune.ipynb` in Colab, free T4 connection, TRL DPOTrainer + QLoRA + Llama 3.1 8B base, ~3h training, HF upload. The notebook reads `preference_pairs.jsonl` from HuggingFace dataset upload (or mounted Google Drive).

---

## Phase 62 — Provision Azure GPU VM and install vLLM

**Goal:** Azure NC-series VM running vLLM serving Llama 3.1 8B + DPO LoRA on port 8000.

**Deliverable:** I can `curl` the Azure VM's vLLM endpoint and get a completion.

**LLM walks me through:** click-by-click in Azure Portal (resource group, NC6s_v3 or NCas_T4_v3 VM, SSH, port 8000), SSH from laptop, install CUDA + `requirements-vllm.txt` ON AZURE VM ONLY, pull model + adapter from HF, start vLLM as systemd service.

---

## Phase 63 — vLLM vs OpenAI benchmark

**Goal:** 300-prompt replay against both backends, results documented.

**Deliverable:** `benchmarks/vllm_vs_openai.md` with latency p50/p95, throughput, cost-per-1M-tokens, quality, crossover analysis.

**LLM walks me through:** writing `benchmarks/run_benchmark.py`, running at concurrency=1/10/50, documenting, shutting down Azure VM.

---

## Phase 64 — Production deployment to AWS via K3s

**Goal:** the platform runs on a t3.xlarge EC2 with K3s; public URL accessible.

**Deliverable:** recruiters can visit the URL and see the demo.

**LLM walks me through:** converting prod compose to Kubernetes manifests in `infra/k8s/`, provisioning EC2, installing K3s, applying manifests, configuring domain + Let's Encrypt TLS, smoke test.

---

## Phase 65 — Documentation, README, demo video

**Goal:** README, ARCHITECTURE.md, SAP_INTEGRATION_DESIGN.md, DEPLOYMENT.md, RUNBOOK.md complete; 5–7 min demo video recorded.

**Deliverable:** repo is recruiter-ready.

**LLM walks me through:** README with business problem / demo GIF / architecture diagram / quickstart, each `docs/` file, recording demo video (Loom or OBS), embedding link.

---

## Phase 66 — OPTIONAL — MCP server exposing the platform

**Goal:** an MCP server exposes a subset of `/ai/ask` capabilities; Claude Desktop can connect.

**Skip if time is tight.** Not core to the AR product story.

---

# PART C — RULES THE LLM MUST FOLLOW (always paste with Part A)

1. View any file before modifying it. Never edit blindly.
2. Click-by-click guidance for every UI step. I am a fresher.
3. Three requirements files: know which deps go in which. GPU deps ONLY in `requirements-vllm.txt`, ONLY for the Azure VM.
4. Two compose files: any change to one → review the other. Same env vars in both, different values.
5. Postgres host port is **5433** in Docker (not 5432, because my native Postgres uses 5432).
6. Memory discipline: tell me what to shut down before bringing new services up. My laptop is 8 GB RAM.
7. Never install GPU libraries (torch+CUDA, vllm, flash-attn, bitsandbytes) on my laptop. Ever.
8. All LLM calls go through `LLMClient`. No direct OpenAI/Anthropic/vLLM calls anywhere else.
9. Tenant context everywhere: every Postgres query, every Redis key, every Qdrant collection, every Neo4j db, every Kafka event header.
10. Be willing to disagree with me. No sycophancy. If my idea is wrong, say so with reasons.
11. Search the web when uncertain. Don't guess.
12. Write code that runs. No placeholder comments, no "TODO: implement this."
13. End each session with a Handover Note (template below in Part D).
14. If you need a file I already created (including any from `corpus/`), ask me to paste it. I will.
15. **Project root path is `C:\code_projects\CRM_ERP_System\CRM_ERP_Application`.** All paths the LLM gives me are relative to this or absolute starting from this. Use Windows backslash conventions for path display. PowerShell is my terminal.
16. **The `corpus/` folder is pre-populated.** Don't ask me to regenerate any of those data files. They're inputs, not outputs.

---

# PART D — END-OF-SESSION HANDOVER TEMPLATE

When ending a session, the LLM should output a note in this exact form for me to paste into the next session:

```
## Handover — Phases X-Y — [date]

### Completed this session
- [bullet list of phases finished or progress made]

### State of the project
- Last commit: [hash if applicable]
- Compose profiles last running: [list]
- Database state: [migrations applied, seed data present]
- Open file edits not committed: [list]
- Currently set env vars worth knowing: [LLM_BACKEND=..., etc.]

### Next session starts with
- Phase Z: [one line description]

### Known issues / blockers
- [bullet list, or "none"]

### Files modified this session
- [list]
```

---

# END OF MASTER PROMPT

**For each new chat, paste:** Part A (Sections 1–8) + Part C (Rules) + the specific Phase from Part B you're working on.
**For deployment phases (62, 64), also useful to mention** my exact AWS / Azure setup details.
**For resuming mid-project**, also paste the previous session's Handover Note from Part D.
