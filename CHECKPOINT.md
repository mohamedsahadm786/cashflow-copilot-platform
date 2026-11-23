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
> 8. **Live SSO proof (2.7, pending):** your personal Microsoft account has no Entra directory (AADSTS16000), so the live "Sign in with Microsoft" waits for your **next Azure account (in ~15 days, around 8 Dec 2026)**. Then: register the app (multitenant; redirect `http://localhost:5173/api/v1/auth/sso/callback`), put the client id + secret in `.env` yourself, create one test user, `make sso-config` + `make invite`, sign in, screenshots in `docs/proofs/2.7/`, flip the proof tracker row to ✅. Never start a free trial early (its 30-day credit clock).
> 6. **Exams (whenever you like):** `docs/learn/exams/README.md`. Ready: 1.2, 1.3, 1.4a, 1.4b, 1.5, 1.6, 1.7, 1.8, 2.1, 2.2, 2.3, 2.3b (+ part 5 erp-writer), 2.3c, 2.4a, 2.4b, 2.5. None taken yet.

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | M2: AI foundations, **done** (tag `m2-done` on `fdeebcf`, 24 Nov 2026; the tag notes the pending live SSO login). **M1 ✅** (tag `m1-done`). Next: the learning pass, then **M3** |
| **Current phase** | **2.8 Demo 2 ✅** (rehearsed live 24 Nov; PR to merge). **M2 code complete**; ⏳ only the live SSO login is pending (pinned item 8). Before it: 2.7 SSO (#41, #42) |
| **Last finished step** | 2.8 (24 Nov): `docs/demo/statement_2026-11-12_ai.mt940` + `DEMO_M2.md`, rehearsed live (3 runs, $0.020; screenshots `docs/proofs/2.8/01–07`); fix found in the rehearsal: the AI's no-match reason on the line's task (`details.ai_reason`, API `TaskOut.ai_reason`, red warning on screen). Docs: BLUEPRINT §8.3 note, BUILD_LOG #035, proof tracker, judge Q&A, video-script pointer, BUILD_GUIDE |
| **Next step** | **0. RAM check.** **1. The learning pass before M3** (the user's plan): start with a map of every M1–M2 topic so the user picks the order; then teach one topic at a time the HOW_TO_TEACH_ME way (real values from our project, the cast table, numbered INPUT → OPERATION → OUTPUT steps, the stored row, a what-if table, a one-line mind map), then how it runs in production at high scale; save each in `docs/learn/`. Then M3 (3.1 mailbox). **When the user has the new Azure account:** the live Entra login (pinned item 8) |
| **Waiting on** | The user: the 📌 PINNED list (OpenAI credit, Docker Desktop update, contract/IP check, exams incl. the new 2.5, 2.6 and 2.7; the pending live SSO proof) |
| **Last updated** | 24 Nov 2026: tag `m2-done` pushed. **Environment:** nothing running; no cloud resources |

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
| **M2** | 2.1a ✅ · 2.1b ✅ · 2.2 ✅ · 2.3a ✅ · 2.3b ✅ · 2.3c ✅ · 2.3d ✅ · 2.4a ✅ · 2.4b ✅ · 2.4c ✅ · 2.4d ✅ · 2.5 ✅ · 2.6 ✅ · 2.7 ✅ (live login ⏳) · 2.8 ✅ |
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
- **Stale Temporal schedules after `make demo`** (found in the 2.5 live proof): an `ErpSync` schedule still points to a connection the re-seed deleted and fails every run. Fix with the 3.x schedules work (prune schedules whose connection is gone, or reset them in `make demo`).
- **Redis has no spans yet** (2.5); add with the M4 observability stack.
- **Create AI Agents Championship (Dubai)**: **user already registered**; entering Cashflow Copilot in **Best Business AI Agent**; M3 = the competition prototype. Waiting on the user for the official guidelines (deadline, deck/video rules). Check IP terms + employment contract first. Notes: docs/competition/
- The user reads lessons 06–12 in parallel with building (optional; can be folded into each phase).
- Before the employer GPU server is used (phase 8.2a): get a written "yes" from the employer.
- Track B1 (controller interview script) hasn't started.
- Disk: two small anonymous Docker volumes (~150 MB) left by the one-off `docker compose run` Odoo setup; harmless. The user can remove them with `docker volume prune` (it only removes volumes no container uses; the named `cashflow_*` volumes are in use by stopped containers and are kept).
