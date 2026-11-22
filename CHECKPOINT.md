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
> 6. **Exams (whenever you like):** `docs/learn/exams/README.md`. Ready: 1.2, 1.3, 1.4a, 1.4b, 1.5, 1.6, 1.7, 1.8, 2.1, 2.2, 2.3, 2.3b (+ part 5 erp-writer), 2.3c, 2.4a, 2.4b. None taken yet.

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | M2: AI on the ambiguous payments (**M1 ✅** 17 Nov 2026; tag `m1-done` pushed after PR #22) |
| **Current phase** | **2.4b built on branch `feat/2.4b-calibration`, PR #34, CI green (4 jobs), waiting for the user's manual merge.** 300 synthetic hard lines, hand-written isotonic + Clopper–Pearson, Haiku vs Sonnet recorded for **$1.07** (cap $10). Verdict: **review-only** for both models (best lower bound 0.928 < 0.99; synthetic evidence refused by the gate). Report: `evals/reports/2.4b_calibration.md` |
| **Last finished step** | 2.4b code + recording + docs committed (BLUEPRINT as built, BUILD_LOG #029, exam 2.4b, INTERVIEW_PREP, proof tracker, STRUCTURE). Unit 598, corpus-check green, mutation 8/9 (1 equivalent). Integration green in CI (one fix: the live-test fake had no `model`) |
| **Next step** | **0. RAM check.** **1.** The user merges PR #34 by hand (CI green). **2.** **2.4c statement account check** (agreed 21 Nov: refuse a bank file whose IBAN isn't one of the tenant's registered accounts; BUILD_GUIDE 2.4c; show the values, get the OK, then build). **3.** M2 continues: 2.5 OpenTelemetry + Langfuse, 2.6 eval harness + CI gate, 2.7 OIDC SSO, 2.8 Demo 2. **After M2, before M3: the learning pass** (memory `project-learning-pass-after-m2`). Findings for later: the coincidental-amount trap (a refund whose amount equals an open invoice) is the first thing v2 must fix. Root cause: the quarantined extractor drops "VAT REFUND", so the matcher sees a refund and a typo'd payment as the same facts; fix = a checked `payment_kind` enum in `bank_reference` v2 (BUILD_LOG #029); Haiku vs Sonnet for `reason` is decided on real labelled lines (8.4), not on this synthetic set. Planned later: **3.7b** tenant settings tab. **Later:** OpenAI recording once credit is added |
| **Waiting on** | The user: the 📌 PINNED list above; the manual merge of the 2.4b PR. **Learning (21–22 Nov):** the 2.4b concepts were taught topic by topic and saved in `docs/learn/eval/` (README = read order) |
| **Last updated** | 21 Nov 2026 (2.4b). **Environment:** nothing running (Docker stopped, 0 containers); no cloud resources; Temporal's dev volume keeps the demo tenant's schedules (they fire only while Temporal + `make worker` run; run `make schedules` after `make demo`); auto-compact is OFF (the user checks `/context` and winds up by hand) |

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
| **M2** | 2.1a ✅ · 2.1b ✅ · 2.2 ✅ · 2.3a ✅ · 2.3b ✅ · 2.3c ✅ · 2.3d ✅ · 2.4a ✅ · 2.4b 🔄 · 2.4c ⬜ · 2.5 ⬜ · 2.6 ⬜ · 2.7 ⬜ · 2.8 ⬜ |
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
2.4b ✅ PR #34 → green CI (4 jobs)
2.4b ⬜ the user's manual merge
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
