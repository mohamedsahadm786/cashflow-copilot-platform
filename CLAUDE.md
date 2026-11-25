# CLAUDE.md — Cashflow Copilot

## What this project is
E-invoicing-native receivables and cash application for UAE mid-market companies. It can be deployed into the customer's own AWS or Azure UAE cloud. AI agents do the first pass; humans approve every action.

The project has three goals:
1. Learn senior production engineering hands-on.
2. Build the flagship portfolio piece for 2027 UAE roles (FDE, AI, cloud, data, backend).
3. A product that can be pitched and sold through ASPs and ERP partners.

## Start every session here
1. **`START_HERE.md`**: the read order for a new session, and the end-of-session checklist.
2. **`CHECKPOINT.md`**: the bookmark (current phase and step, next step, what's waiting on the user). **Continue from it; never redo finished steps.** Before acting, check it against the repo (`git log`, `git status`, the folders); if they disagree, the repo wins.
3. The last entries of `docs/BUILD_LOG.md`: how the latest steps went.

## Main reference docs
- `docs/BLUEPRINT.md`: the **detailed spec** (tables, statuses, rules, workflows, events, endpoints, keys, settings). Code must match it; if one changes, update the other in the same PR.
- `docs/BUILD_GUIDE.md`: the per-phase loop, definition of done, testing strategy, and the step-by-step phases.
- `docs/BUILD_PLAN.md`: milestones M0–M9, phases and proofs, plus Track B (customers and career).
- `docs/DECISIONS.md`: ADRs. Never add or swap a major component without an ADR.
- `systemdesign.md` (the map), `STRUCTURE.md`, `TOOLS.md`: architecture, layout, stack.
- `docs/CONCEPT.md`: what we build and why.
- `progress.md`: session-by-session history.
- `docs/LEARN_FROM_ZERO.md` and `docs/learn/`: plain-language guide, glossary and the course (`05c` = the full one-day trace; `DOUBTS.md` = every question asked, with answers).
- `docs/RESEARCH_2026-11.md`: the market and hiring evidence behind every decision.

The old April 2026 plan is in `docs/archive/2026-04/`. It is reference only and superseded.

## Who the user is and how to help
- Sahad: early-career AI engineer in the UAE (Master's in Statistics). Has used most of these tools at toy scale; wants senior production depth.
- **Exam mode (the user's choice, 12 Nov 2026):** Claude builds every piece, core logic included, so building never waits on the user. Each ✍️ piece also gets a closed-book exam in `docs/learn/exams/` (the task, no answer). The user solves it later without opening the real file, and Claude grades it against the real code. Exam status: `docs/learn/exams/README.md`.
- **How to explain any topic: follow `docs/learn/HOW_TO_TEACH_ME.md`** (one concrete example with fake values traced end to end, "the cast" table first, numbered steps `INPUT → OPERATION → OUTPUT`, the stored row, a "what if" table, a one-line mind map). The user builds mind maps; definitions alone don't stick. Model answer: Doubt 40.
- **Teach while building.** For each phase:
  - explain the concept briefly
  - build it
  - make sure the user can explain it in an interview
  - add the answer to `docs/INTERVIEW_PREP.md`
- **Push back** when something is wrong or is resume padding. Give reasons. No sycophancy.
- **Never settle for a toy:** every phase ends with its proof (test, metric, screenshot, note).
- **Search the web** for current versions and APIs instead of guessing. Pin exact versions when a tool is introduced.
- **Write code that runs.** No placeholders or TODO stubs.
- **Everything stays local in this repo as `.md`.** Never publish claude.ai artifacts or cloud docs for this project.
- **Keep the lessons true.** When building or research shows something new, or shows that something in `docs/learn/*.md`, `docs/CONCEPT.md` or `docs/LEARN_FROM_ZERO.md` is wrong, fix those docs in the same PR. The user reuses them for interview prep and the pitch deck, so they must match reality.
- **Competition prep (Create AI Agents Championship, Dubai):** after every phase, update `docs/competition/` (proof tracker, demo script, judge Q&A, timeline). Never put a claim in the deck or video that `06_PROOF_TRACKER.md` doesn't mark ✅.
- **Keep the recovery files current** (the user switches chats when the context fills):
  - after every step: update `CHECKPOINT.md`;
  - after every phase or solved problem: add a `docs/BUILD_LOG.md` entry (problem → cause → fix → lesson);
  - at the end of each session: add a few lines to `progress.md` and follow the checklist in `START_HERE.md` §4.

## Hard constraints
- **OS:** Windows 11, PowerShell. Use Windows paths when talking to the user.
- **RAM: 8 GB.** One Compose profile at a time (see `systemdesign.md` §13). Say what to stop before starting more.
- **Postgres in Docker uses host port 5433.** Native Postgres already uses 5432.
- **No GPU locally.** Never install CUDA torch, vllm, flash-attn or bitsandbytes on the laptop. Torch comes from the CPU index only (`https://download.pytorch.org/whl/cpu`). GPU dependencies live in a separate uv dependency group, installed only on GPU machines (Colab or cloud GPU nodes).
- **Cloud cost:** cloud environments exist only for demo sessions. Always `terraform destroy` afterwards. Never leave GPU nodes running.
- **Employer GPU server (2× RTX PRO 6000 Blackwell, 96 GB each, already running vLLM + Qwen):** an optional extra; the APIs and the cloud stay primary.
  - We only **call** its endpoint through the gateway (ADR-014 amendment).
  - **Never** copy, install or leave anything on it: no code, files, containers, models or adapters. The server stays clean.
  - Synthetic data only, private tunnel only.
  - Never describe this project as built *for* the employer: it is a personal project.

## Architecture rules
- **All LLM calls go through `backend/src/cashflow/llm/gateway.py`.** Never call a provider SDK anywhere else.
- **Residency tiers (`global`, `uae_managed`, `uae_selfhosted`):** a tenant's data never falls back outside its tier.
- **Tenant context everywhere:**
  - Postgres RLS via `app.tenant_id`
  - Redis keys `t:{tenant}:`
  - storage prefixes `tenants/{tenant}/`
  - `tenant_id` in every event envelope
  - Temporal workflow IDs prefixed with the tenant
- **Untrusted text (emails, PDFs, bank references):**
  - It only ever reaches the quarantined extractor (no tools).
  - Privileged agents see validated fields only (ADR-008).
- **No automatic outbound action:**
  - Sends and payment applications below the threshold require an approval with the right role and amount limit.
  - Outbound email only goes to allowlisted contacts.
- **Domain changes write to the `outbox` in the same transaction** (ADR-006). Consumers must be idempotent through the `inbox` table.
- **Every LLM feature has an eval suite in `evals/` before it is called done.** CI fails on regression.
- **Every heavy component has an ADR with a removal trigger.** The Compose `core` profile must keep working without Kafka, Kubernetes or vLLM.

## Demo data (`corpus/`)
- Demo data: 10 MSAs, 3 policies, 100 invoices, 110 emails (35 Arabic/bilingual, 7 prompt-injection, 5 phishing; 40 added in 3.2 by `generate_emails_extra.py`), 25 past disputes, 13 bank files (7 MT940, 3 camt.053, 3 CSV), 10 PINT AE e-invoices + MLS, eval sets, DPO pairs.
- **`make check` runs `corpus/tools/validate.py` (2,900 cross-file checks).** Any change to `corpus/` must keep it at 0 errors.
- Repaired and extended in phases 0.4–0.5 with the tools in `corpus/tools/`. Don't regenerate it wholesale; extend it with generators that derive from `master_data.json` (like `generate_extras.py`).
- The demo seller is **Rimalcrest Distribution LLC** (renamed from a real group in phase 0.4; `corpus/tools/rename_tenant.py` checks every PDF object). "Today" in the data is `corpus/CORPUS.json` → `as_of_date`; change it only with `make corpus-repair AS_OF=YYYY-MM-DD` (whole weeks).
- `corpus/master_data.json` is the single source of truth for customers and contacts (the contacts list is the e-mail allowlist).

## Roles
`platform_admin`, `platform_support`, `tenant_admin`, `controller`, `analyst`, `viewer`. There are amount-based approval limits per role, configured per tenant.
