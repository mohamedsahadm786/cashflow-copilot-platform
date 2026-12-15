# STRUCTURE.md — Target repository layout (2027 design)

Project root: `C:\code_projects\CRM_ERP_System\CRM_ERP_Application`

Folders are created phase by phase (see `docs/BUILD_PLAN.md`). This is the end state.

```
CRM_ERP_Application/
├── START_HERE.md                ← new session? read this first (read order + end-of-session checklist)
├── CHECKPOINT.md                ← the bookmark: current phase/step, next step (updated every step)
├── CLAUDE.md                    ← AI working rules for this repo
├── progress.md                  ← session-by-session history
├── systemdesign.md              ← architecture
├── STRUCTURE.md                 ← this file
├── TOOLS.md                     ← stack, versions, why
├── README.md                    ← public face: problem, demo video, diagram, quickstart, results
├── .gitignore  .env.example  Makefile  .pre-commit-config.yaml
│
├── docs/
│   ├── CONCEPT.md               ← what we build and why (decided)
│   ├── DECISIONS.md             ← ADRs with removal triggers
│   ├── BUILD_PLAN.md            ← milestones and phases
│   ├── BLUEPRINT.md             ← the detailed spec: tables, statuses, rules, workflows, events, endpoints
│   ├── BUILD_GUIDE.md           ← per-phase loop, definition of done, testing strategy, step-by-step phases
│   ├── BUILD_LOG.md             ← the log book: what we built, problems, fixes, lessons
│   ├── LEARN_FROM_ZERO.md       ← re-onboarding guide
│   ├── RESEARCH_2026-11.md      ← market and hiring evidence
│   ├── INTERVIEW_PREP.md        ← answers to the hard questions, filled in as we build
│   ├── discovery/               ← customer interview notes, ASP conversations (Track B)
│   ├── case-study/              ← FDE-style write-up: discovery → deployment → results
│   ├── runbooks/                ← failure modes, DR restore, incident notes
│   └── archive/2026-04/         ← the old April plan (read-only)
│
├── backend/                     ← Python (uv), one codebase, many processes
│   ├── pyproject.toml           ← dependency groups: dev, ml-cpu (never CUDA locally)
│   ├── src/cashflow/
│   │   ├── main.py              ← FastAPI app factory
│   │   ├── config.py            ← pydantic-settings (all env vars)
│   │   ├── api/                 ← REST routers, SSE, webhooks; 3.9: inbox.py ("needs a person": emails + open tasks; the audited original-email view)
│   │   ├── auth/                ← JWT, refresh tokens, RBAC, approval limits, OIDC SSO; 2.7 SSO: oidc.py (our OIDC client), sso.py (who it is), sso_flow.py (the sealed login cookie), sso_admin.py (make sso-config / invite)
│   │   ├── tenancy/             ← tenant context, RLS session setup
│   │   ├── db/                  ← SQLAlchemy models, sessions, Alembic migrations
│   │   ├── connectors/          ← base interface + odoo/, sap_b1/, dynamics_bc/, salesforce/ (4.0: client.py token + retries + API budget, connector.py SOQL → CRM DTOs, fake.py the in-process org, crm_tool.py `make crm-connect/-sync/-disconnect`, seed.py `make sf-seed`); mail/ (3.1a: base.py the MailboxConnector, fake.py the corpus mailbox; Gmail 3.1b, M365 later)
│   │   ├── mail/                ← 3.1a: limits.py (70 MB, 100 KB, 80 fetches/min), parse.py (RFC 5322 → stored fields), push.py (the Gmail Pub/Sub push token + body checks); 3.7: outbound.py (message decisions, the guarded send: allowlist + daily caps)
│   │   ├── einvoice/            ← PINT AE (UBL XML) parser, MLS status, mock ASP client
│   │   ├── bankfiles/           ← MT940, camt.053, CSV parsers → normalised bank lines; ingest.py (S3 + rows + events), accounts.py (2.4c: the tenant's registered accounts)
│   │   ├── storage/             ← ObjectStore: S3 / RustFS via boto3 (+ an in-memory store for tests)
│   │   ├── matching/            ← cash matching: clean.py, rules.py (R1–R6), subset_sum.py, service.py (apply, manual match), ai.py (2.4a), calibration.py + calibrations/ (2.4b maps + the auto-apply gate)
│   │   ├── evals/               ← the eval harness (2.6): report.py (one result per suite), gate.py (rules, compare, waivers), markdown.py (the report), golden.py (JSONL golden-set format)
│   │   ├── demo/                ← seed.py: the Rimalcrest demo tenant (`make seed-demo`); 3.9: disputes.py (`make demo-disputes` / `make demo-saga`: the production activities run by hand, from the recordings)
│   │   ├── disputes/            ← 3.4: history.py (the 25 past disputes from corpus/disputes → `disputes` rows). 3.6: case.py (the agent's input: validated fields only), tools.py (the 5 read-only tools, evidence + audit), agent.py (our own bounded tool loop + the code's checks, ADR-026), triage.py (open_dispute, recommend, store). 3.7: decisions.py (approve / modify / reject on the 1.4b engine), credit.py (the CreditNoteSaga's steps + the compensation policy), reply.py (the fixed EN/AR reply template, no model). 3.9: screen.py (evidence cards: a clause's section title + pages from the PageIndex tree, the other kinds' structured fields)
│   │   ├── crm/                 ← 4.0: holds.py (the sales-hold rule, open / release, `is_on_sales_hold` for 4.1)
│   │   ├── inbox.py             ← 3.9: why an email or task waits for a person (reason codes from the audit rows) and what to do
│   │   ├── search/              ← 3.4 hybrid search: documents.py (the text that stands for a dispute / an email), index.py (one vector per source per model, `content_sha256` cache, disputes.tsv), hybrid.py (HNSW vector + FTS + RRF k=60; results are structured fields only), backfill.py (`make embed-backfill TENANT=…`)
│   │   ├── collections/         ← tone policy, drafting, bilingual templates
│   │   ├── documents/           ← 3.5 PageIndex: parse.py (PDF → section tree by its numbering, pypdf, no model), summaries.py (≤ 60 words, `summarize_section`, cached by input hash), index.py (store `tenants/{t}/documents/{sha256}.pdf` + the tree), corpus.py (the demo's 13 PDFs; an MSA's customer = the Buyer on its cover), index_documents.py (`make index-documents TENANT=…`), lookup.py (`find_clause`: outline → ≤ 3 sections, checked in code)
│   │   ├── llm/                 ← gateway.py (ONLY entry point: complete(), 3.4 embed(), 3.6 complete_turn(): one tool-use turn, never on a quarantined call), providers/ (anthropic, openai, openrouter: Anthropic via OpenRouter, global only (ADR-031), local_embed: sentence-transformers on CPU), tiers, metering
│   │   ├── workflows/           ← Temporal workflows + activities, worker entrypoints; mail.py + mail_activities.py (3.1a: MailboxSync, EmailIngest, MailSubscriptionRenew), mail_sync.py (`make mail-sync`), disputes.py + dispute_activities.py (3.6: DisputeTriage; 3.7: the approval wait), credit_notes.py + credit_activities.py (3.7: CreditNoteSaga), crm.py + crm_activities.py (4.0: CrmSync, SalesHoldReview)
│   │   ├── events/              ← outbox writer, envelope schemas, postgres poller, kafka consumers; 6.2b connect_watchdog (CDC liveness on Kubernetes), k8s_proof (in-cluster proof steps)
│   │   ├── mcp/                 ← MCP server (tools, OAuth)
│   │   ├── audit/               ← hash-chained audit log
│   │   └── observability/       ← tracing.py (OTel setup, Langfuse tier filter, outbox inject/extract), genai.py (LLM span attributes, no text), logs.py (JSON lines), context.py (trace/tenant ContextVars)
│   └── tests/                   ← unit, integration (testcontainers), RLS isolation tests
│
│   (docs/demo/ holds the Demo 1 script DEMO_M1.md and its bank file, and the click-by-click walkthroughs WALKTHROUGH_3.7b.md, WALKTHROUGH_3.9.md)
│   (docs/learn/exams/ holds the closed-book exams for the ✍️ core pieces; answers go in exams/attempts/)
│
├── frontend/                    ← React 19 + Vite + TS + TanStack + Tailwind (1.9): src/api (client + generated schema.ts from openapi.json), src/pages (login, queue, line detail, reassign, invoices, audit, settings with its four tabs: limits, dual approval, email caps, bank accounts; 3.9: DisputesPage, DisputeDetail (facts, recommendation, citations, Approve / Modify / Reject), EvidenceCard, ReplyPanel, InboxPage ("Needs a person"), OriginalEmail (the untrusted plain-text view)), src/test
│   └── src/ (routes/, components/, api/ generated client, hooks/)
│
├── evals/                       ← golden sets + the gate (2.6): gate.py (suite registry + CLI), gates.toml (rules), waivers.toml, README.md, baselines/<suite>.json, cash/ (1.8 run.py + golden.json; 2.4a run_ai.py; 2.4b calibrate.py + synthetic_hard.json), email_classify/, email_extract/, retrieval/ (3.4: run_retrieval.py the suite against Postgres, compare_models.py + model_comparison.json the embedding-model choice, retrieval_cases.py, queries_ar.json), pageindex/ (3.5: run_pageindex.py the suite against Postgres + the chunk-search comparison, pageindex_cases.py, queries_ar.json), disputes/ (3.6: run_disputes.py the email-to-recommendation pipeline against Postgres, dispute_cases.py the corpus mapping + the generated cases), redteam/ (3.8, ADR-027: promptfooconfig.yaml + generate.py = promptfoo offline as the attack generator, fallback_attacks.py the deterministic generator, attacks_v1.json the frozen attack file, run_redteam.py the judge in code), reports/ (latest.md generated; 2.4b report); later dunning/
├── data/                        ← lakehouse: dbt project (dbt-duckdb), Iceberg sink config
├── training/                    ← bilingual fine-tune notebook + benchmark (GPU only, never laptop)
├── corpus/                      ← demo data (fixed and extended in M0; never regenerate wholesale)
│   ├── CORPUS.json              ← "today" in the data + tenant name
│   ├── master_data.json         ← customers + contacts: the single source of truth
│   ├── crm/                     ← 4.0: salesforce_seed.json (the demo org: 11 accounts, 36 contacts, 15 deals; from generate_crm.py)
│   ├── einvoices/               ← invoices/ (PINT AE XML) + mls/ (accept/reject messages)
│   ├── eval_data/               ← agent_eval_scenarios.json, rag_eval_set.json; 3.6: dispute_scenarios.json (20 generated dispute cases)
│   └── tools/                   ← rename_tenant, redate, fix_consistency, build_master_data (3.6: the customer group from the CRM text), generate_extras, generate_emails_extra, generate_dispute_scenarios (3.6), generate_crm (4.0), validate (+ tests)
│
├── deploy/
│   ├── compose/                 ← docker-compose.yml + profiles (laptop)
│   ├── helm/
│   │   ├── cashflow/            ← 6.2a app chart (ADR-037): api, mcp, worker-workflows, worker-agents, events, web, migrations hook, helm tests; values.yaml (prod defaults), values-k3d.yaml, values-byoc.yaml, values.schema.json, tests/ (helm-unittest), README.md
│   │   ├── platform-dev/        ← 6.2a dev/CI data services: CloudNativePG Cluster (PG 18 + pgvector) + roles bootstrap hook, Redis, RustFS, their NetworkPolicies, tests/; 6.2b `cdc.enabled` (Debezium managed role, logical WAL + slot cap)
│   │   ├── kafka-platform/      ← 6.2b (ADR-038): Kafka (Strimzi, KRaft node pools, TLS + SCRAM listener), KafkaTopics, KafkaUsers (ACLs), KafkaConnect + KafkaConnector, the Connect watchdog, NetworkPolicies; values.yaml (cloud), values-k3d.yaml, tests/
│   │   ├── image-policy/        ← 6.4 (ADR-040): Kyverno ImageValidatingPolicy (our images: digest, our cosign key, signed CycloneDX SBOM + SLSA v1 provenance) + ValidatingPolicy (third-party digest allowlist); values.yaml (prod), values-k3d.yaml (import path), values-k3d-registry.yaml (signed path), tests/
│   │   └── values/              ← values for upstream charts: temporal-k3d.yaml, cnpg-k3d.yaml, strimzi.yaml (6.2b), argocd-k3d.yaml (6.3), kyverno-k3d.yaml (6.4)
│   ├── connect/                 ← 6.2b Dockerfile of cashflow-connect (Strimzi Kafka 4.3.2 + the Debezium Postgres plugin, checksums verified)
│   ├── argocd/                  ← 6.3 GitOps (ADR-039): apps/ (the app-of-apps chart: AppProject `cashflow` + one Application per release, sync waves), envs/k3d/ (the bootstrap: root Application, its project, `default` locked; apps.yaml, cashflow.yaml = the env's overrides), namespaces/ (PSA-labelled, never pruned), git-server/ (CI's soft-serve)
│   ├── signing/                 ← 6.4: cosign.pub, the public half of the image-signing key (the private half: GitHub secrets only; scripts/signing_keygen.py)
│   └── k3d/                     ← cluster.yaml (6.2a: 1 server + 1 agent, k3s v1.37.2 by digest, 8080/8443)
│
├── infra/
│   ├── aws/                     ← 6.5 Terraform, Region variable (eu-north-1 for the project's account, me-central-1 for UAE customers; ADR-041, runbook docs/runbooks/aws.md, README.md: pins + costs)
│   │   ├── .tflint.hcl          ← tflint preset all + AWS ruleset 0.50.0 (every root and module)
│   │   ├── bootstrap/           ← once per account, kept: state bucket, KMS data + signing keys, ECR, budgets, GitHub OIDC roles (plan / apply / release), workload boundary, optional Route 53 zone
│   │   ├── envs/demo/           ← one session, destroyed after: VPC, EKS 1.37 + Karpenter IAM, RDS PG 18.7, Valkey, S3, Secrets Manager, Pod Identity roles; policies/ (LB Controller v3.7.0 reference IAM policy)
│   │   ├── envs/judge/          ← the competition box: m7i-flex.large, k3s by cloud-init (cloud-init.yaml.tftpl, amd64), SSM only
│   │   └── modules/pod-identity-role/ ← one IAM role for one workload via EKS Pod Identity (+ the boundary)
│   └── azure/                   ← 6.7 (Terraform, UAE North: VNet, AKS, Postgres Flexible, Blob, Key Vault)
│
├── observability/               ← otel-collector, prometheus rules, grafana dashboards, loki, tempo
├── loadtest/                    ← k6 or Locust scenarios
└── .github/workflows/           ← ci.yml (every job, incl. images + supply-chain), terraform.yml (6.5: path-filtered tf-check + plan), aws-apply.yml (6.5b: manual OIDC up / down / plan / cost-check, reviewed)
```
