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
> 5. **Demo video:** separate milestone videos are dropped (D5); the competition video (≤ 2 min, webcam overlay) is recorded 22–28 Dec. Its scenes come from `docs/demo/DEMO_M1.md` + `DEMO_M2.md` + `DEMO_M3.md` (all rehearsed; Demo 3 cuts in `docs/competition/04_DEMO_VIDEO_SCRIPT.md`).
> 6. **Exams (whenever you like):** `docs/learn/exams/README.md`. Ready: 1.2, 1.3, 1.4a, 1.4b, 1.5, 1.6, 1.7, 1.8, 2.1, 2.2, 2.3, 2.3b, 2.3c, 2.4a, 2.4b, 2.5, 2.6, 2.7, **3.3 (grounding), 3.7 (credit-note saga)**. None taken yet.
> 7. **OpenAI credit:** the key works but the account has $0 (`insufficient_quota`, 18 Nov). Add $5–10 at platform.openai.com → Billing before an OpenAI record run. Anthropic key + credit ✅.
> 8. **Live SSO proof (2.7, ⏳ pending):** the personal Microsoft account (gmail-based, `live.com`) has **no Entra directory** (AADSTS16000), and starting the Azure free trial now would start its 30-day credit clock before the December cloud demo. Waits for the **next Azure account (~8 Dec 2026)**. Then, click by click: Entra → App registrations → New (multitenant; Web redirect `http://localhost:5173/api/v1/auth/sso/callback`) → client secret (the user pastes id + secret into `.env`: `OIDC_ENTRA_CLIENT_ID`, `OIDC_ENTRA_CLIENT_SECRET`) → one test user → `make sso-config TENANT=rimalcrest PROVIDER=entra DIRECTORY=<directory id> DOMAINS=<x>.onmicrosoft.com` → `make invite TENANT=rimalcrest EMAIL=<test user> ROLE=analyst` → sign in → screenshots `docs/proofs/2.7/` → proof tracker row ⏳ → ✅.
> 9. **Google card hold:** Google placed a US$50 authorisation on the user's card on 26 Nov (Pub/Sub billing, free trial). If the bank hasn't released it by **~6 Dec**, contact Google Cloud billing support (Billing → Support).
> 10. **Gmail test inbox:** connected 26 Nov in Testing mode → the authorisation and the watch end **~2 Dec**; the system then opens a `mailbox_reauth_required` task. Fix: `make gmail-connect TENANT=rimalcrest MAILBOX=<test address> TOPIC=projects/cashflow-copilot-demo/topics/gmail-push` (runbook `docs/runbooks/gmail.md`; each live session needs a new cloudflared URL in `.env` + the Pub/Sub subscription).
> 11. **AWS:** the 2nd account is active ($100 credit, Free plan since 26 Nov, ends ~late May 2027). Still to do (user: later): root MFA, a $1 budget (also earns credit), check the Credits page (plan + expiry); ask AWS support to **close the 1st account** (auto-closed at phone verification, case open). No resources before M6.
> 12. **Open product ideas from the 3.7b walkthrough (not built):** per-person approval limits or a CFO / finance-director role (today above every limit → ERP task); a limit change confirmed by a second admin.
> 13. **Video: create a dedicated demo Gmail** (no personal address on screen: the 3.10 rehearsal showed the presenter's real address in the checked facts and Needs a person) and register it with a plain contact name (`docs/demo/DEMO_M3.md` "Before recording the video").
> 14. ~~Tag `m3-done`~~ done (tag exists).
> 15. **Salesforce Developer Edition org: log in as the admin at least every 30 days** (next by **~30 Dec 2026**). An unused DE org is flagged inactive and then deleted (runbook `docs/runbooks/salesforce.md` §1.4); API calls by the integration user don't count as logins.

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | **M4: collections, e-invoicing, MCP, observability** (4.0 ✅ 30 Nov). M3 ✅ (`m3-done`), M1 ✅ (`m1-done`), M2 ✅ (`m2-done`, live SSO login pending) |
| **Current phase** | **4.0 ✅ (live)** (#75 Salesforce connector + CrmSync + sales holds; #76 declared currency; proven live 30 Nov on a real Salesforce Developer Edition org: seed → connect → sync → 1 hold (Abu Dhabi Hospitality, AED 245,000.00 deal closing 16 Feb 2027) → released by Omar → not reopened; $0; BUILD_LOG #048; docs PR #77). Next: **4.1 CollectionCase** (dunning; it calls `is_on_sales_hold()`) |
| **Last finished step** | 30 Nov 2026: 4.0 docs (BUILD_LOG #048, runbook corrected to the real screens, ADR-021 live corrections, BLUEPRINT currency, proof tracker row "CRM-aware collections guard", INTERVIEW_PREP ×2, Doubts 63–66, screenshots `docs/proofs/4.0/`), committed locally on `docs/4.0-crm-live` |
| **Next step** | **⚠️ 1 Dec 2026 — FOUR STACKED PRs, ALL CI GREEN, NOT MERGED:** **#78** 4.1 CollectionCase (`feat/4.1-collections`, migration 0022, ADR-028) → **#79** 4.3 e-invoicing PINT AE + MLS mock-ASP webhook (`feat/4.3-einvoicing`, 0023, ADR-029) → **#80** 4.4 MCP server + our OAuth 2.1 AS (`feat/4.4-mcp`, 0024, ADR-030, MCP spec 2026-07-28, SDK `mcp` 2.3.0, `make mcp` :8001) → **#81** 4.6 dashboard (`feat/4.6-dashboard`, DSO/aging/auto-apply/queues; CI needed a PR close/reopen because GitHub missed the open event). **Blocker:** the Anthropic API credit ran out (HTTP 400 "credit balance is too low"; ≈ $5.30 used in total); the user tops up on 2 Dec. **Then, in order:** (1) `make collections-record` (live, cap $1.50; report the cost) → add `evals/collections` to `evals/gate.py` + `gates.toml` (rules in `evals/README.md`) → `make eval w=1` → push to #78 → green CI; (2) merge #78 → #79 → #80 → #81 in that order (squash, delete branch; after each merge the next PR's base diff shrinks — re-run CI if GitHub asks); (3) one live walkthrough in the user's browser: `docs/demo/WALKTHROUGH_4.1.md` (Al Noor INV-2026-0076 AED 24,085; `make demo-contact … ROLE=billing`; `TODAY=2026-11-15` shows the final notice), `WALKTHROUGH_4.3.md` (RE → task + case paused → AP → resumed), `WALKTHROUGH_4.4.md` (`claude mcp add --transport http --client-id cashflow-claude-code --callback-port 8721 cashflow http://localhost:8001/mcp` → consent as omar → "What does Al Noor owe us?"; risks: localhost AS acceptance, Vite proxy redirect), `WALKTHROUGH_4.6.md`; (4) one docs PR: BUILD_LOG #049–#052, proof tracker rows (only what the walkthrough shows), INTERVIEW_PREP, CHECKPOINT, progress, DOUBTS. **Left in M4:** 4.2 (credit + the user's 50 hand labels), 4.5 obs stack (postponed: RAM), 4.7 Demo 4. `uv sync` dropped the optional `embed` group (run `make embed-install` when needed). **Pinned 9–15** |
| **Waiting on** | The user: pinned 1–15 (live SSO proof ~8 Dec, OpenAI credit, Docker update, contract/IP check, exams, Google hold, Gmail reconnect ~2 Dec, AWS safety steps, demo Gmail for the video, Salesforce login every 30 days) |
| **Last updated** | 30 Nov 2026, after the 4.0 live proof and docs. **Environment:** dev DB `cashflow` **re-seeded with `make demo` on 30 Nov** (the 3.10 rehearsal state is gone; the **Gmail connection is gone too**: reconnect with `make gmail-connect` for any Gmail demo; the manual Al Noor demo contact no longer exists); **CRM connected** to the real Salesforce DE org (`make crm-connect … CURRENCY=AED`) and synced; the Abu Dhabi Hospitality hold **released by Omar**; the Pub/Sub subscription points to a dead tunnel (harmless; Cloud Shell, runbook `gmail.md` §2); models cached: bge-m3 + gte; cloudflared 2026.10.7; Google Cloud project idle ($0); AWS 2nd account idle |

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
| **M3** | 3.1 ✅ · 3.2 ✅ · 3.3 ✅ · 3.4 ✅ · 3.5 ✅ · 3.6 ✅ · 3.7 ✅ · 3.7b ✅ · 3.8 ✅ · 3.9 ✅ · 3.10 ✅ |
| **M4** | 4.0 ✅ · 4.1 🔄 (PR #78 green, eval recording pending) · 4.2 ⬜ · 4.3 🔄 (PR #79 green) · 4.4 🔄 (PR #80 green) · 4.5 ⬜ · 4.6 🔄 (PR #81 green) · 4.7 ⬜ |
| **M5** | 5.1 ⬜ · 5.2 ⬜ · 5.3 ⬜ · 5.4 ⬜ · 5.5 ⬜ |
| **M6** | 6.1 ⬜ · 6.2 ⬜ · 6.3 ⬜ · 6.4 ⬜ · 6.5 ⬜ · 6.6 ⬜ · 6.7 ⬜ · 6.8 ⬜ · 6.9 ⬜ |
| **M7** | 7.1 ⬜ · 7.2 ⬜ · 7.3 ⬜ · 7.4 ⬜ · 7.5 ⬜ · 7.6 ⬜ |
| **M8** | 8.1 ⬜ · 8.2a ⬜ · 8.2b ⬜ · 8.3 ⬜ · 8.4 ⬜ · 8.5 ⬜ |
| **M9** | 9.1 ⬜ · 9.2 ⬜ · 9.3 ⬜ · 9.4 ⬜ · 9.5 ⬜ |

## Session hand-off (24–30 Nov 2026, updated after 4.0): what this session did, and what the next one must know

**In one line:** learning pass started (topic 3 auth) then paused by the user; **M3 built from 3.1 to 3.10** (+ follow-ups), each phase: values with references → user OK → a helper agent built it from a written spec → reviewed here → PR → green CI → merged → docs PR. Live proofs: real Gmail push (3.1b) and the 3.7b settings walkthrough in the user's browser; **Demo 3 rehearsed fully live (3.10)**: real Gmail → agent → credit note → reply, unknown sender stopped, $0.0206. 3.8: the red team (162 attacks, 0 successful) found one classifier miss → the user chose to add a defence (the sender gate) and keep the check strict.

**Merged (all squash, green CI, branch deleted):**
| PR | What |
|---|---|
| #46 | Learning pass topic 3 (`docs/learn/pass/03_auth.md`), Doubts 51–53, "illustrative story" banners on lessons 01/03/04/05/05c |
| #47, #48 | 3.1a mailbox: FakeMailbox (corpus emails), `POST /webhooks/gmail` (Pub/Sub OIDC), MailboxSync / EmailIngest / MailSubscriptionRenew, migration 0011; BUILD_LOG #036 |
| #49, #50 | 3.2 classifier `classify_email@v1` (Haiku, quarantined) + 40 generated emails (110 total) + `evals/email_classify` (109/110, disputes 17/17); migration 0012; #037 |
| #51, #52 | 3.1b real Gmail connector (`make gmail-connect` / `gmail-disconnect`, reauth task, no backfill) + **live proof** (real email → push → stored → classified dispute 0.97); runbook `docs/runbooks/gmail.md`; #038 |
| #53, #54 | 3.3 quarantined extractor `EmailFacts` + **grounding check** + agent view (`EmailFactsForAgents`); migration 0013; exam 3.3; #039 |
| #55, #56 | 3.4 hybrid search: bge-m3 (measured vs Qwen3; ADR-025), CPU-only torch in the optional `embed` group, gateway `embed` with recorded vectors, HNSW + FTS + RRF; migration 0014; #040 |
| #57, #58 | 3.5 PageIndex: own pypdf parser, section trees for 10 MSAs + 3 policies, `find_clause`; migration 0015; #041 |
| #59, #60 | 3.6 dispute agent: **own bounded tool loop (no LangGraph, ADR-026)**, 5 read-only tools, evidence + citations checked in code, DisputeTriage; migration 0016; `evals/disputes` 28/28; Doubt 56 (scale at 100k disputes); #042 |
| #61, #62 | 3.7 approvals + CreditNoteSaga (ERP ref = dispute no., never auto-reverse, template reply EN/AR, send last with allowlist + caps), dispute + outbound-message API; migration 0017; exam 3.7; #043 |
| #63–#66 | 3.7b settings tab (limits, dual approval, email caps, bank accounts) + **strict dual approval (default on)** + Approve-button states (`approve_view`); migrations 0018–0019; live walkthrough; Doubts 57–59; #044 |
| #67 | Session wind-up (this hand-off, pinned 9–12, START_HERE RAM rule) |
| #68, #69 | 3.8 red team: promptfoo 0.125.1 offline as generator (+ own generator for 2 cloud-only types + 12 corpus emails = 162 attacks, 75 Arabic), our harness as judge (code checks + 8 canaries) in CI replay → **0 / 162**; refusals now recorded/replayed; **sender gate** (ADR-008 layer 1b: action-class emails only from known contacts, else needs_review + task) after rt-027; ADR-027; #045 |
| #70 | Wind-up hand-off updated with 3.8 |
| #71, #72 | 3.9 dispute detail page (facts, recommendation, clickable citations → evidence, approve/modify/reject, reply maker-checker), "Needs a person" inbox, audited plain-text "Original email (untrusted)" view; migration 0020; `make demo-disputes` / `make demo-saga`; **live walkthrough** (Al Noor D-2026-0010 → credit RINV/2026/00001 → reply sent); #046 |
| #73 | 3.10 Demo 3 live tooling: `make demo-live` / `demo-contact` / `demo-cost`, send-only mailboxes (`"inbound": false`), `LOCAL_EMBEDDINGS=false`, `prune_schedules`, "Edited by" badge, the Gmail-push-to-sent-reply chain test + trace propagation unit test; **fix: a future `Date` header is clamped to the read time** (found by the chain test in CI) |
| #74 (docs) | 3.10 docs: live rehearsal (DEMO_M3 "Rehearsal", `docs/proofs/3.10/`), the first article `docs/case-study/01_prompt_injection_resistant_ar_agent.md`, proof tracker (Demo 3 live, Date header, rows 10/30/31), competition docs 04/05/07, runbook Cloud Shell, INTERVIEW_PREP, Doubts 60–62; #047 |
| #75 | 4.0 Salesforce connector (ECA + client credentials, read-only integration user), CrmSync (incremental, batch + cursor), sales holds (AED 100,000 / 90 days as tenant settings; task + Release; Invoices badge), `make sf-seed` (admin, PKCE), fake org `fake://corpus`, runbook, exam 4.0; migration 0021. CI caught `to_jsonb` on an untyped parameter (17 DB tests) and a test without the stored currency config |
| #76 | 4.0 fix found live: a single-currency org's currency is declared at connect (`CURRENCY=AED`, `currency_source=declared`) |
| #77 (docs) | 4.0 docs: live proof on the real Salesforce org (`docs/proofs/4.0/`), runbook corrections, ADR-021 live corrections, proof tracker, INTERVIEW_PREP, Doubts 63–66; #048 |

**Spend this session:** live LLM calls ≈ **$2.40** (3.2 $0.007 · 3.1b $0.0003 · 3.3 $0.018 · 3.5 $0.042 · 3.6 $1.16 · 3.8 ≈ $1.00 · 3.9 $0.144 · **3.10 rehearsal $0.0206** · 3.4/3.7/3.7b $0). **4.0 $0** (no LLM calls; Salesforce DE is free). Google Cloud $0 (US$50 card hold, pinned 9). AWS $0.

**How we work now (the user's choices):**
- Plan + values **with references** → user OK → build. Phases are built by a **helper agent from a written spec** (it can't push/merge); the main session reviews, pushes, runs CI, merges, writes the docs PR (BUILD_LOG, proof tracker, INTERVIEW_PREP, CHECKPOINT, progress; DOUBTS for every question).
- **RAM:** report it in one line, never stop or suggest a PC restart (the user: free RAM rises when work starts).
- **Integration tests often can't run on the laptop: CI is the integration test of record.** Lessons that broke CI and are now in every agent brief: activities that read activity context run under `ActivityEnvironment`; never hard-code corpus sizes; every model call an integration test makes needs a recording; optional imports (torch, sentence_transformers, huggingface_hub) need the mypy override; our own rate limit can stall a bulk test (pass a wide `fetch_rule`); every API model needs a unique class name (guard test `test_schema_names_are_unique_and_short`); run `make openapi` after API changes.
- **`gh pr create/merge` often fails with GraphQL errors:** use the REST API: `gh api repos/mohamedsahadm786/cashflow-copilot-platform/pulls -f title=… -f head=… -f base=main -f body=…` and `gh api -X PUT …/pulls/N/merge -f merge_method=squash`; a 502 can still merge (check `…/pulls/N --jq .merged`).
- The UI walkthrough pattern: the main session starts Docker + `make up-lite` + `make demo`; the user runs `make api` and `make web` in two PowerShell windows; one step per reply with screenshots.

**Run things (laptop):**
- Red team: `make redteam-generate OUT=attacks_v2.json NODE_DIR=<portable Node 22.23.4>` (promptfoo needs Node ≥ 22.22; the laptop has 22.19; the portable Node in the session scratchpad may be cleared: re-download from nodejs.org and check the SHA-256), then `make redteam-record` (live, AI credit). Re-generate monthly or on any prompt/model change.
- `make embed-install` installs the optional CPU torch group (needed only to record new vectors or run live embeddings; ~0.5 GB in `.venv`).
- `make eval` needs Postgres up and migrated (since 3.4); `make index-documents TENANT=…`, `make embed-backfill TENANT=…`, `make mail-sync TENANT=…`.
- Live Gmail: `docs/runbooks/gmail.md` (new cloudflared URL each session → `.env` `GMAIL_PUSH_AUDIENCE` + edit the subscription). After `make demo`, the demo's fake mailbox exists next to the real one: don't run `make schedules` with live LLM before disabling it.
- 3.7b demo: `docs/demo/WALKTHROUGH_3.7b.md` (payment AED 89,950 Al Noor; dual approval 20,000; omar → sara).
- **Salesforce (4.0), runbook `docs/runbooks/salesforce.md`:** Developer Edition org, My Domain `orgfarm-98b842f4f9-dev-ed.develop.my.salesforce.com`; integration user `cashflow.integration@rimalcrest-demo.dev` (Salesforce Integration licence, API only, permission set `Cashflow_CRM_Read`); apps **Cashflow Sync** (client credentials, Run As = the integration user) and **Cashflow Seed** (auth code + PKCE, no secret); keys in `.env` `SF_CLIENT_ID` / `SF_CLIENT_SECRET` / `SF_SEED_CLIENT_ID`. Connect with **`CURRENCY=AED`** (single-currency org). **Re-seed before every demo** (`make sf-seed DOMAIN=… YES=1`): the dates drift, and the cases stay right only 63 days after a seed (last seed 30 Nov). Log in every 30 days (pinned 15).
- 3.9 demo: `docs/demo/WALKTHROUGH_3.9.md`: `make up-lite` → `make demo p=…` → `make demo-disputes` (17 disputes from the 110 emails, replayed agent runs, $0; `r=1` re-records live) → browser → `make demo-saga` after each approval (it runs the saga steps in one process, no workers). Users: priya / noura (analysts), omar / sara (controllers), admin; password `Demo-Rimalcrest-2026`.

**Decisions this session (ADRs):** ADR-025 bge-m3 (gte to re-measure after ~8 Dec when transformers 5.23 is 14 days old); ADR-026 own tool loop, no LangGraph (Temporal is the state machine; 4 checkpoint-layer CVEs); ADR-027 promptfoo offline as attack generator, our harness as judge (OpenAI agreed to acquire promptfoo, Mar 2026; MIT); ADR-008 layers 1b (sender gate) and 2b (grounding check); strict dual approval default ON; **rule kept: never narrow a test after it fails — fix the defence (rt-027)**.

**Open findings (pick up in the phase named):**
- **Forged From addresses** of real contacts pass the sender gate (corpus emails 213, 219; the classifier caught them): add SPF / DKIM / DMARC checks (Gmail `Authentication-Results`) before real customer mailboxes (M4).
- ~~3.9 polish: "edited by …" as a visible badge~~ → done in #73 (amber "Edited by <name>" badge, seen live).
- **From the 3.10 live rehearsal (BUILD_LOG #047):**
  - Emails rescued from Gmail Spam ("not spam" = `labelAdded` INBOX) are **never ingested** (MailboxSync lists only `messageAdded`): handle `labelAdded` INBOX (M4).
  - **Arabic displayed reversed** in the untrusted plain-text view (subject and body): render Arabic correctly while still marking hidden bidi / zero-width characters.
  - Skipped embeddings (`LOCAL_EMBEDDINGS=false`) show as `provider_error` rows in `make demo-cost` and red error spans in Jaeger: label them as skipped.
  - The presenter's real address is visible on screen (checked facts From / Reply to, Needs a person): dedicated demo Gmail for the video (pinned 13).
  - The contact **name** shows in the reply greeting: register the demo contact with a plain name.
  - **Classifier false positive:** a genuine short-delivery claim carrying an injection was sorted as spam (safe, held for a person): measure on more such mixed emails.
  - The Pub/Sub console Edit form didn't change the endpoint: use Cloud Shell (runbook §2, done).
- **From the 4.0 live run (BUILD_LOG #048):**
  - The "Sales hold" badge also shows on **Paid** invoices: show it on open invoices only (4.1).
  - The hold task names the **org admin** as the account owner (a DE org has one licensed user, so the admin owns every account): fine for the demo; say it.
  - `make sf-seed`'s currency warning says "unknown, not AED" for a single-currency org: point it to `CURRENCY=AED` instead.
  - CRM copies (accounts, contacts, deals) are **kept after disconnect**: retention undecided (from #75).
  - The DE org must be logged into every 30 days (pinned 15).
- `find_similar_cases` runs **FTS-only** (3.6): restore vectors (flip `SIMILAR_CASES_MODE`, re-record with ≥ 4 GB free).
- `delivered_on` never filled (no delivery dates in the ERP seed): the agent asks for the delivery note.
- Live Odoo `create_credit_note` not run (odoo-marked contract tests); real Gmail **send** needs `gmail.send` (M4); ASP MLS feed (4.3).
- Notify controllers on step-1 approvals; continue-as-new for sagas that wait months; OpenAI adapter has no tool turn.
- Policy conflict in the demo data: SOP gives analysts 10,000, the tenant limit is 5,000 (the configured limit wins).
- Spam-classified emails must stay visible to a person (3.9); the classifier's one live miss was a real customer query → spam.
- No cross-tab refresh lock in `frontend/src/api/client.ts` (two tabs refreshing at once log the user out).
- A bank-account delete and a concurrent ingest of the same IBAN aren't serialised.
- Stale `ErpSync` schedule after `make demo` (prune in schedules work).

**Learning pass:** paused after topic 3 (the user: "we can learn things in detail in the next phase"). Lesson `docs/learn/pass/03_auth.md`. Topics left: the 20-topic map (CHECKPOINT history / progress) minus 3, 16, 17, 19.

**Next session starts with:** RAM (one line) → push + merge the 4.0 docs PR (#77) → **plan 4.1 CollectionCase** (expand the M4 outline in BUILD_GUIDE if not done; honour `is_on_sales_hold()`; fold in the 4.0 findings and SPF/DKIM/DMARC, `labelAdded`, `gmail.send`). Show the plan first. Competition: be ready by 4 Dec (portal opens), deadline 4 Jan: pinned 1.

## Open threads (things half-done or promised)
- **Stale Temporal schedules after `make demo`** (found in the 2.5 live proof): an `ErpSync` schedule still points to a connection the re-seed deleted and fails every run. Fix with the 3.x schedules work (prune schedules whose connection is gone, or reset them in `make demo`).
- **Redis has no spans yet** (2.5); add with the M4 observability stack.
- **Create AI Agents Championship (Dubai)**: **user already registered**; entering Cashflow Copilot in **Best Business AI Agent**; M3 = the competition prototype. Waiting on the user for the official guidelines (deadline, deck/video rules). Check IP terms + employment contract first. Notes: docs/competition/
- The user reads lessons 06–12 in parallel with building (optional; can be folded into each phase).
- Before the employer GPU server is used (phase 8.2a): get a written "yes" from the employer.
- Track B1 (controller interview script) hasn't started.
- Disk: two small anonymous Docker volumes (~150 MB) left by the one-off `docker compose run` Odoo setup; harmless. The user can remove them with `docker volume prune` (it only removes volumes no container uses; the named `cashflow_*` volumes are in use by stopped containers and are kept).
