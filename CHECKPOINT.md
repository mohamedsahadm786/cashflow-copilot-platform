# CHECKPOINT.md — Where we are right now (the bookmark)

> **Read this first in every new session.** Update it at the end of every step (not only every phase).
> Keep it short. History goes in `docs/BUILD_LOG.md` and `progress.md`, not here.
>
> **Trust, but verify:** before continuing, compare this file with the real repo (`git log --oneline -10`, `git status`, the folders that exist). If they disagree, the **repo is right**: fix this file and say so.

---

> ## 📌 PINNED: waiting on the user (don't forget)
> 1. **Send the official competition guidelines** from the Create AI Agents portal (submission deadline, pitch-deck and video rules, scoring) → Claude sets the real dates in `docs/competition/07_TIMELINE_AND_CHECKLIST.md`. **The user has them and will share them after M1 is complete (said 15 Nov 2026); don't ask before then.**
> 2. **Check the IP terms** of the competition and **your employment contract** (side projects, IP, competitions) before submitting anything.
> 3. **Update Docker Desktop** (it shows "no longer supported"; engine 29.2.0). Do it between phases, then `make up` again.
> 4. Optional: in VS Code, set the default terminal to PowerShell (the venv auto-activation is already switched off).
> 5. **Exams (whenever you like):** `docs/learn/exams/README.md`. Exams 1.2 (models), 1.3 (RLS), 1.4a (auth), 1.4b (approvals), 1.5 (audit log), 1.6 (ERP sync) 1.7 (MT940 parser) and 1.8 (cash matching) are ready.

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | M1: Core slice (M0 ✅) |
| **Current phase** | 1.8 cash matching v1 (rules only): **built, PR #16 open** (waiting for green CI, then merge) |
| **Last finished step** | Phase 1.8 built: `matching/clean.py` ✍️ (invoice numbers in every corpus form; payer found in the reference text), `subset_sum.py` ✍️ (2–5 of the oldest 30, pruned DFS), `rules.py` ✍️ (R1–R6 + overpayment, pure), `service.py` (auto-apply ≥ 0.98 / review / `unmatched_cash` task; `apply_proposal()` with locks + the 3 invariants, one `ar.payment.applied` per invoice). `evals/cash/` golden set (39 lines) + runner + baseline: 29 proposals, 0 wrong; at 0.98: 12 auto, recall 0.36, lower-95 0.78 → threshold kept. Unit 487 · integration 132 · mutation 19/19 (BUILD_LOG #017). Exam 1.8 written |
| **Next step** | Phase **1.9 frontend scaffold** (BUILD_GUIDE): `frontend/` Vite + React 19 + TS + TanStack Router/Query + Tailwind; API client generated from OpenAPI; screens: login, invoice list, **cash review queue** (approve / reject / reassign), tenant switcher (platform admins only). Needs the API endpoints for the queue (`GET /bank-lines?status=review`, `POST /bank-lines/{id}/match`) and approve → `apply_proposal()` wired (1.8 left them as separate calls). **Before starting:** check pinned versions (web search, 14-day rule); Node is a new heavy process: stop Docker except Postgres |
| **Waiting on** | The user: see the 📌 PINNED list above |
| **Last updated** | 15 Nov 2026 (after phase 1.8) |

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
| Running containers for this project | postgres, s3, redis were started for the 1.7/1.8 tests (stop with `make down` at session end). The dev DB `cashflow` and `cashflow_test` are at migration **0006** (1.7 and 1.8 add no migration). RustFS bucket `cashflow-test` exists (created by the tests); `cashflow-dev` is created on first use |
| Cloud resources | none (nothing to destroy) |

## Phase tracker (✅ done · 🔄 in progress · ⬜ not started)
| M0 | 0.1 ✅ · 0.2 ✅ · 0.3 ✅ · 0.4 ✅ · 0.5 ✅ · 0.6 ✅ |
|---|---|
| **M1** | 1.1 ✅ · 1.2 ✅ · 1.3 ✅ · 1.4a ✅ · 1.4b ✅ · 1.5 ✅ · 1.6a ✅ · 1.6b ✅ · 1.7 ✅ · 1.8 🔄 · 1.9 ⬜ · 1.10 ⬜ |
| **M2** | 2.1 ⬜ · 2.2 ⬜ · 2.3 ⬜ · 2.4 ⬜ · 2.5 ⬜ · 2.6 ⬜ · 2.7 ⬜ · 2.8 ⬜ |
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
1.8 🔄 PR #16 → CI → merge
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
