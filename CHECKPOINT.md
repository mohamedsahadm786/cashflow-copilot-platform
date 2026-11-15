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
| **Current phase** | 1.9 frontend scaffold + cash review queue: **✅ done** (PR #18, merged on green CI) |
| **Last finished step** | Phase 1.9 built: backend `api/cash.py` (invoices, bank lines, line detail, manual match), final approval → `apply_proposal()` in the same transaction, maker-checker for manual matches, `make openapi` (+ staleness test), `make seed-demo`; `frontend/` (Vite 8, React 19, TS 5.9, TanStack Router/Query, Tailwind 4, openapi-fetch): login, review queue, line detail (approve/reject), match by hand, invoices; CI job `frontend`. Live click-through + 7 screenshots (`docs/screenshots/1.9_*`). Frontend 11 tests · unit 489 · integration 143 · mutation 5/5 (BUILD_LOG #018). npm 11.21.1 via `make fe-install` (npm 10 crashes). Platform-admin tenant switcher deliberately not built (needs support grants, M6) |
| **Next step** | Phase **1.10 Demo 1** (BUILD_GUIDE 1.10, steps 0–4). Build, in order: (1) **"Waiting for my approval"** tab, first, controllers only (awaiting_controller ∩ my limit ∩ not made by me); (2) **number badges** on every tab (one counts endpoint); (3) **From/To value-date filter** (no time: bank lines have none); (4) **upload a bank file** (`POST /bank-statements`, multipart, analyst+, same `ingest_bank_file` + then `match_new_lines`); (5) **audit screen** (`GET /audit`, controller/tenant_admin); (6) `make demo` (reset → seed → API + web) + the click-by-click video script for the user + README section + tag `m1-done`. Then the user records the 2-minute video, and shares the competition guidelines (M1 complete). Containers: none while writing code; Postgres + Redis (+ RustFS for the upload test) only during test runs |
| **Waiting on** | The user: see the 📌 PINNED list above |
| **Last updated** | 16 Nov 2026 (after phase 1.9 + the user's live walkthrough) |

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
| Running containers for this project | **none** (all stopped 16 Nov 2026, also the API and the dev server). The dev DB holds the walkthrough's state: Al Noor 89,950 applied by Omar, INV-2026-0020 applied by Priya (79,775 left over as a task); `make db-downgrade db-upgrade` + `make seed-demo p=…` gives a fresh start. Both DBs at migration **0006** |
| Cloud resources | none (nothing to destroy) |

## Phase tracker (✅ done · 🔄 in progress · ⬜ not started)
| M0 | 0.1 ✅ · 0.2 ✅ · 0.3 ✅ · 0.4 ✅ · 0.5 ✅ · 0.6 ✅ |
|---|---|
| **M1** | 1.1 ✅ · 1.2 ✅ · 1.3 ✅ · 1.4a ✅ · 1.4b ✅ · 1.5 ✅ · 1.6a ✅ · 1.6b ✅ · 1.7 ✅ · 1.8 ✅ · 1.9 ✅ · 1.10 ⬜ |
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
1.8 ✅ PR #16 → green CI (3 jobs) → merged
1.9 ✅ backend: `api/cash.py` (4 endpoints), approve → apply in one transaction, maker-checker for manual matches, OpenAPI export + staleness test, `make seed-demo`
1.9 ✅ frontend: Vite 8 + React 19 + TS 5.9 + TanStack + Tailwind 4, typed client, 5 screens, 11 tests, CI job; npm 11.21.1 (npm 10 crashed: jsdom 30 needs Node 22.22.2)
1.9 ✅ proof: live click-through (analyst step 1 → controller applies → maker-checker), 7 screenshots; unit 489 · integration 143 · mutation 5/5; docs + BUILD_LOG #018
1.9 ✅ PR #18 → green CI (4 jobs) → merged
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
