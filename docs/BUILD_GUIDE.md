# BUILD_GUIDE.md — How we build, test and record every step

> **What this file is:** the step-by-step "how". `docs/BUILD_PLAN.md` lists the phases and their proofs (the **what**). `docs/BLUEPRINT.md` holds the exact spec. This file says, for every phase: what must be ready first, the steps in order, the tests, what counts as "done", and what to write down afterwards.
>
> **Detail level:**
> - **M0 and M1:** every step is written out.
> - **M2 and M3:** the main steps.
> - **M4–M9:** an outline. Before a milestone starts, we **expand its section here first**, using what we learned in the earlier milestones. Writing exact steps for M8 today would only produce stale text.

---

## Part A: The loop every phase follows

```
 ┌─ 0. Read CHECKPOINT.md → which phase, which step
 │  1. Branch:   git switch -c phase/<n>-<name>
 │  2. Learn:    Claude explains the concept briefly (5–10 min of reading)
 │  3. Draft:    YOU write the first draft of the core piece (marked ✍️ below)
 │  4. Review:   Claude reviews it; you fix it; Claude writes the boring parts
 │  5. Test:     write the tests → run `make check` → all green
 │  6. Prove:    produce the phase's proof (test output, metric, screenshot, note)
 │  7. Record:   BUILD_LOG.md entry · CHECKPOINT.md update · INTERVIEW_PREP.md answers
 │  8. Merge:    commit → push → PR → CI green → merge to main
 └─ 9. Next phase
```

### Definition of done (a phase is done only when **all** of these are true)
1. The phase's proof from `BUILD_PLAN.md` exists, and the log entry links to it.
2. `make check` passes: lint, format, types, tests.
3. CI is green on the PR (from phase 0.2 on).
4. No TODOs, placeholders or commented-out code were added.
5. `BLUEPRINT.md` still matches the code. If something changed, it was updated in the same PR.
6. A `BUILD_LOG.md` entry was written, including problems and how they were fixed.
7. `CHECKPOINT.md` points to the next step.
8. You can explain the phase out loud in 2 minutes, and the answer is in `docs/INTERVIEW_PREP.md`.

### Who does what
| Step | You | Claude |
|---|---|---|
| Core logic (✍️ marked) | **Exam mode (since 12 Nov 2026):** later, solve the closed-book exam in `docs/learn/exams/` without opening the real file | Build it in the phase, write the exam, grade the user's answer against the real code |
| Boilerplate (config, wiring, Dockerfiles) | Read and understand it | Write it |
| Tests | Write at least one test per phase yourself | Write the rest; explain what each one proves |
| Docs and log | Approve | Write a draft from what happened |

### When a step goes wrong
1. Read the error message out loud. Most errors say exactly what's wrong.
2. Make it **reproducible**: one command that shows the failure.
3. Fix it, then add a test that would have caught it.
4. Write it into `BUILD_LOG.md` under **Problems**: symptom → cause → fix → lesson. Interviewers love these stories ("tell me about a bug you fixed").

---

## Part B: Testing strategy

### B.1 The test layers
| Layer | What it checks | Tools | Speed | Example |
|---|---|---|---|---|
| **Unit** | One function, no I/O | pytest, Hypothesis (property tests) | ms | Rule R1 scores 0.99; the MT940 parser on a sample |
| **Integration** | Our code + a real Postgres/Redis | pytest + testcontainers (or the Compose Postgres on 5433) | seconds | RLS isolation; upsert idempotency; outbox in the same transaction |
| **Workflow** | Temporal workflows with fake activities | Temporal's Python test environment (time-skipping) | seconds | `CashApplication` waits for approval; replay of saved histories |
| **Contract** | Every connector behaves the same | One shared test suite run against the fake and the real connector | seconds–minutes | `register_payment` twice with the same ref → one payment |
| **API** | Endpoints, roles, errors | FastAPI test client (httpx) | ms–seconds | An analyst approving 78,500 → `awaiting_controller` |
| **End-to-end** | The whole demo path | Compose stack + script (later Playwright for the UI) | minutes | Upload a bank file → see the queue → approve → Odoo updated |
| **Evals** | AI quality, cost, latency | Our pytest-based harness, promptfoo, Ragas | minutes | Cash precision ≥ 0.99 at the threshold |
| **Load** | Speed under many users | k6 or Locust | minutes | 500 users, p95 < 300 ms |

### B.2 Rules
- **Tests never call a real LLM.** `LLM_MODE=replay` in tests. Recording new fixtures (`LLM_MODE=record`) is a deliberate step, run by hand.
- **Tests never depend on today's date.** Use `AS_OF_DATE` or a frozen clock.
- **Every bug gets a test** before (or together with) its fix.
- **Money tests use `Decimal`** and check exact values.
- **Every new table gets an RLS test** (a generic test loops over all tables with `tenant_id`).
- **Every status machine** gets a test for each allowed move and at least one forbidden move.
- **Coverage is not a goal** (no 100% chasing), but `cash/`, `auth/` and `events/` should be well above 85%.

### B.3 Where tests live
```
backend/tests/
  unit/            mirrors src/cashflow/ (unit/cash/test_rules.py …)
  integration/     needs Postgres/Redis (marked @pytest.mark.integration)
  workflows/       Temporal tests + histories/ for replay tests
  contract/        connector contract suites
  api/             endpoint tests
  fixtures/llm/    record/replay files
evals/             cash/, disputes/, dunning/, retrieval/, redteam/
```

### B.4 Make targets (created in phase 0.1)
| Command | Runs |
|---|---|
| `make check` | `lint` + `typecheck` + `test` (fast; what CI runs on every PR) |
| `make lint` | `ruff check` + `ruff format --check` |
| `make typecheck` | `mypy` (strict on `src/`) |
| `make test` | unit + API tests |
| `make test-int` | integration + workflow tests (needs `core` up) |
| `make evals` | eval suites (replay mode by default) |
| `make up` / `make down` | `docker compose --profile core up -d` / `down` |
| `make migrate` | `alembic upgrade head` |

**Windows note (decided 10 Nov 2026): use a `Makefile`.**
- **Why:** it is the standard, it runs unchanged in Linux CI and inside containers, and reviewers expect it.
- **Rejected:** a `tasks.ps1` would work only on Windows and would have to be duplicated for CI.
- **Install:** `make` is installed in phase 0.1 step 1 (e.g. `winget install ezwinports.make`; check the package name that day), with the user's OK. Run it from PowerShell or Git Bash.

### B.5 CI (GitHub Actions)
| Workflow | When | Steps |
|---|---|---|
| `ci.yml` | every PR + main | install (uv, cached) → lint → typecheck → unit/API tests → integration tests (Postgres service container) → migration up/down/up |
| `evals.yml` | PRs touching `llm/`, `cash/`, `disputes/`, `collections/`, `retrieval/`, prompts, evals | eval suites in replay mode; fail on regression vs `evals/baselines/*.json` |
| `images.yml` | main (from M6) | build → Trivy → SBOM → cosign → push ECR |
| `terraform.yml` | PRs touching `infra/` (from M6) | fmt, validate, plan → comment on the PR |

---

## Part C: Git workflow

- `main` is always green. All work happens on `phase/<n>-<name>` branches.
- Small commits with Conventional Commit messages (`feat(cash): …`, `test(rls): …`, `docs: …`).
- One PR per phase. Large phases may have several PRs (`phase/1.2a`, `phase/1.2b`).
- After each milestone: a git tag `m1-done`, `m2-done`, … with the demo link in the tag message.
- **Never commit:** `.env`, `var/`, keys, real customer data, `*.pem`, Terraform state.

---

## Part D: Phase-by-phase steps

Legend: ✍️ = you write the first draft · 🧪 = test(s) · 📌 = proof · 🧠 = interview question to answer in `INTERVIEW_PREP.md`

### M0: Foundation and data repair

**Before M0 starts, these must be decided:**
- [x] Repositories: public showcase `cashflow-copilot` (README only) + private build `cashflow-copilot-platform`.
- [x] Fictional tenant: **Rimalcrest Distribution LLC** (`rimalcrest`).
- [x] Task runner: `Makefile` (install `make` in 0.1).
- [ ] The GitHub username / repository links from the user.

#### 0.1 Repo init
1. Check the tools exist and write down their versions: `git`, `uv`, `python`, `docker`, `node` (for later). Install the missing ones only with your OK.
2. `git init`, plus a `.gitignore` (Python, Node, `.env`, `var/`, `*.pem`, `.venv/`, Terraform state, `.DS_Store`).
3. `uv init --package backend` → the `backend/src/cashflow/` layout. Set Python 3.12+ in `pyproject.toml`. uv creates `.venv` itself.
4. Add the dev group: ruff, mypy, pytest, pytest-asyncio, hypothesis. Pin the exact versions in `TOOLS.md`.
5. Configure ruff (lint + format) and mypy (strict for `src/`) in `pyproject.toml`.
6. ✍️ Write `cashflow/__init__.py` with `__version__`, and one real test (`tests/unit/test_version.py`).
7. pre-commit: ruff, end-of-file fixer, trailing whitespace, a secret scanner (e.g. gitleaks), a check that blocks large files.
8. `Makefile` (or `tasks.ps1`) with the targets from B.4.
9. `.env.example` with every setting from BLUEPRINT §3, no secrets.
10. 📌 `make check` passes. Paste the output into the log.
11. 🧠 "Why uv? What is a lockfile for? What does pre-commit stop?"

#### 0.2 GitHub + CI v1
1. Create the repository; push `main`.
2. `.github/workflows/ci.yml`: checkout → set up uv (with cache) → `uv sync --frozen` → lint → typecheck → test.
3. ~~Protect `main`~~: not possible on a free **private** repo (GitHub 403). House rule: code goes through a PR and is merged only on green CI (BUILD_LOG #002).
4. Add the CI badge to a minimal `README.md`.
5. 📌 A green badge + a PR that went red on purpose (a lint error), then green.
6. 🧠 "What does your CI check, and why does it run on PRs?"

#### 0.3 Verify the PINT AE spec
1. Read the official UAE PINT AE specification and the MoF/FTA e-invoicing pages (current versions; search the web, no guessing).
2. Write `docs/discovery/pint-ae-notes.md`: the document types, the fields we use (invoice ID, buyer TRN, totals, dates), MLS statuses and reason codes, and **whether any payment status exists**.
3. Update BLUEPRINT §5.3 (`e_invoice_status`) and §22 question 2.
4. 📌 The notes file with links to the sources.
5. 🧠 "Explain the 5-corner model. What do we receive from the ASP, and what don't we?"

#### 0.4 Data repair, part 1
1. Recheck that "Rimalcrest Distribution LLC" is still not a real company (UAE registers + the web).
2. ✍️ Write `corpus/tools/rename_tenant.py`: replace the seller name everywhere (CSV, JSON, SQL, Python seed scripts; the PDFs need regenerating or a note).
3. Re-date everything relative to `AS_OF_DATE` (keep the gaps between dates; shift the dates by **whole weeks** so weekdays stay true). *Done in 0.4 by `corpus/tools/redate.py`; written by Claude as tooling, explained to the user.*
4. Create `corpus/master_data.json`: tenant, customers (with aliases, TRNs, parents), contacts, payment terms. **The single source** the other corpus files must agree with.
5. Write a diff report (what changed, counts).
6. 📌 The script + the report in `docs/BUILD_LOG.md`.

#### 0.5 Data repair, part 2
1. ✍️ Write `corpus/tools/validate.py`: every invoice in the bank files and emails exists; amounts agree; the "60+" label is fixed; every customer is in `master_data.json`.
2. Add: 20 Arabic or bilingual emails, 3 camt.053 files, 3 CSV bank exports, 10 PINT AE XMLs with MLS accept and reject samples (synthetic, clearly fake TRNs).
3. Check the eval sets against `invoices.csv`.
4. 📌 `validate.py` passes; its output is in the log.
5. 🧠 "How did you make your synthetic data trustworthy?"

#### 0.6 Compose `core` profile
1. `deploy/compose/docker-compose.yml` with the `core` profile: Postgres (pgvector image, host port **5433**), Redis, Temporal dev server, RustFS (S3; ADR-022). Every service has a healthcheck.
2. An init SQL script creates the roles from BLUEPRINT §4.1 and the database.
3. `make up`, then `docker compose ps` → all healthy. Note the RAM use (`docker stats`).
4. 📌 A screenshot or paste of the healthy services + RAM numbers.
5. 🧠 "What is a healthcheck for? Why profiles?"

---

### M1: Core slice

#### 1.1 FastAPI skeleton
1. `config.py` (pydantic-settings, BLUEPRINT §3; fail fast on a missing secret).
2. `main.py` app factory; JSON logging with `trace_id`; a request-ID middleware; a problem+json error handler (§18.1).
3. `/healthz` and `/readyz` (checks Postgres and Redis).
4. 🧪 API tests for both; a test that a missing setting fails at start.
5. 📌 Tests green; `curl localhost:8000/readyz` output.

#### 1.2 Schema v1 (Alembic)
1. Set up Alembic with `DATABASE_MIGRATOR_URL`.
2. ✍️ Write the SQLAlchemy models for: `tenants`, `users`, `approval_limits`, `refresh_tokens`, `customers`, `contacts`, `invoices`, `invoice_lines`, `bank_statements`, `bank_lines`, `payment_allocations`, `approvals`, `audit_log`, `outbox`, `inbox`, `idempotency_keys`, `ar_tasks` (BLUEPRINT §5; `NUMERIC` money, constraints, indexes).
3. The first migration + a working `downgrade()`.
4. 🧪 Migration up → down → up; a constraint test (`open_amount` can't go negative).
5. 📌 The migration test output.
6. 🧠 "Why NUMERIC and not float? Why composite foreign keys?"

#### 1.3 RLS tenancy ⭐ (an interview favourite)
1. ✍️ Write the migration that enables + forces RLS and creates the `tenant_isolation` policy on every tenant table (BLUEPRINT §4.2).
2. `tenancy/context.py`: a session helper that starts a transaction and runs `SET LOCAL app.tenant_id`.
3. The `SECURITY DEFINER` lookup functions you need now (`platform_list_active_tenants`).
4. 🧪 As the **app role**: (a) no tenant set → 0 rows; (b) tenant A → only A's rows; (c) inserting a row for B while set to A → error; (d) a generic test that every table with `tenant_id` has RLS forced.
5. 📌 **The isolation test output.** This proof goes in the README later.
6. 🧠 "How do you guarantee tenant isolation even if a developer forgets a WHERE clause?"

#### 1.4 Auth + RBAC + approval limits
Split into two PRs (decided 14 Nov 2026) so each one is small enough to study.

**1.4a Login, tokens, roles** (built 14 Nov 2026, BUILD_LOG #011)
1. ES256 keys for local dev (`var/keys/`); JWT issue/verify (§12.1).
2. Local login (Argon2id) + refresh rotation + reuse detection + logout (lookups `auth_find_local_user` / `auth_find_refresh_token`, owned by `cashflow_lookup`).
3. Permission dependency for FastAPI routes (§12.4 matrix).
4. Login rate limits L1–L3 (§12.3): per (IP, email) lock, per IP, per account. (L4, refresh per user, comes with the token bucket in 1.4b.)
5. 🧪 Every role × action from the matrix; refresh-token reuse → family revoked; a user of tenant A can't use a token on tenant B's data; login lock and per-IP limit.
6. 📌 The role-boundary test output.
7. 🧠 "Why short access tokens + refresh tokens? What happens if a refresh token is stolen?"

**1.4b Approvals + API rate limits** (built 14 Nov 2026, BUILD_LOG #012)
1. ✍️ Write the approval algorithm from BLUEPRINT §7 (`auth/approvals.py`).
2. API rate limits (§17) as a token bucket in Lua: A1–A5 + L4, `429` + `Retry-After` + `RateLimit-*` headers, fail open if Redis is down.
3. 🧪 Limit boundaries (25,000.00 passes, 25,000.01 escalates); maker–checker; the 78,500 two-step flow; above every limit → manual task; the 301st request → `429`.
4. 📌 The approval test output.
5. 🧠 "How do you stop one tenant's integration from slowing every other tenant?"

#### 1.5 Hash-chained audit log (built 15 Nov 2026, BUILD_LOG #013)
1. ✍️ Write `audit/log.py`: canonical JSON, `prev_hash`, advisory lock per tenant, insert.
2. A trigger blocking UPDATE/DELETE; grants INSERT + SELECT only.
3. `verify_chain(tenant)`.
4. 🧪 Edit a row as the migrator → `verify_chain` reports the exact broken row.
5. 📌 The tamper test output.

#### 1.6 Odoo + the connector
Split into two PRs (decided 15 Nov 2026), like 1.4.

**1.6a Odoo + the connector** (built 15 Nov 2026, BUILD_LOG #014)
1. The `erp` Compose profile (Odoo + its DB). Decide the Odoo version and its API (BLUEPRINT §22 question 3); log it. → Odoo 19, JSON-2 (ADR-023).
2. Seed Odoo from the repaired corpus (`corpus/odoo_seeds/seed_odoo.py`, updated; since 6.6 `cashflow.connectors.odoo.demo_seed`).
3. `connectors/base.py` (the Protocols in §15) + `connectors/odoo/` + the contract tests (fake + real).

**1.6b The sync** (built 15 Nov 2026, BUILD_LOG #015)
1. The `connections` table (envelope-encrypted secrets with `LocalKms`, the sync cursor) + `bank_statements.connection_id`.
2. ✍️ Write the upsert logic (`ON CONFLICT (tenant_id, erp_id) DO UPDATE … WHERE something changed`) + the outbox row in the same transaction.
3. A plain function `run_erp_sync(tenant)` for now (fetch → upsert customers, contacts, invoices, lines → save the cursor). It becomes the `ErpSync` workflow in 2.3.
4. 🧪 A sync of 100 invoices from the fake (CI) and from Odoo; a second sync → 0 changes, 0 new outbox rows; a crash halfway → the next run finishes the job.
5. 📌 The counts in the log.
6. 🧠 "How is your sync idempotent? What happens if it crashes halfway?"

#### 1.7 Bank file parsers
1. ✍️ Write the MT940 parser (fields :20:, :25:, :28C:, :60F:, :61:, :86:, :62F:) → `BankLineDTO`.
2. camt.053 (XML) and CSV parsers → the same DTO.
3. Store the file (S3 via RustFS + SHA-256 + `bank_statements`), then the lines, plus outbox rows.
4. 🧪 Every corpus file parses; the opening balance + lines = the closing balance; a Hypothesis test (random valid statements always balance); the same file twice → one statement.
5. 📌 Test output + the number of lines parsed.

#### 1.8 Cash matching v1 (rules only) ⭐
1. ✍️ Write the reference and name cleaning (§8.1).
2. ✍️ Write the rules R1–R6 (§8.2) as pure functions returning `(confidence, method, allocations)`.
3. ✍️ Write the bounded subset-sum.
4. `apply_proposal()` with the money invariants (§5.4) and locking.
5. `evals/cash/`: a golden set (bank line → correct invoices) built from the corpus + a runner reporting precision/recall at thresholds.
6. 🧪 A unit test per rule; the invariants; applying twice does nothing.
7. 📌 `evals/cash` baseline numbers in the log and `evals/baselines/cash.json`.
8. 🧠 "Why rules before AI? How did you choose the threshold?"

#### 1.9 Frontend scaffold
1. `frontend/`: Vite + React 19 + TypeScript + TanStack Router/Query + Tailwind.
2. Generate the API client from OpenAPI.
3. Screens: login, invoice list, **cash review queue** (approve / reject / reassign), and the tenant switcher for platform admins only.
4. 🧪 A few component tests; one end-to-end click path later.
5. 📌 A screen recording.

#### 1.10 Demo 1
0. Queue polish from the user's walkthrough (16 Nov 2026, Doubt 44): a **"Waiting for my approval"** tab first for controllers (awaiting_controller ∩ within my limit ∩ not made by me), **number badges** on every tab, a **From/To value-date filter**; plus the **upload** button (`POST /bank-statements`) and an **audit screen** (controller, tenant_admin).
1. A script: reset the DB → seed → upload a bank file → open the queue → approve one → show the audit entry (`make demo`).
2. Record 2 minutes; write the README section.
3. Tag `m1-done`.
4. 📌 The video link + README.

---

### M2: AI foundations (main steps)
- **2.1 Gateway:** the interface from BLUEPRINT §13.1; providers behind a small adapter interface; versioned prompts; record/replay. ✍️ Write the tier → provider resolution. 🧪 Replay tests without network; "a `uae_managed` tenant never resolves to `global`".
- **2.2 Breakers + caps:** 🧪 a simulated outage → fallback inside the tier → all down → `ProviderUnavailable` (never another tier).
- **2.3 Temporal:** worker processes; turn `run_erp_sync` and the bank flow into workflows; `CashApplication` with the approval signal; the signaller consumer in Postgres mode. 📌 Kill the worker mid-run; the workflow resumes (record it). Split (19 Nov 2026): **2.3a** ✅ worker, `BankStatementIngest` + `CashApplication`, option A, the kill-the-worker proof; **2.3b** ✅ the outbox → signal relay (poller, consumer runner, signaller); **2.3c** ✅ `ErpSync` workflow, `BankStatementPoll` + schedules; **2.3d** ✅ `erp-writer` (payments into the ERP).
- **2.4 Matching v2:** the AI step (§8.3) + its validation; calibration on the eval set. 📌 Recall up, precision ≥ 0.99 at auto-apply.
- **2.4c Statement account check** ✅ (added 21 Nov 2026, built 22 Nov, PR #35): migration for `tenant_bank_accounts` (`tenant_id`, `iban`, `format`, RLS; seeded from `master_data.json` → `tenant.bank_accounts` by `make demo`); `ingest_bank_file()` refuses a statement whose IBAN isn't registered for the tenant (file to `rejected/`, audit `bank_file.rejected_unknown_account`, task `unknown_bank_account`). Why: a misrouted bank file or a wrong manual upload would otherwise load another company's money as the tenant's (wrong cash numbers, wasted tasks, a wrongly approved match, a privacy leak). Odoo makes the same check when a statement is imported. 📌 An unregistered file → 0 lines + 1 task, via the folder poll and via the upload.
- **2.4d Payment kind + bank accounts admin** ✅ (the user, 22 Nov 2026, "do all the pending items before 2.5"): `bank_reference` v2 `payment_kind`, non-customer credits stop before the matcher, `match_ambiguous` v2; the eval's run without the extractor; `/bank-accounts` API + screen. Re-recorded ($1.75). 📌 Wrong answers on the 300 synthetic lines 12 → 0.
- **2.5 Tracing:** OTel + Langfuse. 📌 A trace screenshot from the request to the LLM call.
- **2.6 Eval CI gate** ✅ (PR #38, 23 Nov 2026): baselines + `evals.yml` (BLUEPRINT §18.5). 📌 PR #39, a deliberate regression, failed the gate and was closed unmerged.
- **2.7 SSO** ✅ code (PRs #41 + 2.7b, 23 Nov 2026): Entra ID + Google with PKCE (§12.2 as built). 📌 Proven with a fake provider in tests; **⏳ the live login with a test directory waits for the next Azure account** (a personal Microsoft account has no Entra directory).
- **2.8 Demo 2** ✅ (24 Nov 2026): `docs/demo/DEMO_M2.md`, rehearsed live (no video: D5). 📌 `docs/proofs/2.8/`.

### M3: Disputes (main steps)
- **3.1** Mailbox: `FakeMailbox` first, then Gmail; webhook + `webhook_receipts` + `EmailIngest`.
- **3.2** Classifier + its eval (accuracy on labelled emails).
- **3.3** ✍️ The quarantined extractor + `EmailFacts`. 🧪 Injection emails can't change the schema or add tools.
- **3.4** Embeddings (CPU torch from the CPU index **only**) + pgvector + FTS + RRF; retrieval eval with Arabic queries. Decide the embedding model (§22 question 4).
- **3.5** PageIndex trees for the 10 MSAs + 3 policies. 📌 "TechMart damage window" → §7.3.
- **3.6** The dispute agent (our own bounded tool loop in an activity, ADR-026; read-only tools, the limits from §14). `evals/disputes` baseline.
- **3.7** Approvals for credit notes + `CreditNoteSaga`. 🧪 End to end, including a failed step and compensation.
- **3.8** promptfoo red-team suite in CI. 📌 0 successful attacks.
- **3.9** The dispute detail page. **3.10** Demo 3 + the first article. Tag `m3-done`.

### M4–M9: outline only (expand here before each milestone starts)
| Milestone | Expand with | Watch out for |
|---|---|---|
| M4 Collections, e-invoicing, MCP | CRM connector steps, `CollectionCase` stages, mock ASP + HMAC, MCP OAuth (check the **current** MCP spec). The `obs` stack (4.5) moved to **6.6b** (ADR-032) | 8 GB RAM: one heavy profile at a time |
| M5 Event backbone | Kafka + Debezium setup, consumer groups, DLQ, schema tests, chaos drill | The replication slot filling the disk |
| M6 Platform and cloud | Dockerfiles, Helm, k3d, ArgoCD, supply chain, Terraform AWS + Azure, the observability stack in the cluster (6.6b, from 4.5: ADR-032), DR drill | **Budgets before any resource. `terraform destroy` after every session** |
| M7 Data and scale | Iceberg sink, dbt, forecast, load test, crossover test, KEDA | Laptop limits for load tests |
| M8 AI depth | Residency tier providers, `onprem_vllm` (client only, synthetic data, written employer OK first), cloud GPU session, benchmark, fine-tune | **No CUDA on the laptop. Nothing left on the employer server** |
| M9 Ship it | README, case study, interview prep, pitch | Rename check: no real company names anywhere |
