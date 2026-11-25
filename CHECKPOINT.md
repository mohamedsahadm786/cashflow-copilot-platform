# CHECKPOINT.md — Where we are right now (the bookmark)

> **Read this first in every new session.** Update it at the end of every step (not only every phase).
> Keep it short. History goes in `docs/BUILD_LOG.md` and `progress.md`, not here.
>
> **Trust, but verify:** before continuing, compare this file with the real repo (`git log --oneline -10`, `git status`, the folders that exist). If they disagree, the **repo is right**: fix this file and say so.

---

> ## 📌 PINNED: waiting on the user (don't forget)
> 1. **Competition:** answers in `docs/competition/08_SUBMISSION_PLAN.md` §6 (target 4 Dec, deadline 4 Jan; build exactly as BUILD_PLAN; cloud on free-credit Azure + AWS). The user does the customer interviews later (20% of the score).
> 2. **Check the IP terms** of the competition and **your employment contract** (side projects, IP, competitions) before submitting anything.
> 3. **Update Docker Desktop** (it shows "no longer supported"; engine 29.2.0). Between phases, then `make up` again.
> 4. Optional: VS Code default terminal → PowerShell.
> 5. **Demo video:** separate milestone videos are dropped (D5); the competition video (≤ 2 min, webcam overlay) is recorded 22–28 Dec. Its scenes come from `docs/demo/DEMO_M1.md` + `DEMO_M2.md` (rehearsed).
> 6. **Exams (whenever you like):** `docs/learn/exams/README.md`. Ready: 1.2, 1.3, 1.4a, 1.4b, 1.5, 1.6, 1.7, 1.8, 2.1, 2.2, 2.3, 2.3b, 2.3c, 2.4a, 2.4b, **2.5, 2.6, 2.7**. None taken yet.
> 7. **OpenAI credit:** the key works but the account has $0 (`insufficient_quota`, 18 Nov). Add $5–10 at platform.openai.com → Billing before an OpenAI record run. Anthropic key + credit ✅.
> 8. **Live SSO proof (2.7, ⏳ pending):** the personal Microsoft account (gmail-based, `live.com`) has **no Entra directory** (AADSTS16000), and starting the Azure free trial now would start its 30-day credit clock before the December cloud demo. Waits for the **next Azure account (~8 Dec 2026)**. Then, click by click: Entra → App registrations → New (multitenant; Web redirect `http://localhost:5173/api/v1/auth/sso/callback`) → client secret (the user pastes id + secret into `.env`: `OIDC_ENTRA_CLIENT_ID`, `OIDC_ENTRA_CLIENT_SECRET`) → one test user → `make sso-config TENANT=rimalcrest PROVIDER=entra DIRECTORY=<directory id> DOMAINS=<x>.onmicrosoft.com` → `make invite TENANT=rimalcrest EMAIL=<test user> ROLE=analyst` → sign in → screenshots `docs/proofs/2.7/` → proof tracker row ⏳ → ✅.

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | M2: AI foundations, **done** (tag `m2-done` on `fdeebcf`, 24 Nov 2026; the tag notes the pending live SSO login). **M1 ✅** (tag `m1-done`). Next: the learning pass, then **M3** |
| **Current phase** | **M3, phase 3.1** (mailbox). **3.1a ✅ merged** (#47, `e0626fb`, 25 Nov 2026): fake Gmail over the 70 corpus emails, `POST /webhooks/gmail` (Pub/Sub OIDC verified), `MailboxSync` / `EmailIngest` / `MailSubscriptionRenew`, migration 0011. **3.1b ⬜** (real Gmail) |
| **Last finished step** | 25 Nov 2026: 3.1a merged (PR #47; CI unit 859 + integration 201 incl. the 70-email proof, run twice = 70). Built by a helper agent from the approved spec, reviewed here: quota wording corrected (raw `messages.get` = 60 units), one wrong test fixed after the first CI run. Integration tests were **not** run on the laptop (0.49 GB free RAM); CI ran them |
| **Next step** | **0. RAM check.** **1. Phase 3.1b (real Gmail)** needs the user's decisions first (shown 25 Nov): (a) a Google Cloud project with Pub/Sub — free tier but **needs a billing account: ask, never set up without OK**; (b) push to the laptop via a free `cloudflared` tunnel (recommended) or a pull subscription; (c) known gotchas: OAuth app in Testing mode = refresh tokens expire after 7 days; `gmail.readonly` is a restricted scope (Google verification before selling); confirm both in Google's docs. If the user prefers, do **3.2 (classifier + eval)** first: it needs no Google account. **2.** Optional laptop check after a PC restart: `make demo`, `make mail-sync TENANT=rimalcrest`, 70 rows. Learning pass resumes later (topics left: the map minus 3, 16, 17, 19). **When the new Azure account exists:** pinned 8 |
| **Waiting on** | The user: pinned 1–8 (the live SSO proof, OpenAI credit, Docker update, contract/IP check, exams) |
| **Last updated** | 24 Nov 2026, session wind-up (context ~72% full). **Environment:** nothing running, 0 containers; no cloud resources; branch `main` clean |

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
| **M3** | 3.1 🔄 (a ✅, b ⬜) · 3.2 ⬜ · 3.3 ⬜ · 3.4 ⬜ · 3.5 ⬜ · 3.6 ⬜ · 3.7 ⬜ · 3.8 ⬜ · 3.9 ⬜ · 3.10 ⬜ |
| **M4** | 4.0 ⬜ · 4.1 ⬜ · 4.2 ⬜ · 4.3 ⬜ · 4.4 ⬜ · 4.5 ⬜ · 4.6 ⬜ · 4.7 ⬜ |
| **M5** | 5.1 ⬜ · 5.2 ⬜ · 5.3 ⬜ · 5.4 ⬜ · 5.5 ⬜ |
| **M6** | 6.1 ⬜ · 6.2 ⬜ · 6.3 ⬜ · 6.4 ⬜ · 6.5 ⬜ · 6.6 ⬜ · 6.7 ⬜ · 6.8 ⬜ · 6.9 ⬜ |
| **M7** | 7.1 ⬜ · 7.2 ⬜ · 7.3 ⬜ · 7.4 ⬜ · 7.5 ⬜ · 7.6 ⬜ |
| **M8** | 8.1 ⬜ · 8.2a ⬜ · 8.2b ⬜ · 8.3 ⬜ · 8.4 ⬜ · 8.5 ⬜ |
| **M9** | 9.1 ⬜ · 9.2 ⬜ · 9.3 ⬜ · 9.4 ⬜ · 9.5 ⬜ |

## Session hand-off (23–24 Nov 2026): what this session did, and what the next one must know

**Merged (all squash, green CI, branch deleted):**
| PR | What |
|---|---|
| #37 | 2.5 tracing: OTel (FastAPI, SQLAlchemy in all 4 processes, Temporal, outbox `_trace`), one GenAI span per LLM call (no text), Jaeger (laptop), Langfuse Cloud EU for global-tier LLM spans with **our** cost; live-proven + 8 fixes found by the live trace (2.5c) |
| #38, #40 | 2.6 eval harness + CI gate: `make eval`, `evals/gates.toml` (0 tolerance in replay, cost +10%), `evals.yml` compares with **main's** baselines; prompt lock (`llm/prompts/LOCK.json`); proof PR #39 failed and was closed unmerged |
| #41, #42 | 2.7 OIDC SSO (Entra, Google): our own client on PyJWT + httpx2 (no Authlib), PKCE S256, sealed 10-min login cookie, `tid`+`oid` / `sub` never email, migration 0010, `make sso-config` / `make invite`, login buttons. Live login ⏳ |
| #43 | 2.8 Demo 2, rehearsed **live** (real model calls): `docs/demo/DEMO_M2.md`; fix: the AI's no-match reason shown on the line's task |
| #44 | checkpoint + tag `m2-done` |

**Run things (laptop):**
- Integration tests need only Postgres + Redis: `docker compose --env-file .env -f deploy/compose/docker-compose.yml --profile core up -d --wait postgres redis`, then `cd backend && uv run pytest -m integration <files>`; stop them after.
- The full live stack (Demo 2): `make up`, `make obs-up`, `make demo p=Demo-Rimalcrest-2026`, then the 5 processes with `WORKFLOWS_BACKEND=temporal LLM_MODE=live` (commands in `docs/demo/DEMO_M2.md`). ~3 GB; restart the PC first. Login: `priya@rimalcrest-distribution.example.com` / the `p=` password.
- `make eval` (the gate, $0), `make eval w=1` (ratchet baselines), `make prompt-lock` (after adding a prompt version; released prompts are immutable), `make openapi` after any API change.
- Python is pinned to **3.13.18** (`backend/.python-version`; CI checks it).

**Gotchas learned (save time):**
- Bash heredocs break on an apostrophe inside Python text: write edit scripts to the scratchpad with the Write tool and run them.
- Git Bash + `docker exec` paths: prefix `MSYS_NO_PATHCONV=1`. `gh` is at `C:\Program Files\GitHub CLI\gh.exe`.
- Windows console is cp1252: CLIs that print emoji reconfigure stdout to UTF-8 (done in `evals/gate.py`).
- In `src/`, `print` needs a per-file ruff ignore (command-line tools only); `pytest.raises(match=...)` needs a raw regex.
- The laptop `.env` has `OTEL_EXPORTER_OTLP_ENDPOINT`; unit and integration test settings force it off.
- Approval limits in the demo: analyst AED 25,000, controller 250,000: nobody can fully approve more (choose demo amounts accordingly).

**Open findings (not blocking; pick up in the phase named):**
- **No cross-tab refresh lock** (found 25 Nov while teaching auth): `service.py` says the web app must refresh under a Web Lock, but `frontend/src/api/client.ts` only shares the refresh inside one tab, so two tabs refreshing at the same moment look like token reuse and log the user out. Small fix (`navigator.locks`); agree before building.
- A stale `ErpSync` Temporal schedule after `make demo` points to a deleted connection (fails each run): prune in the 3.x schedules work.
- Redis has no spans yet (M4 observability). FastAPI 0.162's built-in telemetry could replace the instrumentor later (ADR-024 trigger).
- An intermittent unit-test ResourceWarning (seen once on 24 Nov, not reproducible): watch.
- The competition video script (`docs/competition/04_DEMO_VIDEO_SCRIPT.md`) is outdated; rewrite in W5 from the rehearsed demos, never claiming unbuilt scenes (Arabic remittance email, disputes, e-invoice rejection).

**Spend this session:** live LLM calls $0.016 (2.5 proofs) + $0.020 (2.8 rehearsal) = **$0.036**. Nothing else.

**The learning-pass topic map (for next session's first answer):**
1. The database: tables, tenant ids, migrations (1.2) · 2. RLS + pre-tenant lookups (1.3) · 3. Login, JWT, refresh rotation, login limits (1.4a) · 4. Approvals, limits, two-person rule, idempotency, rate limits (1.4b) · 5. The hash-chained audit log (1.5) · 6. ERP sync + outbox (1.6) · 7. Bank files: MT940/camt/CSV parsing + the account check (1.7, 2.4c) · 8. Rule matching + subset-sum (1.8) · 9. The React app (1.9) · 10. The LLM gateway, tiers, record/replay, budget (2.1) · 11. Breakers + fallback (2.2) · 12. Temporal workflows (2.3a) · 13. The event bus: outbox → inbox, SKIP LOCKED, signals (2.3b) · 14. Schedules + ERP write-back (2.3c–d) · 15. The AI step: quarantine, payment kind (2.4a, 2.4d) · 16. Calibration (2.4b; already taught: `docs/learn/eval/`) · 17. Tracing (2.5) · 18. The eval gate + prompt lock (2.6) · 19. SSO (2.7; Doubt 50 + `docs/learn/sso/`) · 20. How all of it runs at high scale (Kubernetes, Kafka, multi-region, cost).

## Open threads (things half-done or promised)
- **Stale Temporal schedules after `make demo`** (found in the 2.5 live proof): an `ErpSync` schedule still points to a connection the re-seed deleted and fails every run. Fix with the 3.x schedules work (prune schedules whose connection is gone, or reset them in `make demo`).
- **Redis has no spans yet** (2.5); add with the M4 observability stack.
- **Create AI Agents Championship (Dubai)**: **user already registered**; entering Cashflow Copilot in **Best Business AI Agent**; M3 = the competition prototype. Waiting on the user for the official guidelines (deadline, deck/video rules). Check IP terms + employment contract first. Notes: docs/competition/
- The user reads lessons 06–12 in parallel with building (optional; can be folded into each phase).
- Before the employer GPU server is used (phase 8.2a): get a written "yes" from the employer.
- Track B1 (controller interview script) hasn't started.
- Disk: two small anonymous Docker volumes (~150 MB) left by the one-off `docker compose run` Odoo setup; harmless. The user can remove them with `docker volume prune` (it only removes volumes no container uses; the named `cashflow_*` volumes are in use by stopped containers and are kept).
