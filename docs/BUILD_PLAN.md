# BUILD_PLAN.md — Cashflow Copilot 2027

This replaces the April 66-phase plan, which is kept in `docs/archive/2026-04/`.

**Principles:**
1. **Every milestone ends in a demo** you could show in an interview.
2. **The product works first; heavy infrastructure comes after.** Kafka, Kubernetes and Terraform arrive once there is a real system to deploy. That is also how real companies adopt them.
3. **Every phase has a proof:** a test, a metric, a screenshot, or a written note. "It runs" is not proof.
4. **Every heavy component gets its ADR before it is built** (`docs/DECISIONS.md`).
5. **You learn each piece as you build it.** Each phase lists what to understand well enough to explain in an interview. Write those answers into `docs/INTERVIEW_PREP.md` when the phase ends.
6. **Laptop discipline:** 8 GB RAM, no GPU, Docker Postgres on **5433**, one Compose profile at a time.

Phases are units of work, not weeks. Progress is tracked in `progress.md`.

---

## Track A: the build

### M0 Foundation and data repair
| # | Phase | Proof | Learn |
|---|---|---|---|
| 0.1 | Repo init: git, `.gitignore`, uv `backend/` skeleton, ruff/mypy/pytest, pre-commit, Makefile | `make check` passes | uv, project layout, pre-commit |
| 0.2 | GitHub repo + CI v1 (lint, types, tests on PR) | Green CI badge | GitHub Actions basics |
| 0.3 | **Verify the PINT AE spec:** does a payment status exist? Note the fields and MLS codes we will use | `docs/discovery/pint-ae-notes.md` | Peppol, UBL, the 5-corner model |
| 0.4 | Data repair, part 1: rename the demo tenant to a fictional company; re-date everything relative to an `AS_OF_DATE`; create `master_data.json` | Script plus a diff report | Synthetic data hygiene |
| 0.5 | Data repair, part 2: check eval numbers against `invoices.csv`; fix the 59-day "60+" label; add 20 Arabic/bilingual emails, 3 camt.053 files, 3 CSV bank exports, 10 PINT AE invoice XMLs with MLS accept/reject samples | Validation script passes | Data contracts |
| 0.6 | Compose `core` profile: Postgres 5433, Redis, Temporal dev server, RustFS (S3; ADR-022) | `docker compose --profile core up` is healthy | Compose profiles, healthchecks |

### M1 Core slice: tenants, invoices, bank files, cash matching, review queue
| # | Phase | Proof | Learn |
|---|---|---|---|
| 1.1 | FastAPI skeleton: config, structured logging, request IDs, `/healthz`, `/readyz` | Tests | App factory, settings |
| 1.2 | Schema v1 with Alembic: tenants, users, customers, invoices, bank_lines, allocations, approvals, audit_log | Migration up and down | Migrations, constraints |
| 1.3 | **RLS tenancy:** session `app.tenant_id`, policies on every table, app role without BYPASSRLS | **Isolation test: a raw SQL read as the app role returns 0 rows of another tenant** | RLS, pool vs silo |
| 1.4 | Auth, in two PRs. **1.4a:** register tenant, login, refresh rotation, logout, RBAC roles, login rate limits. **1.4b:** amount-based approval limits, per-user and per-tenant API rate limits | Role-boundary tests; approval boundary tests | JWT, refresh rotation, RBAC, rate limiting |
| 1.5 | Hash-chained append-only audit log | Tamper test detects an edited row | Audit design |
| 1.6 | Two PRs. **1.6a:** Odoo 19 in Compose (`erp` profile) + seed script + the JSON-2 Odoo connector behind the `ErpConnector` interface, contract-tested against a fake and the real Odoo. **1.6b:** `connections` (encrypted secrets, cursor) + the idempotent upsert sync with outbox rows | 1.6a: contract tests on real Odoo; 1.6b: 100 invoices synced; re-running syncs 0 duplicates | Connector design, idempotency |
| 1.7 | Bank file parsers: MT940, camt.053, CSV, normalised to `bank_lines` | Parser tests on all corpus files | Bank formats, property-based tests |
| 1.8 | Cash matching v1, **rules only**: exact reference, amount + customer, multi-invoice sums, partials, with confidence scores | `evals/cash` baseline: precision and recall | Matching algorithms |
| 1.9 | Frontend scaffold: login, tenant switcher (platform admin only), invoice list, **cash review queue** with approve/reassign | Screen recording | React 19, TanStack, generated client |
| 1.10 | **Demo 1:** upload a bank file → see auto-applied and queued lines → approve one → audit entry | 2-minute video + README section | Telling the story |

### M2 AI foundations: gateway, Temporal, observability, eval CI
| # | Phase | Proof | Learn |
|---|---|---|---|
| 2.1a | LLM gateway core: task classes, tier → provider, versioned prompts, structured output + one repair, per-tenant metering (`llm_usage`), budgets (reserve/settle), record/replay fixtures | Unit tests on replay, with no network; the real Redis/Postgres stores in `test-int` | Gateway design, budgets |
| 2.1b | Provider adapters (Anthropic, OpenAI) with structured output and prompt caching; first `record` run | A recorded call replays in CI; cache reads > 0 on the second call | Provider APIs, caching |
| 2.2 | Circuit breakers and fallback within the tier; per-tenant daily caps | Simulated outage test | Resilience patterns |
| 2.3 | Temporal: worker processes, `BankStatementIngest` and `CashApplication` workflows, approval as a Temporal signal | Kill the worker mid-run; the workflow resumes | Durable execution, signals, timers |
| 2.3d | **Payment write-back to the ERP** (`erp-writer` consumer: `ar.payment.applied` → `register_payment`, ref = event id; a refusal → a controller task) | A real Odoo invoice gets the payment once, even when delivered twice | At-least-once + idempotent writes |
| 2.4 | Cash matching v2: LLM for ambiguous references (remittance emails, fuzzy names), calibrated confidence. **Plus re-matching** (user, 20 Nov 2026): after an `ErpSync` brings new or changed invoices, the rules run again over the tenant's `unmatched` lines (a payment that arrived before its invoice was synced) | Eval: higher recall with precision ≥ 0.99 at auto-apply; a line unmatched before the sync is matched after it | Calibration, thresholds |
| 2.4c | **Statement account check** (the user, 21 Nov 2026): a bank file is loaded only if its account (MT940 `:25:`, camt.053 `<Acct><Id><IBAN>`, the CSV's IBAN) is one of the tenant's registered accounts (new table `tenant_bank_accounts`); otherwise it is refused (no lines, file to `rejected/`, audit) and a task `unknown_bank_account` goes to the tenant admin. Applies to SFTP polls and manual uploads | A file for an unregistered IBAN, dropped and uploaded: 0 lines loaded, 1 task, 1 audit row; a registered one still loads | Input validation, data integrity |
| 2.4d | **Payment kind + bank accounts admin** (the user, 22 Nov 2026): the quarantined extractor reports what kind of money a credit is (6 fixed words); non-customer credits never reach the matcher; measured with and without the extractor; the tenant admin's bank accounts API + screen | Eval: wrong answers 12 → 0 on 300 synthetic lines; the extractor's value measured | Error analysis → fix → re-measure |
| 2.5 | OpenTelemetry (GenAI semconv) + Langfuse traces for every LLM call | Trace screenshot: request → workflow → LLM | Tracing |
| 2.6 | **Eval harness + CI gate:** golden-set format, runner, report (quality, cost, latency); a PR that regresses fails | Failing PR screenshot | Eval design |
| 2.7 | OIDC SSO login (Entra ID, Google) | Login works with a test tenant | OIDC flows |
| 2.8 | **Demo 2:** ambiguous payment matched by AI, with explanation and confidence; the trace shows cost | Video | |

### M3 Disputes: safe email reading, retrieval, the agent (**interview-ready core**)
| # | Phase | Proof | Learn |
|---|---|---|---|
| 3.1 | Mailbox connector (Gmail API; M365 Graph designed) + email ingestion workflow | Corpus emails land in the DB | OAuth for mail APIs, webhooks |
| 3.2 | Email classifier (gateway `classify`) | Accuracy on the labelled corpus | Classification evals |
| 3.3 | **Quarantined extractor** (no tools, no tenant data) producing a Pydantic schema | Schema-validity rate; injection emails can't change the schema | Dual-LLM pattern |
| 3.4 | Embeddings (multilingual, CPU, cached) + pgvector + FTS hybrid search over past disputes and emails | Retrieval eval: recall@5, MRR, Arabic queries | Hybrid search, RRF |
| 3.5 | PageIndex trees for 10 MSAs + 3 policies, stored in Postgres | "TechMart damage window" returns §7.3 | Vectorless retrieval |
| 3.6 | Dispute agent (our own bounded tool loop inside a Temporal activity, ADR-026; not LangGraph): tools = invoice/e-invoice status, clause lookup, similar cases, parent exposure (recursive CTE); output = recommendation with citations | `evals/disputes` baseline | Agent design, tool schemas |
| 3.7 | Approval flow: analyst/controller limits; on approve, credit note + ERP write-back + reply draft | End-to-end test | Sagas, compensation |
| 3.7b | **Tenant settings tab** (tenant_admin): approval limits per role (the 1.4b API, now with a screen) and the optional **dual approval** rule: above an amount the tenant picks, two different people must approve, whatever the first one's limit (user, 20 Nov 2026) | A payment above the tenant's dual-approval amount stays `awaiting_controller` after a controller's first approval; a second person finishes it | Policy as configuration |
| 3.8 | **Red-team suite** (promptfoo): injection, exfiltration, fake-instruction emails in CI | 0 successful attacks | OWASP LLM / Agentic Top 10 |
| 3.9 | Dispute detail page: evidence, citations, approve/modify/reject | Video | |
| 3.10 | **Demo 3 + first write-up:** "Building a prompt-injection-resistant AR agent". First LinkedIn article. | Article draft in `docs/case-study/` | |

> **Checkpoint:** after M3 the project is already a strong AI-engineer and FDE story. Start applying (Track B) while M4+ continues.

### M4 Collections, e-invoicing, MCP (observability stack moved to 6.6b, ADR-032)
| # | Phase | Proof | Learn |
|---|---|---|---|
| 4.0 | **CRM connector (ADR-021):** Salesforce Developer Edition behind the same `Connector` interface as Odoo. Pull account owner, customer tier, contact roles and open opportunities (REST API, OAuth); store them as `customer_relationship`; a large open deal sets a **sales hold** that pauses dunning until the account owner approves | Sync test; a sales-hold case appears in the queue; the core still works with the CRM switched off | Salesforce REST/SOQL, OAuth, a second connector |
| 4.1 | `CollectionCase` workflow: aging bucket + relationship → tone; draft (English/Arabic); approval; send to an allowlisted recipient; wait; escalate; exit on payment or dispute signal | Workflow history screenshot | Long-running workflows |
| 4.2 | Dunning evals: rubric judge calibrated against my 50 hand labels (kappa ≥ 0.7). **Done 2 Dec 2026 against designed labels** (no hand labels yet): κ 0.60 / 0.64 → reminder v2 → 0.92 / 0.96; the human spot check (20 items) stays open (BUILD_LOG #055, #056) | Calibration report (`evals/reports/4.2_tone_judge.md`) | LLM-as-judge calibration |
| 4.3 | E-invoicing: PINT AE (UBL) parser; mock ASP service sending MLS accept/reject webhooks; rejection opens an AR task | Integration test | UBL, webhooks, HMAC |
| 4.4 | **MCP server:** read tools + approval-gated write tools; OAuth per current spec; per-tool scopes; audit | Claude Desktop/Code connects and queries aging | MCP spec, OAuth 2.1 |
| 4.5 | ~~`obs` profile: OTel Collector → Prometheus, Loki, Tempo, Grafana~~ **Moved to 6.6b (ADR-032, 2 Dec 2026):** the 8 GB laptop can't hold it next to `core`; it lands in the cloud cluster. M4 keeps Jaeger, Langfuse (global tier), `llm_usage` cost per tenant and the 4.6 dashboard | (see 6.6b) | |
| 4.6 | Dashboard page: DSO, aging, queue health, auto-apply rate | Video | |
| 4.7 | **Demo 4:** rejected e-invoice → collections case → bilingual draft → approve → sent; then ask Claude via MCP "what's overdue for TechMart?" | Video | |

### M5 Event backbone: outbox, Debezium, Kafka
| # | Phase | Proof | Learn |
|---|---|---|---|
| 5.1 | ADR-006 review; outbox table + writer in every domain transaction; `EVENTS_BACKEND=postgres` poller | Tests: event exactly once per change | Outbox pattern |
| 5.2 | `events` profile: Kafka (KRaft) + Kafka Connect + Debezium outbox router | Events visible on topics | Kafka basics, partitions, keys |
| 5.3 | Consumers: audit, ERP writer, notifications, with `inbox` idempotency, retries, DLQ | Duplicate-delivery test | Idempotency, DLQ |
| 5.4 | Schema versioning for event envelopes (compatibility tests) | Test fails on a breaking change | Schema evolution |
| 5.5 | **Chaos drill:** kill the broker, poison message, consumer crash; write an incident note | `docs/runbooks/incident-001.md` | Failure modes |

### M6 Platform and cloud: Helm, GitOps, supply chain, Terraform, DR
| # | Phase | Proof | Learn |
|---|---|---|---|
| 6.1 | Production Dockerfiles (multi-stage, non-root, small) | Image size and scan report | Container hardening |
| 6.2 | Helm umbrella chart (api, mcp, workers, consumers, web) + k3d cluster + Strimzi + Temporal chart | `helm install` on k3d works | Kubernetes objects, Helm |
| 6.3 | ArgoCD app-of-apps; deploy by Git commit | Change a value in Git → cluster updates | GitOps |
| 6.4 | CI supply chain: build, Trivy, SBOM, cosign sign; Kyverno admits only signed images | An unsigned image is rejected | Supply-chain security |
| 6.5 | Terraform AWS me-central-1: network, EKS + Karpenter, RDS, S3, KMS, Secrets Manager, ECR, GitHub OIDC role, budgets | `terraform plan` in a PR; apply + destroy log | IaC, state, IAM |
| 6.6 | Deploy to EKS via ArgoCD; External Secrets; TLS; DNS | Public demo URL during the session | Ingress, certificates |
| 6.6b | **Observability stack (moved from 4.5, ADR-032):** OTel Collector → Prometheus, Loki, Tempo, Grafana, installed by Helm/ArgoCD in the demo cluster; the OTLP endpoint switches from Jaeger to the Collector (no code change); dashboards for SLOs (API availability and p95, workflow and outbox lag), agents (calls, repairs, template fallbacks, refusals per prompt version) and cost per tenant; one alert | Dashboard screenshots during the session, then destroy | SLOs, error budgets, PromQL |
| 6.7 | Terraform Azure UAE North: VNet, AKS, Postgres Flexible, Blob, Key Vault; the same chart deployed | App running on AKS | Azure equivalents |
| 6.8 | **DR drill:** RDS PITR restore; hourly pg_dump CronJob → S3 → replicate to Blob → restore into Azure → measure RPO/RTO (stretch: logical replication over VPN) | `docs/runbooks/dr-drill.md` with numbers | Backup/restore, DR |
| 6.9 | Cost report: per profile, per environment, per tenant estimate | `docs/case-study/cost.md` | FinOps |

### M7 Data and scale
| # | Phase | Proof | Learn |
|---|---|---|---|
| 7.1 | Iceberg sink (Kafka → Iceberg on S3 / RustFS) | Tables queryable from DuckDB | Lakehouse formats |
| 7.2 | dbt-duckdb models: aging, DSO, cash-in forecast; tests + docs | `dbt build` green | dbt, data tests |
| 7.3 | Forecast shown in the app with a backtest of its accuracy | Error metric reported | Simple forecasting |
| 7.4 | Load test (k6/Locust): 500 users, realistic mix | Report with p50/p95 and bottlenecks | Load testing |
| 7.5 | **Kafka vs Postgres-poller crossover:** at what events/sec does the poller fall behind? | Chart in the ADR-006 note | Measuring, not guessing |
| 7.6 | Autoscaling: KEDA on Temporal queue depth and consumer lag | Scale-up observed under load | Event-driven autoscaling |

### M8 AI depth: residency tiers, self-hosting, fine-tune
| # | Phase | Proof | Learn |
|---|---|---|---|
| 8.1 | `uae_managed` tier: Azure OpenAI UAE North (Regional) and/or Core42 Compass provider; tenant tier routing; "never leaves tier" test | Routing tests | Data residency |
| 8.2a | **On-prem endpoint (extra, client-only):** an `onprem_vllm` gateway provider calling the employer's existing vLLM (Qwen) over a private tunnel. Nothing is installed or left on the server; synthetic data only (ADR-014 amendment) | Same eval suite run against API vs on-prem Qwen: quality, p50/p95 latency, tokens/sec | OpenAI-compatible serving APIs, benchmarking |
| 8.2b | **Cloud tier:** vLLM production-stack on a GPU node pool (Karpenter / AKS GPU pool), scale-to-zero with KEDA, one short session | Cold start measured, then destroyed | Cloud GPU autoscaling |
| 8.3 | Benchmark: self-hosted vs API on the same evals (quality, latency, cost/1K tasks, break-even volume) | `docs/case-study/self-hosting-benchmark.md` | Inference economics |
| 8.4 | Bilingual dunning dataset: rebuild from the rubric with real diversity + my labels | Dataset card | Data for fine-tuning |
| 8.5 | LoRA fine-tune (Colab or cloud GPU; never on the employer server), evaluated against the pre-registered bar (ADR-019) | Result published either way | PEFT, evaluation honesty |

### M9 Ship it
| # | Phase | Proof | Learn |
|---|---|---|---|
| 9.1 | README: problem, 3-minute video, architecture diagram, results table (eval scores, costs, SLOs), quickstart | README | Writing for skimmers |
| 9.2 | **FDE case study:** discovery → scoping → integration → rollout → results → "what we told the CFO" | `docs/case-study/` | Customer narrative |
| 9.3 | `docs/INTERVIEW_PREP.md` complete: answers to the 10 hard questions + per-ADR "why" | Mock interview | |
| 9.4 | Public status page / live demo schedule | URL | |
| 9.5 | Pitch deck + one-pager for ASPs and design partners (markdown source) | `docs/pitch/` | Selling |

---

## Track B: customers and career, in parallel from M0

These run alongside the build. Research H: Gulf hiring runs on networks, and external validation turns a project into a product.

| # | Activity | When | Output |
|---|---|---|---|
| B1 | Write a 1-page problem brief + interview script for finance controllers | M0 | `docs/discovery/interview-script.md` |
| B2 | **10 conversations** with AR/finance people in UAE mid-market companies (LinkedIn, alumni, meetups) | M0–M3 | Notes in `docs/discovery/`, pain ranking |
| B3 | **2 ASP / ERP-partner conversations** about bundling an AR layer | M2–M4 | Channel hypothesis confirmed or killed |
| B4 | Find **one design partner** to review the product or try it on anonymised data | M3–M5 | Quote or feedback for the case study |
| B5 | Attend AI Tinkerers Dubai / AI Salon (DIFC) / 24six9. Demo once M3 is done | Ongoing | Network, referrals |
| B6 | One article per milestone (M1, M3, M4, M5, M6, M8) on LinkedIn and a blog | Ongoing | Visibility |
| B7 | Optional certification: Azure AI-102/AI-103 (the most-named certs in UAE AI posts) | After M4 | Certificate |
| B9 | **Create AI Agents Championship (Dubai)**: Best Business AI Agent category. Prototype (M2+M3), pitch deck, demo video. Check IP terms + employment contract first | Register by ~Dec 2026; final May 2027 | docs/competition/ |
| B8 | Applications: CV top line "Dubai-based, available immediately"; target free-zone firms, AI startups, consultancy FDE units, G42 ecosystem; check non-tech companies' careers pages | From M3 | Interviews |

**Never present this project as employment.** Present it as an independent product build with design-partner validation.
