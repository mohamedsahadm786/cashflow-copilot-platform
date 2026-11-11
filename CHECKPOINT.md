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

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | M1: Core slice (M0 ✅) |
| **Current phase** | 1.2 Schema v1 (Alembic): **🔄 in progress** on branch `phase/1.2-schema` (setup done and pushed; **waiting on the user's draft**) |
| **Last finished step** | 1.2 setup: Alembic + psycopg, `db/base.py` conventions, worked examples `Tenant` + `Customer`, convention tests, migration tests, `cashflow_test` DB, CI integration job; drafting guide `docs/learn/build/1.2_SCHEMA_V1.md` |
| **Next step** | ✍️ **The user drafts batch A** (users, approval_limits, refresh_tokens, idempotency_keys) following `docs/learn/build/1.2_SCHEMA_V1.md`, runs `make test`, says "batch A ready" → Claude reviews → batch B → batch C → generate `0001_schema_v1` → `make test-int` → the `open_amount` constraint test → BUILD_LOG #009 → PR |
| **Waiting on** | The user: see the 📌 PINNED list above |
| **Last updated** | 11 Nov 2026 (night) |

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
| Tools | make 4.4.1, gh 2.103.3 (logged in as mohamedsahadm786; full path `C:\Program Files\GitHub CLI\gh.exe` until a new terminal is opened) |
| Running containers for this project | the 4 `core` containers (stop with `make down` when not building; `make reset` also deletes the data) |
| Cloud resources | none (nothing to destroy) |

## Phase tracker (✅ done · 🔄 in progress · ⬜ not started)
| M0 | 0.1 ✅ · 0.2 ✅ · 0.3 ✅ · 0.4 ✅ · 0.5 ✅ · 0.6 ✅ |
|---|---|
| **M1** | 1.1 ✅ · 1.2 🔄 · 1.3 ⬜ · 1.4 ⬜ · 1.5 ⬜ · 1.6 ⬜ · 1.7 ⬜ · 1.8 ⬜ · 1.9 ⬜ · 1.10 ⬜ |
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
1.2 step 1 ✅ Alembic 1.20.1 + psycopg 3.3.8; alembic.ini (no URL in it), env.py runs as cashflow_migrator (-x db=test)
1.2 step 1 ✅ db/base.py: naming convention, Money/Score/UsdCost, db_enum (CHECK not ENUM), uuidv7 PK, TenantFk
1.2 step 1 ✅ worked examples: Tenant, Customer (composite self-FK, trigram index)
1.2 step 1 ✅ tests: schema conventions (no DB) + migrations up/down/up + drift; mutation-tested 5/5
1.2 step 1 ✅ cashflow_test DB (create-db.sh; fresh-volume init verified); CI integration job (compose postgres+redis)
1.2 step 2 ⬜ ✍️ user drafts batch A → review    (guide: docs/learn/build/1.2_SCHEMA_V1.md)
1.2 step 2 ⬜ ✍️ batch B → review
1.2 step 2 ⬜ ✍️ batch C → review
1.2 step 3 ⬜ make db-revision m="schema v1" id=0001 ; make test-int
1.2 step 4 ⬜ constraint test: open_amount can't go negative / above total ; proof ; BUILD_LOG #009 ; PR
```
Note: on Git Bash, prefix `docker exec ... /usr/...` paths with `MSYS_NO_PATHCONV=1`.
Note: `make` is at `%LOCALAPPDATA%\Microsoft\WinGet\Packages\ezwinports.make_…\bin`; it's on the user PATH for **new** terminals.

## Open threads (things half-done or promised)
- **Create AI Agents Championship (Dubai)**: **user already registered**; entering Cashflow Copilot in **Best Business AI Agent**; M3 = the competition prototype. Waiting on the user for the official guidelines (deadline, deck/video rules). Check IP terms + employment contract first. Notes: docs/competition/
- The user reads lessons 06–12 in parallel with building (optional; can be folded into each phase).
- Before the employer GPU server is used (phase 8.2a): get a written "yes" from the employer.
- Track B1 (controller interview script) hasn't started.
