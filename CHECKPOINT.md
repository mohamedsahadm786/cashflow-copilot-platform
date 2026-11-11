# CHECKPOINT.md — Where we are right now (the bookmark)

> **Read this first in every new session.** Update it at the end of every step (not only every phase).
> Keep it short. History goes in `docs/BUILD_LOG.md` and `progress.md`, not here.
>
> **Trust, but verify:** before continuing, compare this file with the real repo (`git log --oneline -10`, `git status`, the folders that exist). If they disagree, the **repo is right**: fix this file and say so.

---

> ## 📌 PINNED: waiting on the user (don't forget)
> 1. **Start Docker Desktop**, then tell Claude "docker is on" → finishes phase 0.6.
> 2. **Send the official competition guidelines** from the Create AI Agents portal (submission deadline, pitch-deck and video rules, scoring) → Claude sets the real dates in `docs/competition/07_TIMELINE_AND_CHECKLIST.md`.
> 3. **Check the IP terms** of the competition and **your employment contract** (side projects, IP, competitions) before submitting anything.
> 4. Optional: in VS Code, set the default terminal to PowerShell (the venv auto-activation is already switched off).

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | M0: Foundation and data repair |
| **Current phase** | 0.6 Compose `core` profile: **🔄 in progress**. All files are written and pushed on branch **`phase/0.6-compose`** (NOT merged, not yet run) |
| **Last finished step** | Phase 0.5b: Arabic emails, camt.053/CSV bank files, PINT AE + MLS; validator 2,900 checks (BUILD_LOG #006) |
| **Next step** | `git switch phase/0.6-compose` → user starts Docker Desktop → `make up` (uses `.env`, already generated) → check all 4 services healthy (`make ps`), test the DB roles (app role has NOBYPASSRLS; connect on **5433**), open Temporal UI :8233 and RustFS console :9001 → measure RAM (`docker stats --no-stream`) → BUILD_LOG #007 → PR → merge → update docs/competition/06_PROOF_TRACKER.md |
| **Waiting on** | The user: see the 📌 PINNED list above |
| **Last updated** | 11 Nov 2026 |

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
| Docker Compose stack | ❌ none yet (phase 0.6) |
| Tools | make 4.4.1, gh 2.103.3 (logged in as mohamedsahadm786; full path `C:\Program Files\GitHub CLI\gh.exe` until a new terminal is opened) |
| Running containers for this project | none |
| Cloud resources | none (nothing to destroy) |

## Phase tracker (✅ done · 🔄 in progress · ⬜ not started)
| M0 | 0.1 ✅ · 0.2 ✅ · 0.3 ✅ · 0.4 ✅ · 0.5 ✅ · 0.6 ⬜ |
|---|---|
| **M1** | 1.1 ⬜ · 1.2 ⬜ · 1.3 ⬜ · 1.4 ⬜ · 1.5 ⬜ · 1.6 ⬜ · 1.7 ⬜ · 1.8 ⬜ · 1.9 ⬜ · 1.10 ⬜ |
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
0.1 step 1 ✅ tools: git 2.39, Python 3.13.7, Docker 29.2, Node 22, make 4.4.1 (installed via winget), uv 0.8.2→0.13.7
0.1 step 2 ✅ git init (branch main) + remote = private repo; .gitignore, .gitattributes (LF). No commit yet
0.1 step 3 ✅ uv init --package --name cashflow backend (Python 3.13)
0.1 step 4 ✅ dev deps: ruff 0.17.4, mypy 2.4.1, pytest 9.2.0, pytest-asyncio 1.4.1.post1, hypothesis 6.170.15, pre-commit 4.7.0
0.1 step 5 ✅ ruff/mypy(strict)/pytest config in backend/pyproject.toml
0.1 step 6 ✅ __version__ + 2 tests (written by Claude: boilerplate; the user drafts core logic only)
0.1 step 7 ✅ .pre-commit-config.yaml (file checks, gitleaks v8.30.0, ruff + mypy local); hooks installed
0.1 step 8 ✅ Makefile (install, hooks, lint, format, typecheck, test, check)
0.1 step 9 ✅ .env.example
0.1 step 10 ✅ make check green; BUILD_LOG #001; first commit + push
```
**Phase 0.1 DONE. Phase 0.2 DONE** (CI green; branch protection impossible on a free private repo → house rule: code via PR, merge only on green CI).
```
```
Note: `make` is at `%LOCALAPPDATA%\Microsoft\WinGet\Packages\ezwinports.make_…\bin`; it's on the user PATH for **new** terminals.

## Open threads (things half-done or promised)
- **Create AI Agents Championship (Dubai)**: **user already registered**; entering Cashflow Copilot in **Best Business AI Agent**; M3 = the competition prototype. Waiting on the user for the official guidelines (deadline, deck/video rules). Check IP terms + employment contract first. Notes: docs/competition/
- The user reads lessons 06–12 in parallel with building (optional; can be folded into each phase).
- Before the employer GPU server is used (phase 8.2a): get a written "yes" from the employer.
- Track B1 (controller interview script) hasn't started.
