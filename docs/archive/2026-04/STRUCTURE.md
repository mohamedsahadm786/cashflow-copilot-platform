# STRUCTURE.md — Complete Project File & Folder Structure

Project root: `C:\code_projects\CRM_ERP_System\CRM_ERP_Application`

```
CRM_ERP_Application/
│
├── CLAUDE.md                        ← AI context file (this project's brief)
├── TOOLS.md                         ← Tech stack + versions + phase mapping
├── STRUCTURE.md                     ← This file
├── README.md                        ← Public-facing project README (Phase 65)
├── .gitignore
├── .env                             ← Local secrets (never commit)
├── .env.example                     ← Template for .env
│
├── requirements-dev.txt             ← CPU-only; installs on laptop + AWS
├── requirements-prod.txt            ← Same as dev (AWS EC2)
├── requirements-vllm.txt            ← GPU deps; Azure VM ONLY
│
├── docker-compose.yml               ← Base service definitions
├── docker-compose.dev.yml           ← Laptop overrides (port 5433, 1 worker)
├── docker-compose.prod.yml          ← Prod overrides (3 replicas, 5 workers)
│
│── corpus/                          ← Pre-generated demo data (DO NOT regenerate)
│   ├── master_data.json             ← Canonical 10-customer + tenant definition
│   ├── msas/                        ← 10 MSA PDFs (msa_01_techmart.pdf … msa_10_novalogistics.pdf)
│   ├── policies/                    ← 3 policy PDFs (collections, credit, dispute_handling)
│   ├── salesforce_imports/          ← salesforce_accounts.csv, salesforce_contacts.csv
│   ├── odoo_seeds/                  ← invoices.json, invoices.csv, seed_odoo.py
│   ├── emails/                      ← emails.json (50 emails), send_emails_demo.py
│   ├── disputes/                    ← disputes.json, disputes.sql (25 historical)
│   ├── bank_statements/             ← statement_2026-04-22.mt940 … statement_2026-04-28.mt940
│   ├── dpo_data/                    ← preference_pairs.jsonl (300), dpo_rubric.md
│   └── eval_data/                   ← rag_eval_set.json (30), agent_eval_scenarios.json (30)
│
├── docs/
│   ├── ARCHITECTURE.md
│   ├── SAP_INTEGRATION_DESIGN.md    ← How to swap Odoo for SAP in production
│   ├── DEPLOYMENT.md
│   └── RUNBOOK.md
│
├── benchmarks/
│   ├── vllm_vs_openai.md            ← Phase 63 output
│   └── load_test_500_users.md       ← Phase 59 output
│
├── evals/
│   ├── rag_quality/
│   │   ├── run_eval.py              ← Ragas runner against rag_eval_set.json
│   │   └── baseline_metrics.json   ← Phase 31 output
│   ├── agent_decisions/
│   │   └── run_agent_eval.py        ← Agent eval runner
│   └── dpo_evaluation/
│       └── dpo_eval_results.json
│
├── training/
│   └── dpo_finetune.ipynb           ← Google Colab DPO training notebook (Phase 61)
│
├── nginx/
│   ├── nginx.conf
│   └── conf.d/
│       └── default.conf             ← Upstreams, locations, rate limits
│
├── infra/
│   ├── k8s/                         ← Kubernetes manifests (Phase 64)
│   │   ├── namespace.yaml
│   │   ├── api-deployment.yaml
│   │   ├── celery-deployment.yaml
│   │   ├── kafka-statefulset.yaml
│   │   ├── postgres-statefulset.yaml
│   │   ├── redis-deployment.yaml
│   │   └── ingress.yaml
│   ├── prometheus/
│   │   └── prometheus.yml
│   ├── grafana/
│   │   ├── datasources/
│   │   └── dashboards/              ← 4 dashboard JSON files
│   ├── loki/
│   │   └── loki-config.yaml
│   └── alembic/
│       ├── alembic.ini
│       ├── env.py
│       └── versions/                ← Migration files
│
├── scripts/
│   ├── init_qdrant.py               ← Creates per-tenant Qdrant collections
│   ├── init_neo4j.py                ← Creates per-tenant Neo4j databases
│   └── run_benchmark.py             ← vLLM vs OpenAI benchmark harness
│
├── tests/
│   └── load/
│       └── locustfile.py            ← 500-user load test (Phase 59)
│
├── frontend/
│   ├── package.json
│   ├── vite.config.ts
│   ├── tailwind.config.js
│   ├── tsconfig.json
│   ├── index.html
│   ├── public/
│   └── src/
│       ├── main.tsx
│       ├── App.tsx
│       ├── pages/
│       │   ├── LandingPage.tsx      ← Public marketing page (Phase 53)
│       │   ├── LoginPage.tsx        ← Phase 11
│       │   ├── RegisterPage.tsx     ← Phase 11
│       │   ├── SetupWizard.tsx      ← 5-step tenant onboarding (Phase 23)
│       │   ├── DashboardPage.tsx    ← Main analyst dashboard (Phase 46)
│       │   ├── DisputeDetailPage.tsx← Dispute + approve/reject (Phase 47)
│       │   ├── DunningQueuePage.tsx ← Review + send dunning (Phase 48)
│       │   ├── CashApplicationPage.tsx ← Ambiguous match review (Phase 49)
│       │   ├── AiAskPage.tsx        ← Chat sidebar (Phase 39)
│       │   ├── CustomersPage.tsx    ← Customer list (Phase 50)
│       │   ├── CustomerDetailPage.tsx ← Customer + group exposure (Phase 50)
│       │   ├── SettingsIntegrationsPage.tsx ← Re-run wizard (Phase 51)
│       │   ├── SettingsUsersPage.tsx ← Invite/manage users (Phase 51)
│       │   ├── SettingsPoliciesPage.tsx ← Credit/collections config (Phase 51)
│       │   ├── PlatformAdminPage.tsx ← Superadmin cross-tenant (Phase 52)
│       │   └── PlatformSupportPage.tsx ← Read-only support view (Phase 52)
│       ├── components/
│       │   ├── Navbar.tsx
│       │   ├── Sidebar.tsx
│       │   ├── DisputeCard.tsx
│       │   ├── DunningEmailDrawer.tsx
│       │   ├── KPIWidget.tsx
│       │   └── ChatMessage.tsx
│       ├── graphql/
│       │   ├── queries.ts           ← All GraphQL query definitions
│       │   └── mutations.ts
│       ├── hooks/
│       │   ├── useAuth.ts
│       │   └── useTenant.ts
│       └── lib/
│           ├── apolloClient.ts
│           └── auth.ts
│
└── src/
    ├── main.py                      ← FastAPI app factory
    ├── config.py                    ← Pydantic Settings (all env vars)
    │
    ├── api/
    │   ├── graphql/
    │   │   ├── schema.py            ← Strawberry root Query + Mutation
    │   │   ├── types/               ← Strawberry type definitions
    │   │   └── resolvers/           ← Per-feature resolvers
    │   ├── rest/
    │   │   ├── auth.py              ← /auth/login, /register, /refresh, /logout
    │   │   ├── disputes.py          ← /disputes/{id}/approve etc.
    │   │   ├── dunning.py           ← /dunning/{id}/send
    │   │   ├── invoices.py          ← /invoices/upload
    │   │   └── ai_ask.py            ← /ai/ask
    │   └── webhooks/
    │       ├── gmail.py             ← Gmail Pub/Sub push receiver
    │       ├── salesforce.py        ← Salesforce outbound messages
    │       └── odoo.py              ← Odoo webhook receiver
    │
    ├── auth/
    │   ├── jwt.py                   ← Token creation + validation
    │   ├── rbac.py                  ← require_role() dependency factory
    │   └── oauth_google.py          ← Google OAuth callback handler
    │
    ├── tenancy/
    │   ├── middleware.py            ← Inject tenant_id into request + Postgres session
    │   └── dependencies.py          ← get_current_user(), get_current_tenant()
    │
    ├── llm/
    │   ├── client.py                ← LLMClient abstraction (ONLY entry point for LLM calls)
    │   ├── openai_backend.py
    │   ├── anthropic_backend.py
    │   └── vllm_backend.py          ← HTTP client to vLLM endpoint
    │
    ├── cache/
    │   ├── llm_cache.py             ← Two-tier: exact-match (Redis) + semantic (Qdrant)
    │   ├── embedding_cache.py       ← SHA256 key, 30-day TTL
    │   ├── retrieval_cache.py       ← Version-counter invalidation
    │   └── external_api_cache.py    ← 60s TTL, explicit invalidate on write
    │
    ├── retrieval/
    │   ├── vector_search.py         ← Qdrant similarity search (emails, disputes)
    │   ├── pageindex_tools.py       ← PageIndex tree nav (MSAs, policies)
    │   └── graphrag_tools.py        ← Neo4j Cypher (customer relationships)
    │
    ├── agents/
    │   ├── dispute_detector.py      ← LangGraph 8-node dispute agent
    │   ├── cash_applier.py          ← Rules + LLM fallback for bank matching
    │   ├── dunning_drafter.py       ← DPO-tuned tone-calibrated email drafter
    │   └── ai_ask.py                ← Conversational agent with 11 tools + memory
    │
    ├── consumers/                   ← Kafka consumer processes (one per file)
    │   ├── email_classifier.py      ← DistilBERT classifier → email.classified
    │   ├── dispute_detector.py      ← Calls dispute_detector agent
    │   ├── cash_applier.py          ← Calls cash_applier agent
    │   ├── dunning_scheduler.py     ← Schedules dunning from dunning.scheduled
    │   ├── salesforce_writer.py     ← Writes resolutions back to Salesforce
    │   ├── odoo_writer.py           ← Writes payments/credit notes to Odoo
    │   ├── analytics_aggregator.py  ← Updates materialized views
    │   └── audit_logger.py          ← Appends to audit_events table
    │
    ├── workers/
    │   ├── celery_app.py            ← Celery instance (Redis broker)
    │   ├── celery_beat_schedule.py  ← All periodic task schedules
    │   └── tasks/
    │       ├── sync_salesforce.py   ← Pull customers/contacts every 15 min
    │       ├── sync_odoo.py         ← Pull invoices every 15 min
    │       ├── pull_bank_sftp.py    ← Pull MT940 daily at 06:00
    │       ├── ingest_emails.py     ← Chunk + embed emails into Qdrant
    │       ├── build_pageindex.py   ← Build PageIndex trees from PDFs
    │       ├── populate_graph.py    ← Sync Postgres → Neo4j entities
    │       ├── send_email.py        ← Send via Gmail API (with circuit breaker)
    │       └── refresh_matviews.py  ← REFRESH MATERIALIZED VIEW CONCURRENTLY
    │
    ├── integrations/
    │   ├── salesforce.py            ← simple-salesforce wrapper + cache
    │   ├── odoo.py                  ← odoorpc wrapper + cache
    │   ├── gmail.py                 ← Gmail API send + watch
    │   └── bank_sftp.py             ← paramiko SFTP + MT940 parser
    │
    ├── guardrails/
    │   └── validators.py            ← DetectPII, ValidJson, GroundedNumbers, JailbreakDetect
    │
    ├── circuit_breakers/
    │   └── breakers.py              ← pybreaker instances for OpenAI, SF, Odoo, Gmail, vLLM
    │
    ├── observability/
    │   ├── metrics.py               ← Prometheus custom metrics
    │   ├── tracing.py               ← OpenTelemetry setup
    │   └── langfuse_client.py       ← Langfuse per-call logging
    │
    └── shared/
        ├── models/
        │   ├── base.py              ← SQLAlchemy auto-tenant-filter declarative base
        │   ├── tenant.py            ← tenants, platform_users
        │   ├── user.py              ← users, refresh_tokens
        │   ├── customer.py          ← customers
        │   ├── invoice.py           ← invoices, payments, payment_applications
        │   ├── dispute.py           ← disputes
        │   ├── email_message.py     ← email_messages
        │   ├── bank_statement.py    ← bank_statement_lines
        │   └── dunning.py           ← dunning_emails
        ├── schemas/
        │   └── kafka_events.py      ← Pydantic models for all 10 Kafka event types
        ├── kafka/
        │   ├── producer.py          ← Shared Kafka producer
        │   └── topics.py            ← Topic name constants
        └── utils/
            ├── crypto.py            ← Fernet encrypt/decrypt for stored credentials
            └── pagination.py        ← Cursor-based pagination helpers
```

## Kafka topics (10)
`invoice.ingested` · `email.received` · `email.classified` · `dispute.detected` · `dispute.resolved`
`payment.applied` · `bank.line.received` · `dunning.scheduled` · `dunning.sent` · `audit.event`

## Postgres tables (core)
`tenants` · `platform_users` · `users` · `refresh_tokens` · `customers` · `invoices`
`payments` · `payment_applications` · `disputes` · `email_messages` · `bank_statement_lines`
`dunning_emails` · `audit_events` + **`dashboard_kpis_mv`** (materialized view)
