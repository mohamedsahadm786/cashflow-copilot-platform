# CHECKPOINT.md — Where we are right now (the bookmark)

> **Read this first in every new session.** Update it at the end of every step (not only every phase).
> Keep it short. History goes in `docs/BUILD_LOG.md` and `progress.md`, not here.
>
> **Trust, but verify:** before continuing, compare this file with the real repo (`git log --oneline -10`, `git status`, the folders that exist). If they disagree, the **repo is right**: fix this file and say so.

---

> ## 📌 PINNED: waiting on the user (don't forget)
> 1. **Send the official competition guidelines** from the Create AI Agents portal (submission deadline, pitch-deck and video rules, scoring) → Claude sets the real dates in `docs/competition/07_TIMELINE_AND_CHECKLIST.md`.
> 2. **Check the IP terms** of the competition and **your employment contract** (side projects, IP, competitions) before submitting anything.
> 3. **Update Docker Desktop** (it shows "no longer supported"; engine 29.2.0). Do it between phases, then `make up` again.
> 4. Optional: in VS Code, set the default terminal to PowerShell (the venv auto-activation is already switched off).
> 5. **Exams (whenever you like):** `docs/learn/exams/README.md`. Exams 1.2 (models), 1.3 (RLS), 1.4a (auth), 1.4b (approvals) and 1.5 (audit log) are ready.

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | M1: Core slice (M0 ✅) |
| **Current phase** | 1.6a Odoo + the connector: **✅ done** (PR #13 merged on green CI). Next: 1.6b |
| **Last finished step** | Phase 1.6a built: `erp` profile (Odoo 19.0-20261112 + postgres 17.12), `make odoo-init` / `odoo-init-test` / `odoo-seed` (JSON-2, both DBs seeded: 10 customers, 25 contacts, 100 invoices, 9 paid), `connectors/` (base, Odoo JSON-2, fake), contract tests 17 (fake + real). Fixed: migration 0004's downgrade under FORCE RLS (+ regression test); the test DB trigger left missing by the 1.5 mutation script. Mutation 10/10 (BUILD_LOG #014) |
| **Next step** | **1.6b the sync** (BUILD_GUIDE): `connections` table with envelope encryption (`LocalKms`) + cursor, `bank_statements.connection_id`, the ✍️ upsert (`ON CONFLICT … DO UPDATE … WHERE IS DISTINCT FROM`) + outbox `ar.invoice.synced`, `run_erp_sync(tenant)`, tests (100 invoices; second run 0 changes; crash halfway). Odoo: `make erp-up` |
| **Waiting on** | The user: see the 📌 PINNED list above |
| **Last updated** | 15 Nov 2026 (session end) |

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
| `erp` profile (Odoo 19) | ✅ `make erp-up` / `make erp-down` (erp-up stops temporal + s3 for RAM). Volumes `cashflow_odoodata`, `cashflow_odoodbdata`. Databases `rimalcrest` (demo, seeded) and `rimalcrest_test` (contract tests). **Browser login:** http://localhost:8069/web/login?db=rimalcrest — user `admin`, password = `ODOO_ADMIN_PASSWORD` in `.env` (the database manager page is off, so plain `localhost:8069` shows "disabled" until the browser remembers the database). API keys in `.env` expire after 89 days (**rotate by ~11 Feb 2027**: empty the four ODOO_*API_KEY lines, run `make odoo-init` and `make odoo-init-test`) |
| Tools | make 4.4.1, gh 2.103.3 (logged in as mohamedsahadm786; full path `C:\Program Files\GitHub CLI\gh.exe` until a new terminal is opened) |
| Running containers for this project | none at session end (15 Nov 2026: `make erp-down` + `make down`); the dev DB `cashflow` and `cashflow_test` are at migration **0005** |
| Cloud resources | none (nothing to destroy) |

## Phase tracker (✅ done · 🔄 in progress · ⬜ not started)
| M0 | 0.1 ✅ · 0.2 ✅ · 0.3 ✅ · 0.4 ✅ · 0.5 ✅ · 0.6 ✅ |
|---|---|
| **M1** | 1.1 ✅ · 1.2 ✅ · 1.3 ✅ · 1.4a ✅ · 1.4b ✅ · 1.5 ✅ · 1.6a ✅ · 1.6b ⬜ · 1.7 ⬜ · 1.8 ⬜ · 1.9 ⬜ · 1.10 ⬜ |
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
Note: on Git Bash, prefix `docker exec ... /usr/...` paths with `MSYS_NO_PATHCONV=1`.
Note: run heavy commands one at a time; for DB-only phases start just Postgres:
`docker compose --env-file .env -f deploy/compose/docker-compose.yml --profile core up -d --wait postgres`
Note: lessons still call the demo tenant "Zayan" (rejected name; the data says Rimalcrest). Rename in the lessons before anything is published.

## Open threads (things half-done or promised)
- **Create AI Agents Championship (Dubai)**: **user already registered**; entering Cashflow Copilot in **Best Business AI Agent**; M3 = the competition prototype. Waiting on the user for the official guidelines (deadline, deck/video rules). Check IP terms + employment contract first. Notes: docs/competition/
- The user reads lessons 06–12 in parallel with building (optional; can be folded into each phase).
- Before the employer GPU server is used (phase 8.2a): get a written "yes" from the employer.
- Track B1 (controller interview script) hasn't started.
- 1.6b: make `scripts/odoo_bootstrap.py` print the login link with `?db=rimalcrest` (promised to the user on 15 Nov).
- Disk: two small anonymous Docker volumes (~150 MB) left by the one-off `docker compose run` Odoo setup; harmless. The user can remove them with `docker volume prune` (it only removes volumes no container uses; the named `cashflow_*` volumes are in use by stopped containers and are kept).
