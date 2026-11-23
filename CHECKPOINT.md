# CHECKPOINT.md — Where we are right now (the bookmark)

> **Read this first in every new session.** Update it at the end of every step (not only every phase).
> Keep it short. History goes in `docs/BUILD_LOG.md` and `progress.md`, not here.
>
> **Trust, but verify:** before continuing, compare this file with the real repo (`git log --oneline -10`, `git status`, the folders that exist). If they disagree, the **repo is right**: fix this file and say so.

---

> ## 📌 PINNED: waiting on the user (don't forget)
> 1. **Competition:** answers recorded in `docs/competition/08_SUBMISSION_PLAN.md` §6 (target 4 Dec, deadline 4 Jan; no cut: build exactly as BUILD_PLAN; cloud on free-credit Azure + AWS first). Interviews: the user does them later (still 20% of the score).
> 2. **Check the IP terms** of the competition and **your employment contract** (side projects, IP, competitions) before submitting anything.
> 3. **Update Docker Desktop** (it shows "no longer supported"; engine 29.2.0). Do it between phases, then `make up` again.
> 4. Optional: in VS Code, set the default terminal to PowerShell (the venv auto-activation is already switched off).
> 5. **The demo video:** the M1-only video is dropped (if D5 = yes); the competition demo video (≤ 2 min, webcam overlay) is recorded 22–28 Dec.
> 7. **OpenAI credit:** the key works but the account has $0 (`insufficient_quota`, 18 Nov). Add $5–10 at platform.openai.com → Settings → Billing before the 2.1b OpenAI record run. Anthropic key + credit ✅ (tested 18 Nov).
> 6. **Exams (whenever you like):** `docs/learn/exams/README.md`. Ready: 1.2, 1.3, 1.4a, 1.4b, 1.5, 1.6, 1.7, 1.8, 2.1, 2.2, 2.3, 2.3b (+ part 5 erp-writer), 2.3c, 2.4a, 2.4b, 2.5. None taken yet.

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | M2: AI on the ambiguous payments (**M1 ✅** 17 Nov 2026; tag `m1-done` pushed after PR #22) |
| **Current phase** | **2.5 Tracing in progress** on `feat/2.5-tracing`, **PR #37 open, NOT merged** (code + 13 tests done; live proof + docs + one CI fix left). Before it, merged this session (21–23 Nov): 2.4b (#34), 2.4c statement account check (#35), 2.4d payment kind + bank accounts admin (#36). `main` = `de95fee` |
| **Last finished step** | 2.5 code: `observability/tracing.py` (OTLP/HTTP, off without `OTEL_EXPORTER_OTLP_ENDPOINT`; FastAPI/SQLAlchemy/httpx; Temporal `TracingInterceptor` on every client; `_trace` traceparent in the outbox payload, consumers continue it), `observability/genai.py` (one `chat {model}` span per gateway call, GenAI semconv + tenant/tier/prompt/cost/status, **never prompt/answer text**; `llm_usage.trace_id` filled), Langfuse Cloud EU exporter that only gets **global-tier LLM spans** (`LangfuseFilter`), Jaeger 2.23.0 in Compose profile `obs` (`make obs-up`, UI :16686, OTLP :4318). Pins: opentelemetry 1.45.2 / instrumentation 0.66b2. Local: unit 687 ✅, lint ✅, mypy ✅. The user created the Langfuse account (EU) and put both keys in `.env` (checked present, values not read). `.env` OTLP endpoint changed 4317 → 4318 (HTTP) |
| **Next step** | ✅ **1. CI fixed** (23 Nov, `7bbb144`: `get_workflow_handle(id)` instead of `get_workflow_handle_for`, which has no overload for a 2-argument `run`; all 4 CI jobs green; BUILD_LOG #032 problem 3). ✅ **Python patch pinned** (`backend/.python-version` 3.13.18 + a CI check). ✅ **Step-3 docs that don't need the proof:** ADR-024, TOOLS, STRUCTURE, lesson `docs/learn/tracing/`, exam 2.5. **2. Live proof** (needs ~2 GB free): `make up-lite` + temporal, `make obs-up`, `make worker` + `make agents` + `make events` + `make api`, one real AI match on the demo tenant (a hard line, e.g. upload a typo'd statement), then guide the user click by click: Jaeger http://localhost:16686 (one trace: HTTP → workflow → activity → `chat claude-sonnet-5-5`) and Langfuse Cloud (the LLM span with tokens/cost); screenshots in `docs/proofs/2.5/`. If Langfuse rejects spans, check its OTLP docs for a required header (e.g. `x-langfuse-ingestion-version`). ✅ **2. Live proof done** (23 Nov): trace `b4f4206c…` 19 spans api → worker-workflows → worker-agents → `chat claude-haiku-5-5` + `chat claude-sonnet-5-5`; Langfuse got exactly the 2 generations, Input/Output empty; `llm_usage.trace_id` = the same id; real cost $0.0062; screenshots `docs/proofs/2.5/01–05`. **2.5c fixes found by the live proof (23 Nov), to build next on this PR, then re-run the proof:** (1) no DB spans: `SQLAlchemyInstrumentor` 0.66b2 refuses SQLAlchemy 2.1.8 (try `skip_dep_check=True` + a test that a span appears, else remove + note); (2) the httpx instrumentor is dead code (we use `httpx2`): remove; (3) log `trace_id` (`692c…`) ≠ OTel trace id (`b4f4…`): logs must use the OTel id; (4) our `gen_ai.usage.input_tokens` excludes cached tokens (the SDK's includes them); (5) the Anthropic SDK 2.5.0 emits its own `anthropic.messages.create` span (no text by default; content only with `traces.content_mode="content"`): guard test + ADR-024 + lesson; (6) Jaeger counts "GenAI calls: 4" for 2 calls (both spans say `gen_ai.operation.name=chat`); (7) a stale `ErpSync` schedule after `make demo` points to a deleted connection (not 2.5: prune in `make demo` or note for 3.x); (8) Langfuse shows $0.002 vs our $0.0062 (it prices from its own table, misses 4,008 cache-write tokens): send our cost + cache usage in the attributes Langfuse reads (check its OTel docs first). **3. Docs left for 2.5 (after the fixes):** BLUEPRINT (observability as built), BUILD_LOG #032 proof block, INTERVIEW_PREP, proof tracker, competition docs, progress.md; check the lesson's span names against the real Jaeger trace. **4.** Merge #37 after green CI (Claude merges). **5.** 2.6 eval harness + CI gate, 2.7 OIDC SSO, 2.8 Demo 2; then the learning pass before M3 |
| **Waiting on** | The user: the 📌 PINNED list (OpenAI credit, Docker Desktop update, contract/IP check, exams). Nothing else: the Langfuse keys are in `.env` |
| **Last updated** | 23 Nov 2026: live proof done; **running now: the 5 containers (`make up` + `make obs-up`); app processes stopped**. Stop with `make obs-down` + `make down` at the end. **Environment:** nothing running (0 containers); no cloud resources; branch `feat/2.5-tracing` pushed; auto-compact OFF |

## Pre-M0 decisions (needed before 0.1 / 0.2)
- [x] Repo plan: **public `cashflow-copilot`** (showcase README only, copied from `docs/public/README.md`; contact details filled in) + **private `cashflow-copilot-platform`** (the real code; a commercial product).
- [x] Public repo live: https://github.com/mohamedsahadm786/cashflow-copilot (README pushed 10 Nov 2026, commit `b21a864`). To update it, edit `docs/public/README.md` here, then copy and push
- [x] Private build repo: https://github.com/mohamedsahadm786/cashflow-copilot-platform (renamed; empty; access checked 10 Nov 2026). Phase 0.1 builds here
- [x] Git global email set to `mohamedsahadm786@gmail.com` (10 Nov 2026)
- [x] Public repo squashed to one commit `615fcf2` under the user's email (the user ran the force-push, 10 Nov 2026)
- [x] Demo tenant: **Rimalcrest Distribution LLC** (slug `rimalcrest`). "Zayan" was rejected because it clashes with real Dubai traders.
- [x] Task runner: **Makefile**; install `make` in 0.1 step 1

## Environment state (what exists on the laptop for this project)
| Thing | State |
|---|---|
| Git repository | ✅ `main`, remote = private `cashflow-copilot-platform` |
| `backend/` / `.venv` | ✅ created (Python 3.13.7) |
| Docker Compose stack | ✅ `core` profile (`make up` / `make down`); volumes `cashflow_pgdata`, `cashflow_temporaldata`, `cashflow_s3data`. Temporal UI http://localhost:8233, RustFS console http://localhost:9001/rustfs/console/ |
| `erp` profile (Odoo 19) | ✅ `make erp-up` / `make erp-down` (erp-up stops temporal + s3 for RAM; erp-down removes the containers, data stays in volumes). Volumes `cashflow_odoodata`, `cashflow_odoodbdata`. Databases `rimalcrest` (demo, seeded) and `rimalcrest_test` (contract tests). **Browser login:** http://localhost:8069/web/login?db=rimalcrest — user `admin`, password = `ODOO_ADMIN_PASSWORD` in `.env` (the database manager page is off, so plain `localhost:8069` shows "disabled" until the browser remembers the database). API keys in `.env` expire after 89 days (**rotate by ~11 Feb 2027**: empty the four ODOO_*API_KEY lines, run `make odoo-init` and `make odoo-init-test`) |
| Tools | make 4.4.1, gh 2.103.3 (logged in as mohamedsahadm786; full path `C:\Program Files\GitHub CLI\gh.exe` until a new terminal is opened) |
| Running containers for this project | **none** (`make down` on 17 Nov after the click-through; Docker Desktop may still be open: quit it from the tray to get ~2 GB back). The dev DB volume holds the used demo data (re-seed with `make demo` before any demo; password `Demo-Rimalcrest-2026` once the Makefile fix is merged) |
| WSL / Docker VM memory | `C:\Users\moham\.wslconfig` = `memory=2GB`, `swap=2GB`, `processors=2`, `[experimental] autoMemoryReclaim=dropCache` (the user set it 17 Nov; it was 6GB and the VM took 1.9 GB at boot). Enough for `up-lite`; **raise to 3GB for the `erp` profile (Odoo)**, then `wsl --shutdown` and restart Docker |
| Cloud resources | none (nothing to destroy) |

## Phase tracker (✅ done · 🔄 in progress · ⬜ not started)
| M0 | 0.1 ✅ · 0.2 ✅ · 0.3 ✅ · 0.4 ✅ · 0.5 ✅ · 0.6 ✅ |
|---|---|
| **M1** | 1.1 ✅ · 1.2 ✅ · 1.3 ✅ · 1.4a ✅ · 1.4b ✅ · 1.5 ✅ · 1.6a ✅ · 1.6b ✅ · 1.7 ✅ · 1.8 ✅ · 1.9 ✅ · 1.10 ✅ |
| **M2** | 2.1a ✅ · 2.1b ✅ · 2.2 ✅ · 2.3a ✅ · 2.3b ✅ · 2.3c ✅ · 2.3d ✅ · 2.4a ✅ · 2.4b ✅ · 2.4c ✅ · 2.4d ✅ · 2.5 🔄 · 2.6 ⬜ · 2.7 ⬜ · 2.8 ⬜ |
| **M3** | 3.1 ⬜ · 3.2 ⬜ · 3.3 ⬜ · 3.4 ⬜ · 3.5 ⬜ · 3.6 ⬜ · 3.7 ⬜ · 3.8 ⬜ · 3.9 ⬜ · 3.10 ⬜ |
| **M4** | 4.0 ⬜ · 4.1 ⬜ · 4.2 ⬜ · 4.3 ⬜ · 4.4 ⬜ · 4.5 ⬜ · 4.6 ⬜ · 4.7 ⬜ |
| **M5** | 5.1 ⬜ · 5.2 ⬜ · 5.3 ⬜ · 5.4 ⬜ · 5.5 ⬜ |
| **M6** | 6.1 ⬜ · 6.2 ⬜ · 6.3 ⬜ · 6.4 ⬜ · 6.5 ⬜ · 6.6 ⬜ · 6.7 ⬜ · 6.8 ⬜ · 6.9 ⬜ |
| **M7** | 7.1 ⬜ · 7.2 ⬜ · 7.3 ⬜ · 7.4 ⬜ · 7.5 ⬜ · 7.6 ⬜ |
| **M8** | 8.1 ⬜ · 8.2a ⬜ · 8.2b ⬜ · 8.3 ⬜ · 8.4 ⬜ · 8.5 ⬜ |
| **M9** | 9.1 ⬜ · 9.2 ⬜ · 9.3 ⬜ · 9.4 ⬜ · 9.5 ⬜ |

## Inside the current phase (2.4b calibration, branch `feat/2.4b-calibration`)
```
2.4b ✅ decisions (21 Nov): option A (300 lines), hand-written isotonic + Clopper-Pearson (no new deps), Markdown reliability table, recording pre-approved under $10
2.4b ✅ generator + calibration code + recording ($1.07) + tests (unit 598, mutation 8/9)
2.4b ✅ docs (BLUEPRINT, BUILD_LOG #029, exam, INTERVIEW_PREP, proof tracker, progress)
2.4b ✅ PR #34 → green CI → merged
2.4c ✅ PR #35 → green CI → merged
```
(Earlier phases' step lists live in `docs/BUILD_LOG.md`.)
Note: on Git Bash, prefix `docker exec ... /usr/...` paths with `MSYS_NO_PATHCONV=1`.
Note: run heavy commands one at a time; for DB-only phases start just Postgres:
`docker compose --env-file .env -f deploy/compose/docker-compose.yml --profile core up -d --wait postgres`
Note: lessons still call the demo tenant "Zayan" (rejected name; the data says Rimalcrest). Rename in the lessons before anything is published.

## Open threads (things half-done or promised)
- **Create AI Agents Championship (Dubai)**: **user already registered**; entering Cashflow Copilot in **Best Business AI Agent**; M3 = the competition prototype. Waiting on the user for the official guidelines (deadline, deck/video rules). Check IP terms + employment contract first. Notes: docs/competition/
- The user reads lessons 06–12 in parallel with building (optional; can be folded into each phase).
- Before the employer GPU server is used (phase 8.2a): get a written "yes" from the employer.
- Track B1 (controller interview script) hasn't started.
- Disk: two small anonymous Docker volumes (~150 MB) left by the one-off `docker compose run` Odoo setup; harmless. The user can remove them with `docker volume prune` (it only removes volumes no container uses; the named `cashflow_*` volumes are in use by stopped containers and are kept).
