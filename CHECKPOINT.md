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
> 6. **Exams (whenever you like):** `docs/learn/exams/README.md`. Ready: 1.2, 1.3, 1.4a, 1.4b, 1.5, 1.6, 1.7, 1.8, 2.1, 2.2, 2.3, 2.3b (+ part 5 erp-writer), 2.3c, 2.4a. None taken yet.

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | M2: AI on the ambiguous payments (**M1 ✅** 17 Nov 2026; tag `m1-done` pushed after PR #22) |
| **Current phase** | **2.4a ✅ merged 20 Nov (PR #32, `a7afdcb`).** Done this session (19–20 Nov): 2.3a Temporal (#27), 2.3b event bus (#28), 2.3c schedules (#29), 2.3d erp-writer (#30), plan docs (#31), 2.4a AI step + re-matching (#32). **Next: 2.4b calibration** (agreed 20 Nov: ~300 synthetic hard lines generated from `master_data.json`, labelled synthetic; isotonic calibration on 60%, tested on 40%, fixed seed; reliability chart + ECE; AI may auto-apply only if the lower 95% Clopper–Pearson bound of precision ≥ 0.99 at a threshold, else it stays review-only; Haiku vs Sonnet measured; recording cap $10, ask the user before recording) |
| **Last finished step** | 2.4a merged: AI eval on the 10 hard lines = 3 found, 5 honest no, 1 missed, 1 wrong (the planted double-payment trap, stated at 0.85 = a correct answer's 0.85); recorded $0.029, replayed free in CI. Unit 636, integration 172, Odoo 11, CI green. Wind-up done 20 Nov (CHECKPOINT, progress, BUILD_LOG #024–#028) |
| **Next step** | **0. RAM check** (read-only). **1.** Phase 2.4b on a new branch: build the synthetic eval generator (`corpus/tools/`, derive from `master_data.json`) + calibration/threshold code (no cost); show the user the numbers plan; **ask before recording** (est. $6–7, cap $10). **2.** Then M2 continues: 2.5 OpenTelemetry + Langfuse, 2.6 eval harness + CI gate, 2.7 OIDC SSO, 2.8 Demo 2. **After M2, before M3: the learning pass** (memory `project-learning-pass-after-m2`: teach everything built, then the production-scale version). Planned later: **3.7b** tenant settings tab (limits + optional dual approval). **Later:** OpenAI recording once credit is added |
| **Waiting on** | The user: the 📌 PINNED list above; the OK before the 2.4b recording |
| **Last updated** | 20 Nov 2026, end of session. **Environment:** nothing running (Docker stopped, 0 containers); no cloud resources; Temporal's dev volume keeps the demo tenant's schedules (they fire only while Temporal + `make worker` run; run `make schedules` after `make demo`); auto-compact is OFF (the user checks `/context` and winds up by hand) |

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
| **M2** | 2.1a ✅ · 2.1b ✅ · 2.2 ✅ · 2.3 ⬜ · 2.4 ⬜ · 2.5 ⬜ · 2.6 ⬜ · 2.7 ⬜ · 2.8 ⬜ |
| **M3** | 3.1 ⬜ · 3.2 ⬜ · 3.3 ⬜ · 3.4 ⬜ · 3.5 ⬜ · 3.6 ⬜ · 3.7 ⬜ · 3.8 ⬜ · 3.9 ⬜ · 3.10 ⬜ |
| **M4** | 4.0 ⬜ · 4.1 ⬜ · 4.2 ⬜ · 4.3 ⬜ · 4.4 ⬜ · 4.5 ⬜ · 4.6 ⬜ · 4.7 ⬜ |
| **M5** | 5.1 ⬜ · 5.2 ⬜ · 5.3 ⬜ · 5.4 ⬜ · 5.5 ⬜ |
| **M6** | 6.1 ⬜ · 6.2 ⬜ · 6.3 ⬜ · 6.4 ⬜ · 6.5 ⬜ · 6.6 ⬜ · 6.7 ⬜ · 6.8 ⬜ · 6.9 ⬜ |
| **M7** | 7.1 ⬜ · 7.2 ⬜ · 7.3 ⬜ · 7.4 ⬜ · 7.5 ⬜ · 7.6 ⬜ |
| **M8** | 8.1 ⬜ · 8.2a ⬜ · 8.2b ⬜ · 8.3 ⬜ · 8.4 ⬜ · 8.5 ⬜ |
| **M9** | 9.1 ⬜ · 9.2 ⬜ · 9.3 ⬜ · 9.4 ⬜ · 9.5 ⬜ |

## Inside the current phase
```
1.3 ✅ cashflow_lookup role (NOLOGIN, BYPASSRLS): create-lookup-role.sh, called by the init script; applied to the existing volume
1.3 ✅ migration 0002: ENABLE + FORCE RLS + tenant_isolation (NULLIF) on 16 tables + tenants; platform_list_active_tenants()
1.3 ✅ tenancy/context.py tenant_transaction(); tenancy/lookups.py; app.state.sessionmaker
1.3 ✅ 13 RLS tests as the app role; 1.2 constraint tests set the tenant; mutation test 5/5
1.3 ✅ BLUEPRINT 4.1/4.2/4.3/22; lesson 05c Scene 8; exam 1.3; BUILD_LOG #010
```
1.4a ✅ spec: per-IP login limit + per-tenant API limit added (BLUEPRINT §12.3, §17); 1.4 split in BUILD_GUIDE/BUILD_PLAN
1.4a ✅ PyJWT 2.15.1 + argon2-cffi 25.1.0; keys (`make keys`); tokens; login (tenant slug + email) / refresh rotation / logout; migration 0003 (lookups + users.locked_at); permissions + deps; login limits L1–L3
1.4a ✅ tests: 284 unit/API + 47 integration; mutation test 11 (all caught after 2 test fixes, 1 equivalent)
1.4a ✅ docs: BLUEPRINT §4.3/5.1/11/12.1/12.3/17, BUILD_GUIDE, TOOLS, BUILD_LOG #011, INTERVIEW_PREP, proof tracker, lesson 05c, exam 1.4a
1.4a ✅ PR #10 → green CI (3 jobs) → merged
1.4b ✅ approvals + idempotency + outbox writer + token bucket + migration 0004; 289 + 82 tests; mutation 13/13; docs + exam 1.4b
1.4b ✅ PR #11 → green CI (3 jobs) → merged
1.5 ✅ audit writer + verifier + migration 0005 + endpoints + audit rows wired in; 302 + 99 tests; mutation 8/8; docs + exam 1.5
1.5 ✅ PR #12 → green CI (3 jobs) → merged
1.6a ✅ erp profile + bootstrap + seed (JSON-2) + connectors + contract tests; 0004 downgrade fix; mutation 10/10; docs + ADR-023
1.6a ✅ PR #13 → green CI (3 jobs) → merged
1.6b ✅ connections (0006) + envelope encryption + run_erp_sync; fake + real Odoo proofs; mutation 6/6; docs + exam 1.6
1.6b ✅ PR #14 → green CI (3 jobs) → merged
1.7 ✅ steps 1–2: `bankfiles/` (base, mt940 ✍️, camt053 via defusedxml 0.7.1, csv_export); 13 corpus files → 66 lines (39 credits), all balance; 80 unit tests incl. Hypothesis round trip; mutation 12/12
1.7 ✅ corpus fix: the 7 MT940 files now follow SWIFT (:61: entry date MMDD, fee type NMSC); validate.py 0 errors
1.7 ✅ step 3: `storage/objects.py` (boto3 1.44.3, OK'd 15 Nov) + `bankfiles/ingest.py` (10 MB / 99,999 lines, SHA-256 dedupe, S3 first, one transaction: statement + lines + 39 events + audit); S3_REGION=us-east-1 on the laptop; CI starts RustFS
1.7 ✅ step 4: unit 430 · integration 122 (bank 11) · mutation 18/18 (parsers 12, ingest 6)
1.7 ✅ step 5: docs (BLUEPRINT, TOOLS, STRUCTURE, BUILD_LOG #016, INTERVIEW_PREP, proof tracker, lessons 02 + 05c, Doubts 41–42) + exam 1.7
1.7 ✅ PR #15 → green CI (3 jobs) → merged
1.8 ✅ steps 1–3: `matching/clean.py`, `subset_sum.py`, `rules.py` (all ✍️, pure); `normalise_name` moved there (+ `trading`)
1.8 ✅ step 4: `matching/service.py`: facts from the DB, decision stored, `apply_proposal()` (locks in a fixed order, `populate_existing`, 3 invariants)
1.8 ✅ step 5: `evals/cash/golden.json` (39 lines; double payments labelled) + `run.py` + `evals/baselines/cash.json`; `make eval-cash`
1.8 ✅ step 6: unit 487 · integration 132 (matching 9: DB = eval on all 39 lines) · mutation 19/19
1.8 ✅ step 7–8: docs (BLUEPRINT as built, BUILD_LOG #017, INTERVIEW_PREP ×4, proof tracker, STRUCTURE, lesson 05c) + exam 1.8
1.8 ✅ PR #16 → green CI (3 jobs) → merged
1.9 ✅ backend: `api/cash.py` (4 endpoints), approve → apply in one transaction, maker-checker for manual matches, OpenAPI export + staleness test, `make seed-demo`
1.9 ✅ frontend: Vite 8 + React 19 + TS 5.9 + TanStack + Tailwind 4, typed client, 5 screens, 11 tests, CI job; npm 11.21.1 (npm 10 crashed: jsdom 30 needs Node 22.22.2)
1.9 ✅ proof: live click-through (analyst step 1 → controller applies → maker-checker), 7 screenshots; unit 489 · integration 143 · mutation 5/5; docs + BUILD_LOG #018
1.9 ✅ PR #18 → green CI (4 jobs) → merged
1.10 ✅ code: inbox tab, badges, date filter, upload, audit screen, make up-lite / demo, DEMO_M1.md; frontend 16 · unit 489 · integration 149
1.10 ✅ PR #20 → green CI (4 jobs) → merged
1.10 ✅ live click-through 9/9 (17 Nov); video deferred to after M4; Makefile `p` quoting fix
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
