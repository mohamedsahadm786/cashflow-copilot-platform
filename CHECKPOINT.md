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
> 5. **Demo video:** separate milestone videos are dropped (D5); the competition video (≤ 2 min, webcam overlay) is recorded 22–28 Dec. Its scenes come from `docs/demo/DEMO_M1.md` + `DEMO_M2.md` + `DEMO_M3.md` + Demo 4 (`docs/demo/WALKTHROUGH_4.1/4.3/4.4/4.6.md`, rehearsed live 2 Dec) (Demo 3 and Demo 4 cuts in `docs/competition/04_DEMO_VIDEO_SCRIPT.md`).
> 6. **Exams (whenever you like):** `docs/learn/exams/README.md`. Ready: 1.2, 1.3, 1.4a, 1.4b, 1.5, 1.6, 1.7, 1.8, 2.1, 2.2, 2.3, 2.3b, 2.3c, 2.4a, 2.4b, 2.5, 2.6, 2.7, **3.3 (grounding), 3.7 (credit-note saga), 4.0 (sales hold), 4.1 (collection case), 4.3 (e-invoice webhook), 4.4 (MCP OAuth), 4.6 (dashboard metrics)**. None taken yet.
> 7. **OpenAI credit:** the key works but the account has $0 (`insufficient_quota`, 18 Nov). Add $5–10 at platform.openai.com → Billing before an OpenAI record run. **Anthropic credit exhausted** (1 Dec: HTTP 400 "credit balance is too low"; ≈ $5.30 used since the start): top up at the Anthropic Console → Billing when wanted, or keep `LLM_GLOBAL_PRIMARY=openrouter` for recordings and demos (the **OpenRouter key is in `.env`**, ADR-031; only the collections recorder honours the switch so far).
> 8. **Live SSO proof (2.7, ⏳ pending):** the personal Microsoft account (gmail-based, `live.com`) has **no Entra directory** (AADSTS16000), and starting the Azure free trial now would start its 30-day credit clock before the December cloud demo. Waits for the **next Azure account (~8 Dec 2026)**. Then, click by click: Entra → App registrations → New (multitenant; Web redirect `http://localhost:5173/api/v1/auth/sso/callback`) → client secret (the user pastes id + secret into `.env`: `OIDC_ENTRA_CLIENT_ID`, `OIDC_ENTRA_CLIENT_SECRET`) → one test user → `make sso-config TENANT=rimalcrest PROVIDER=entra DIRECTORY=<directory id> DOMAINS=<x>.onmicrosoft.com` → `make invite TENANT=rimalcrest EMAIL=<test user> ROLE=analyst` → sign in → screenshots `docs/proofs/2.7/` → proof tracker row ⏳ → ✅.
> 9. **Google card hold:** Google placed a US$50 authorisation on the user's card on 26 Nov (Pub/Sub billing, free trial). If the bank hasn't released it by **~6 Dec**, contact Google Cloud billing support (Billing → Support).
> 10. **Gmail test inbox:** connected 29 Nov for Demo 3, then the DB was re-seeded (connection gone); in Testing mode an authorisation lasts ~7 days; the system then opens a `mailbox_reauth_required` task. Fix: `make gmail-connect TENANT=rimalcrest MAILBOX=<test address> TOPIC=projects/cashflow-copilot-demo/topics/gmail-push` (runbook `docs/runbooks/gmail.md`; each live session needs a new cloudflared URL in `.env` + the Pub/Sub subscription).
> 11. **AWS:** the 2nd account is active (**$200 credit** as of 2 Dec, Free plan since 26 Nov, ends ~late May 2027). Still to do (user: later): root MFA, a $1 budget (also earns credit), check the Credits page (plan + expiry); ask AWS support to **close the 1st account** (auto-closed at phone verification, case open). No resources before M6.
> 12. **Open product ideas from the 3.7b walkthrough (not built):** per-person approval limits or a CFO / finance-director role (today above every limit → ERP task); a limit change confirmed by a second admin.
> 13. **Video: create a dedicated demo Gmail** (no personal address on screen: the 3.10 rehearsal showed the presenter's real address in the checked facts and Needs a person) and register it with a plain contact name (`docs/demo/DEMO_M3.md` "Before recording the video"). The 2 Dec Demo 4 run showed it again: the AR contact "Maryam Haddad" carries the presenter's real address, visible as the reminder's recipient: re-register her with the demo Gmail before recording.
> 14. ~~Tags `m3-done`, `m4-done`~~ done.
> 16. **Mentor session booked: 28 Dec 2026, 9:00 am, Google Meet, 30 min, Moeen Ahmad (Pay10 UAE).** Agenda + 5 questions: `docs/competition/08_SUBMISSION_PLAN.md` §7. The Meet link is in the booking confirmation / the user's calendar (not in this public repo). Apply the feedback to the deck before submitting.
> 15. **Salesforce Developer Edition org: log in as the admin at least every 30 days** (next by **~30 Dec 2026**). An unused DE org is flagged inactive and then deleted (runbook `docs/runbooks/salesforce.md` §1.4); API calls by the integration user don't count as logins.

## Now

| | |
|---|---|
| **Stage** | Building (started 10 Nov 2026). |
| **Current milestone** | **M6 🔄**. 6.1–6.5 ✅ · **6.6 + 6.6c + 6.6d ✅ live on EKS (19 Dec: the full A-to-Z with a new company, real Odoo, real Salesforce, real Gmail, Claude.ai)**. M1–M5 ✅. Deadline 4 Jan 2027 23:59 GST; mentor booked 28 Dec 9:00 (pinned 16) |
| **Current phase** | **Competition entry SUBMITTED on 1 Jan 2027, 20:44 GST.** Results on 29 January. Now: keep the judges' link alive until then |
| **Last finished step** | 1 Jan 2027: the entry was submitted on the portal (video 5:54 with English captions, deck as PDF without video, technical document, live link + login). The portal shows "Your AI agent submission is in!" |
| **Next step** | The small judge server: deploy the app on it, same company and same login, test every feature, point https://mohamedsahadm786.github.io/cashflow-copilot-demo to it → then ask the user before the big setup is destroyed |
| **Waiting on** | The user: a yes to start the small server (it costs money), later a yes to destroy the big setup |
| **Last updated** | 1 Jan 2027, 20:50. **AWS demo env is RUNNING and is the judges' link** (up run 52949328099, about USD 12.50 a day; the AWS credit does not last to 29 January at that rate): do NOT destroy it before the small server works. Keep the controller's password unchanged until 29 January. Gmail's test-mode connection ends after 7 days: reconnect the mailbox by 7 Jan. Repo PUBLIC |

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
| **M4** | 4.0 ✅ · 4.1 ✅ · 4.2 ✅ (designed labels; spot check ⬜) · 4.3 ✅ · 4.4 ✅ · 4.5 → 6.6b (ADR-032) · 4.6 ✅ · 4.7 ✅ (Demo 4 live, 2 Dec) |
| **M5** | 5.1 ✅ · 5.2 ✅ (#90, live 11/11) · 5.3 ✅ (#91, live 25/25) · 5.4 ✅ (#92) · 5.5 ✅ (#92, chaos drill 19/19, incident-001) — tag `m5-done` |
| **M6** | 6.1 ✅ (#94) · 6.2a ✅ (#96, #97) · 6.2b ✅ (#99) · 6.3 ✅ (#101) · 6.4 ✅ (#103) · 6.5 ✅ (#105, #107–#110; live 16 Dec) · 6.6 ✅ (#112–#120; live 17 Dec) · 6.6c ✅ (#122; live 19 Dec ✅) · 6.6d ✅ (#125; live 19 Dec ✅) · 6.6e ⬜ (fix list) · 6.6b ⬜ · 6.7 ⬜ · 6.8 ⬜ · 6.9 ⬜ |
| **M7** | 7.1 ⬜ · 7.2 ⬜ · 7.3 ⬜ · 7.4 ⬜ · 7.5 ⬜ · 7.6 ⬜ |
| **M8** | 8.1 ⬜ · 8.2a ⬜ · 8.2b ⬜ · 8.3 ⬜ · 8.4 ⬜ · 8.5 ⬜ |
| **M9** | 9.1 ⬜ · 9.2 ⬜ · 9.3 ⬜ · 9.4 ⬜ · 9.5 ⬜ |

## Session hand-off (1 Jan 2027, evening): the entry is SUBMITTED — READ THIS FIRST

Submitted 1 Jan 2027, 20:44 GST; results 29 Jan. Full hand-off: `docs/competition/submission/08_HANDOFF_AFTER_SUBMIT.md` (local, gitignored). The entry word for word: `docs/competition/13_SUBMITTED_ENTRY.md` (frozen).
1. **Keep the judges' link alive to 29 Jan:** the address https://mohamedsahadm786.github.io/cashflow-copilot-demo never changes; the demo controller's password stays as it is; the company mailbox is reconnected by 7 Jan.
2. **Next: the small judge server** (after the user's yes): the Terraform only makes an empty k3s box; HTTPS without a domain, 8 GB of memory and moving the data are open. The big setup costs about USD 12.50 a day: destroy it only after the small one works and the user says yes.
3. **Then: prepare the face-to-face round** from file 13.
4. Product gaps to build later: an approved "ask for evidence" sends no e-mail; the file picker looks like text; no reminder scan right after a new company's first sync; a reminder through Gmail not shown live.
5. Branch `docs/submission` has no PR yet; PRs #164 and #165 are red (the pypdf decision).

## Session hand-off (1 Jan 2027, day): videos (older)

Read `docs/competition/submission/06_DEMO_VIDEO_HANDOFF.md` (local, gitignored): the files, the cut list with times, the editing rules, what must never be shown, AWS and the judges' link.
- Done: pitch video, deck (rebuilt to proven claims, independently fact-checked), portal answers, spoken script, all demo recordings.
- Submitted on 1 Jan, 20:44. Left: the small judge server, then AWS `down`.
- Raw recordings contain a password and private inboxes: never upload or commit them.

## Session hand-off (31 Dec 2026): the competition submission (older)

**Only one job now: submit before 4 Jan 2027, 23:59 GST.** Read `docs/competition/submission/00_START_HERE.md` first (a local folder, gitignored: this repo is public). It holds the state, the user's rules, the claims sheet, the three portal videos second by second, the terms and the full research.
- Done: the real portal form (17 text fields), answers inside the word limits, deck v2 (14 slides), video script, competitor and demand research. **The user wants the plan and the evidence agreed before the deck is changed again.**
- One MP4: 4-minute pitch + 2-minute demo. Prototype link optional, to 29 Jan. Deck in PowerPoint format.
- Open: PR #165 (pypdf 7.2.0) is red (stale contract recordings): the user decides waiver or upgrade. PR #164 is red only for the same scan. Branch `docs/submission` is pushed without a PR.

## Session hand-off (22 Dec 2026, day, autonomous): fix list part 3

**Status (updated after each item; BUILD_LOG #077):**
| Item | PR | State |
|---|---|---|
| Mentor booked | docs | ✅ 28 Dec 9:00 GST, Moeen Ahmad (Pay10 UAE); prep pack `docs/competition/09_MENTOR_PREP.md` (rehearse the intro on 27 Dec; decide then whether to run `up` for a live demo, ≈ $2–3) |
| P1-11 credit ≠ payment | #158 | ✅ merged (CI green first run; $0) |
| P2-17 own invoice numbering | #159 | ✅ merged (evals re-recorded $0.413: extract all targets, disputes 27/28, red team 0/162; waivers removed in the docs PR) |
| P2-18 company e-mail as contact + held e-mails re-checked | #162 | ✅ merged; **user decided: no manual Release button** (release under row locks at the end of every ERP sync → `EmailIngest` re-run; ERP contacts only, ≤ 30 days); adding: incremental Odoo sync sees a child contact created on its own. No manual "Release" button (a security choice left to the user) |
| P3-25 EKS metrics-server add-on | #160 | ✅ merged; read-only `plan` from main: metrics-server v0.9.2-eksbuild.1 will be created ($0). Live proof at the next `up` |
| P3-17b cost-check after `down` | #161 | ✅ merged (NAT gateway / VPC endpoint / SG rule / instance by their own state). Live proof at the next `down` |
| ADR-042..045 | docs | marked Accepted with their live dates |

**Notes:** the email_extract recorder ignored `LLM_GLOBAL_PRIMARY` (went to Anthropic, $0, nothing recorded) → fixed in #159; a red-team record run can miss a call (provider hiccup) → run `record` a second time (it records only what is missing) and check the gate replays everything. The gate waivers added in #159 (prompt v1→v2, red-team cost/case +14.5%) are removed in this docs PR after the merge (rewrite baselines on main with `make eval w=1`).

## Session hand-off (21–22 Dec 2026): the live session with a second company

**In one line:** everything built on 20–21 Dec works live on EKS (MFA, a new company with its own Odoo books, document upload cited by the agent, credit note + Gmail reply, Claude.ai naming the company); the session found the next fix list below. BUILD_LOG #076.

**Next fix list (build in this order, one PR each):**
- **P1-11** MCP + UI: a credit note is not a payment. `find_invoice` / `customer_overview` show `credited` (with the credit-note number) apart from `paid`; Claude said "partially paid, AED 264 settled".
- **P2-17** Each company's own invoice numbering: the pattern is per tenant (default from the ERP's real numbers, e.g. Odoo `INV/2026/00001`); `INVOICE_REF_PATTERN` in `llm/schemas.py` and the matcher stop hard-coding `INV-\d{4}-\d{4}`; re-record the affected evals.
- **P2-18** (a) the customer's own e-mail on the Odoo company record counts as a contact (with the sender gate unchanged otherwise); (b) an e-mail held as "unknown sender" is re-checked when a contact sync adds that address (or a "Release" button on the task).
- **P3-25** EKS metrics: install the metrics-server add-on (Terraform `aws_eks_addon`) so the HPAs report and Argo CD's wait passes (the 21 Dec `up` "failed" only on this).
- **P3-17b** cost-check right after `down` still lists just-deleted EC2-side items (NAT gateway in state `deleted`, security-group rules, a VPC endpoint) as "past its expires tag" at $0.00: EC2 `describe-tags` answers for deleted resources for ~1 h. Check the item's own state (describe-nat-gateways / describe-vpc-endpoints / describe-security-group-rules) instead of tags only. 22 Dec run 50897653029: nothing billable of ours, burn ≈ $12.96/month (bootstrap + the user's old projects' disks).
- **Live still to do:** AI payment reminder sent by Gmail (create an overdue invoice in `company2`, run the reminder), then **the 2-min video**.
- **Before selling (not for the competition):** P3-21 domain → **P3-23** Google OAuth verification + yearly CASA (restricted Gmail scopes) and, meanwhile, the Workspace "Trusted app" path for B2B customers; **P3-24** Microsoft 365 / Outlook mailbox; P3-22b SSO live test.

**How this session ran (copy):** release (`ci.yml only=release`) → `scripts/supply_chain.py eks-values` after `gh run download` into an EMPTY `var/supply-chain` (the `.sh` needs `python3`, absent on Windows) → digests PR → `up` (6 h, `api_cidr` = the user's IP) → Google: 2 redirect URIs + Pub/Sub push → `/platform` set-up + MFA → sender → create company → invite → Odoo `company2` (`/web/login?db=company2`, admin, Secrets Manager `cashflow/demo/odoo-admin`) → API key → Settings → Connections → Odoo database `company2` → customer **+ a child contact** + invoice numbered `INV-2026-0001` → Sync → Documents (corpus MSA + 3 policies) → Mailbox (the Gmail must be a **test user** of the GCP app) → dispute e-mail → **controller** approves money → reply → Claude.ai connector. E-mail roles: #1 vendor sender, #2 staff + company admin + AR inbox, #3 the customer.

## Session hand-off (19 Dec 2026): the full live A-to-Z — READ THIS FIRST

**In one line:** every customer-facing flow now works live on EKS with real systems; the user's test produced the fix list below; next = build P1 + P2, one final live session, the video, the mentor, submit.

**Fix list from the 19 Dec live A-to-Z (build next, in this order):**
- **Status 21 Dec (BUILD_LOG #075):** done P1-01…P1-09, P2-11…P2-16 incl. P2-11b, P3-17…P3-20; review P3-22a #150; P1-10 skipped (user); open P3-21, P3-22b.
- **P1 (customer-visible, before the video):** ~~(1) Disputes list stuck on "Loading…"~~ ✅ #130; ~~(2) sign-in + reset pages pre-filled `rimalcrest`~~ ✅ #132 (empty; nothing remembered); (3) SSO buttons: **decided no change** (hiding needs a public lookup that reveals company codes); ~~(4) Mailbox form: hide the Pub/Sub topic~~ ✅ #133; ~~(5) in-app "how to get these values"~~ ✅ #134; ~~(6) secret fields: stop browser auto-fill~~ ✅ #134; ~~(7) hide actions a role can't use~~ ✅ #135 (/me returns permissions); ~~(8) trim pasted tokens/keys~~ ✅ #136; (9) MCP tools return the company name; (10) Salesforce org owner name on sales-hold tasks = the presenter's real name → rename the org user (data).
- **P2 (product):** (11) Settings → Documents: upload each customer's MSA + company policies → section index (3.5 pipeline) → the agent cites clauses (Desert Falcon had none: "clause search returned nothing"); (12) past-dispute embeddings built automatically for a new company (today `make embed-backfill`); (13) similar-cases search filters by customer inside the query (today a post-filter after top-k: can crowd out); (14) Gmail: process messages moved from Spam to Inbox (label-added history), the first dispute e-mail was never read; (15) each company its own Odoo database on the demo cloud (the Odoo role has no CREATEDB); (16) the match reason should notice reference typos (`0O76`).
- **P3 (platform/CI/infra):** (17) cost-check verifies tagged items still exist (stale tag-index records); ~~(18) k3d CI memory check~~ ✅ #131 (one api pod in the Kafka profile); (19) Helm "Temporal not ready at 3 s" CI flake; (20) worker-agents restart exceeds its progress deadline (slow graceful shutdown); (21) buy the domain (fixed URL: no per-session Google steps; SES); (22) staff MFA; SSO live test needs a Microsoft Entra directory.
- **Tests still to do live:** ChatGPT connector; AI payment reminder sent by Gmail; SSO sign-in.

**How the live session ran (copy for the next one):** `up` ≈ 25 min Terraform + Argo CD (with #127/#128 a first-install hiccup self-heals) → app `https://<id>.cloudfront.net`, Odoo `https://<id2>.cloudfront.net/web/login`. Google per session: the `cashflow-cloud` Web client gets **two** redirect URIs (`<app>/api/v1/connections/gmail/callback`, `<app>/api/v1/platform/mailbox/callback`) + `gcloud pubsub subscriptions modify-push-config gmail-push-to-webhook … U=<app>/webhooks/gmail`. Staff setup token: Secrets Manager `cashflow/demo/app-env` → `PLATFORM_BOOTSTRAP_TOKEN` (paste through Notepad). Odoo admin password: `cashflow/demo/odoo-admin` → `password`; a company's Odoo API key is made in Odoo (avatar → Preferences → Account Security → New API Key). Salesforce: My Domain + the External Client App's consumer key/secret (`.env` SF_CLIENT_ID / SF_CLIENT_SECRET). Gmail test users in the GCP project: the sender account and a second Gmail used as the AR inbox (both listed under Audience → Test users). Customer contacts come from the ERP (add in Odoo → Sync now). Roles: tenant_admin configures, controller/analyst handle money.

## Session hand-off (16–18 Dec 2026): 6.6 live on EKS

**In one line:** the app runs on EKS with real Odoo + Salesforce behind CloudFront; five cloud-only findings fixed overnight (#113–#118); the user's live A-to-Z passed tests 1–6 + MCP; Gmail tests and **customer onboarding (6.6c)** remain.

**How a session runs now (keep exactly):**
- `gh workflow run aws-apply.yml --ref main -f action=up -f env=demo -f confirm=yes-i-accept-charges -f hours=N -f api_cidr=<ip>/32` → the user approves → ≈ 40 min Terraform + ≈ 35 min Argo CD (waves 0–7) + seed. Then `resync` (a fresh Argo sync of anything failed + the wait, auto-repairs the LB controller webhook CA), `diagnose` (read-only cluster evidence), `secrets` (rewrite the app's secrets AND reload them into the running pods), `down` (`confirm=yes-destroy`), `cost-check`.
- New images: `gh workflow run ci.yml --ref main -f only=release` → `scripts/release_digests.sh <run>` (or `backend/.venv/Scripts/python.exe scripts/supply_chain.py eks-values` after `gh run download <run> --name release --dir var/supply-chain` into an EMPTY folder) → a small PR with the digests (`deploy/argocd/envs/eks-demo/cashflow.yaml`). A migration is in the image: a new migration needs a new release before the cloud sees it.
- Sign-in: `omar@`/`priya@`/`admin@rimalcrest-distribution.example.com`, password = Secrets Manager `cashflow/demo/demo` key `DEMO_PASSWORD`; Odoo `admin` / `cashflow/demo/odoo-admin` key `password` at the Odoo CloudFront URL (`/web/login`). Both URLs are new each session.
- The AI demo file is `docs/demo/statement_2026-11-12_ai.mt940` (not in corpus/).
- Gmail on the cloud needs the **Web application** OAuth client `cashflow-cloud` (created 17 Dec; `.env` GMAIL_WEB_OAUTH_*; copied to GitHub by `scripts/set_aws_env_secrets.py`), `gmail.send` on the consent screen (done), and per session: its redirect URI `<app>/api/v1/connections/gmail/callback` + the push subscription (`gcloud pubsub subscriptions modify-push-config gmail-push-to-webhook --project=cashflow-copilot-demo --push-endpoint=$U --push-auth-service-account=gmail-push-signer@cashflow-copilot-demo.iam.gserviceaccount.com --push-auth-token-audience=$U`, U=`<app>/webhooks/gmail`).
- Laptop: an old Compose volume still has the BYPASSRLS lookup role → re-run `deploy/compose/postgres/create-lookup-role.sh` as the superuser before `make test-int` locally (#115).

**Lessons 21 Dec (add to every helper brief):** `.env` has `LLM_GLOBAL_PRIMARY=` empty: put `LLM_GLOBAL_PRIMARY=openrouter` on every record command (a $0 recording = it went to Anthropic and failed); a change to what the dispute agent sees must be re-recorded in **all three** suites that replay it (disputes eval, red team, `test_mailbox` full sync: `CASHFLOW_TEST_RECORD_LLM=1`); a metric that falls after a design change → change the design, never the target; check GitHub's REST `mergeable` before merging a PR whose base moved.

**Lessons (add to every helper brief):** RDS master isn't superuser (never name SUPERUSER/BYPASSRLS; lookups via `lookup_definer` policies); a chart that makes certificates at render time drifts under Argo CD; Alembic needs the sync driver; a wait must end inside the role session; a failed hook needs a new sync operation; pods read env at start; check which tools each workflow path installs; don't state demo values (limits, file paths) without reading them.

## Session hand-off (15–16 Dec 2026): 6.5 live on AWS

**In one line:** the Terraform was fitted to the projects account (#107), the bootstrap applied from CloudShell, and the 145-resource demo env created from GitHub Actions after 7 fixes (#108–#110); verified healthy; destroy pending the user's approval.

**How AWS work runs now (keep exactly):**
- **No AWS keys anywhere.** Bootstrap changes: the user pastes in **AWS CloudShell** (console identity `assumed-role/AccountFullAccessRole`; its ARN has a path: `role/managed/AccountFullAccessRole`):
  `curl -fsSLO https://raw.githubusercontent.com/mohamedsahadm786/cashflow-copilot-platform/<REF>/scripts/cloudshell_bootstrap.sh && CONFIRM=yes-i-accept-charges REPO=mohamedsahadm786/cashflow-copilot-platform REF=<REF> SUB_PREFIX="repo:mohamedsahadm786@110733460/cashflow-copilot-platform@1451519263" bash cloudshell_bootstrap.sh` (asks for the budget e-mail; re-runs update in place from the S3 state).
- **Environments:** `gh workflow run aws-apply.yml --ref main -f action=plan|up|down|cost-check -f env=demo|judge [-f confirm=yes-i-accept-charges|yes-destroy] [-f hours=N] [-f api_cidr=<ip>/32]`; `up`/`down` wait for the user's **Approve** in the GitHub environment `aws-apply` (send the run link). The user's IP: `curl -s https://checkip.amazonaws.com`.
- **GitHub repo variables set:** AWS_REGION=eu-north-1, AWS_PLAN_ROLE_ARN / AWS_APPLY_ROLE_ARN / AWS_RELEASE_ROLE_ARN (`cashflow-ci-plan|apply|release`), EKS_ADMIN_ARNS (the managed/AccountFullAccessRole ARN). The repo uses GitHub's **immutable OIDC subject**.
- **CloudShell read-only checks:** always `export AWS_REGION=eu-north-1 AWS_DEFAULT_REGION=eu-north-1` first.
- Account: projects account, Free plan, eu-north-1 only, Free-plan EC2 types, no Identity Center; never click "Activate advanced features".

**Session end state (16 Dec, verified):** `down` → **Destroy complete! Resources: 146 destroyed**; then `cost-check` (read-only role) → **"Nothing of ours is billable that shouldn't be."** Kept on purpose: 2 KMS keys ($1/month each), the state bucket, 4 ECR repos. Other projects in the account (the credit pays these too): 5 stopped EC2 servers (decision-platform t3.small, supplier-risk / finsight / medibot m7i-flex.large, credit-risk t3.micro — $0 while stopped) and their EBS volumes (30 + 16 + 20 + 30 + 30 GB ≈ $10.53/month) + 4 S3 buckets (~$0). **Burn rate now ≈ $12.96/month.** The demo env ran ≈ 8 h across 4 `up` runs at ≈ $0.40/h → **session ≈ $3–4** (AWS billing shows the exact figure with a delay; credit was $90.38 that morning). Deleting the old projects' volumes would free ≈ $10.5/month for the judge demo (the user's decision).

**Open items for 6.6:** EKS public API allowlisted to the user's /32 (CI can't reach it — design the deploy path); app S3 via Pod Identity; AWS KMS adapter; pgvector 0.8.6 on RDS. Later: the Kafka erp-writer sometimes doesn't recover after a broker kill in CI (flaky helm-events (d), 16 Dec; passed on rerun).

**New lessons (add to every helper brief):** check GitHub's OIDC subject format (`gh api repos/<o>/<r>/actions/oidc/customization/sub`) before writing trust policies; IAM role ARNs may carry a path; AWS name limits (EventBridge 64); ephemeral resources run during plan (the plan role needs their calls); an EKS add-on must carry its own Pod Identity association (a separate one races it); after a failed add-on, look for orphan associations; `terraform fmt` changes spacing that a scripted text replace may depend on — re-read before replacing.

## Session hand-off (10–15 Dec 2026): 6.5 Terraform + the real AWS account

**In one line:** 6.4 merged (#103), docs (#104); 6.5 Terraform written and validated offline (#105, $0); the account is a projects account (Stockholm, $91, Free-plan types, no Identity Center) → re-targeting on `feat/m6-6.5b-account-fit`.

**AWS account facts (keep):** "Sign up for AWS (new)" projects account, Free plan; home Region **eu-north-1** fixed; usable: EC2, EKS, ECR, S3, EBS, RDS, ElastiCache, VPC, ELB, Route 53, KMS, Secrets Manager, ACM, CloudWatch, SSM, Budgets, CloudShell; **not**: Identity Center, Organizations/Control Tower (would upgrade to Paid and wipe credits — never), GuardDuty, Security Hub; EC2 types: t3/t4g micro/small, c7i-flex.large, m7i-flex.large; credit $91 on 15 Dec (+ up to $100 via Explore AWS); account closes when the credit hits $0 or after 6 months (~28 May 2027) unless upgraded; CloudShell sets AWS_REGION itself (export AWS_REGION and AWS_DEFAULT_REGION=eu-north-1). The user (not Claude) runs everything in the console/CloudShell; Claude never holds AWS credentials. The user will add credit after the submission.

**Lessons:** read the real account's limits before designing to a price list; state residency honestly (demo: synthetic data in Stockholm; UAE region for customers' own accounts).

## Session hand-off (8–10 Dec 2026): M6 6.3 + 6.4

**In one line:** 6.3 Argo CD (#101) after 6 CI rounds on one proof step (fixed by a one-job debug dispatch, #102); 6.4 supply chain (#103) with two upstream findings (Kyverno referrer fetch over HTTPS; registry:3 has no referrers API); Actions minutes ran out → repo made public. Spend $0.

**Debugging how-to:** `gh workflow run ci.yml --ref <branch> -f only=argocd-e1|supply-chain` runs one job (~25–30 min). A PR with no CI run may be **unmergeable** (conflict), not only a missed event. **Signing:** COSIGN_PRIVATE_KEY + COSIGN_PASSWORD are GitHub secrets (no local copy; rotation in `docs/runbooks/supply-chain.md`); public key `deploy/signing/cosign.pub`.

**New lessons (add to every helper brief):** never guess across long CI rounds — make the failing step print a timeline + the component's own logs, and debug one job; read a setting's parser, not its name (Argo CD's `…seconds` is a duration); probes must exit right after their verdict (Temporal's runtime can block shutdown); a policy that can't verify fails closed — fix the transport, never the policy; registries differ (registry:3.1.2 has no referrers API); budget CI minutes like cloud money.

## Session hand-off (5–6 Dec 2026): M6 6.2a Helm on k3d + the laptop live run

**In one line:** 6.2a plan (K8s 1.37, Helm 4.3.2, CNPG, Temporal chart 1.8.0) → helper → #96 green on the first CI run → the user set WSL to 5 GB → live run: 3 Windows setup bugs + 2 sign-in bugs found and fixed (#97) → retest clean. Spend $0.

**Laptop how-to (runbook `docs/runbooks/k3d.md`):** long builds run in the **user's own PowerShell window** (the low-memory reaper kills Claude's background jobs): `make k3d-images; if ($?) { make k3d-tls }; …`. Seed the demo tenant into the cluster DB through port-forwards (pg-rw → 15432, rustfs → 19000) with `cashflow.demo.seed` (a make target for this is still to write). Open https://cashflow.localhost:8443 (click through the warning). To swap one image: `docker build` → `k3d image import … --mode direct` → `kubectl rollout restart`.

**New lessons (add to every helper brief):** test like a user in a real browser after every deploy (F5 storms, two tabs); a security control that fires on normal behaviour is a bug; Windows-only paths (PowerShell → cmd builtins like `date`, tools not on PATH, Docker Desktop's `host.docker.internal`) need a live laptop run; retest after a fix (the first fix was real but not the cause).

## Session hand-off (4–5 Dec 2026): M6 6.1 production images

**In one line:** 6.1 planned with pinned versions (≥ 14 days, official sources) → helper built it from a written spec → PR #94 → the first CI run failed on a Trivy waiver (image scans report `/app/...`, fs scans `app/...`) → fixed and proved → green → merged (`832438c`). Spend $0.

**New lessons (add to every helper brief):** test a scanner waiver in the **same scan mode** CI uses; pin every action by full SHA (trivy-action tag hijack, CVE-2026-33634) and set trivy-action's `version` (its default is old); the old `nginxinc/nginx-unprivileged` name is frozen at 1.30.6, use `nginx/nginx-unprivileged`; `REPO_ROOT` from `__file__` breaks in a non-editable install (use `CASHFLOW_HOME`); the low-memory reaper may kill a background CI watcher: don't restart it, do one-off status checks.

## Session hand-off (2 Dec 2026, late): M5 built, proven live and tagged

**In one line:** 5.1 outbox review (1 gap fixed + guard tests) → 5.2 Kafka 4.3.2 + Debezium 3.7.1 outbox router (live 11/11; found: router dropped nulls, heartbeat didn't advance the slot) → 5.3 confluent-kafka consumers with inbox effectively-once, retries, DLQ + replay (live 25/25; found: CRC32 vs murmur2 partitioner mismatch) → 5.4 JSON Schemas + BACKWARD_TRANSITIVE check + upcasters → 5.5 chaos drill (ERP outage dead-lettered 5 good payments → breaker pause → 0; incident-001) → a flaky CI hang traced to the Temporal SDK's unbounded download → `m5-done`. PRs #90–#92 (+ this wind-up). Spend $0.

**New lessons (add to every helper brief):** query CI runs by `head_sha`, not by `branch=` (the branch filter returned nothing for a branch with a slash while runs existed — the "missed event" diagnosis for #92 was wrong; #81's may have been too); never cancel a CI run to merge faster (the safety check blocks it, rightly); a duplicate CI run is a free flakiness test; third-party SDK network calls may have no timeouts — pre-fetch with a bounded step and put a per-test timeout on integration suites; Kafka: our producers must use `murmur2_random` (Java's partitioner) and IPv4 on Windows; Debezium: `table.json.payload.null.behavior=optional_bytes`, heartbeat via `pg_logical_emit_message`, reset Connect offsets (KIP-875) after dropping a slot.

## Session hand-off (29 Nov – 2 Dec 2026): M3 finished, M4 built, proven and tagged

**In one line:** 3.10 (Demo 3 live with real Gmail, first article) → `m3-done`; 4.0 Salesforce (real DE org); 4.1/4.3/4.4/4.6 built as stacked PRs while the Anthropic credit was out; OpenRouter added (ADR-031); Demo 4 live in the user's browser → 7 findings fixed; 4.2 tone judge vs designed labels → the judge found a real product gap (final notices didn't name the next step) → reminder v2 → κ 0.92/0.96; 4.5 moved to 6.6b (ADR-032) → `m4-done`.

**PRs this session:** #73–#76 (3.10 tooling, Date-header fix, 4.0 + currency fix), #74/#77 (docs), #78–#84 (4.1, 4.3, 4.4, 4.6, checkpoint, OpenRouter, Demo 4 fixes), #85 (docs), #86 (4.2), #87 (M4 close), #88 (waivers removed), and this wind-up PR. All squash, green CI, branches deleted.

**Spend this session:** AI ≈ **$1.08** (3.10 demo $0.02 on Anthropic before the credit ran out; OpenRouter ≈ $1.05). Cloud $0. Salesforce DE $0. Anthropic and OpenAI accounts: $0 credit left.

**How we work (unchanged, confirmed again):** plan + values with references → user OK → a helper agent builds from a written spec (commits locally only) → main session reviews → PR via gh REST (`--input` JSON written by Python; PowerShell here-strings break `gh api -f body=`) → green CI → squash merge, delete branch → docs PR. One process at a time; RAM check first. Live demos with real AI and real workers; the user walks through UI click by click, one step per reply, screenshots by path. Never narrow a test or lower a target after a miss.

**New lessons this session (put them in every helper brief):**
- **Stacked PRs + squash merges conflict** after the first merge: merge main into the next branch, take the branch side, and **prove** the resolved tree equals the CI-tested tree (only docs may differ). Or avoid stacks when possible.
- **"No checks" ≠ green:** if a PR shows no run, GitHub missed the event → close/reopen the PR.
- **Never trust an outside date** (the Date header bug, 3.10); **bind JSONB with a typed parameter**, never `to_jsonb($n)` (4.0); **tests must use production configuration** (4.0).
- **A long helper can stall** (stream watchdog): tell helpers to commit after each coherent piece; resume with SendMessage, never redo paid calls.
- **Low-memory reaper** may kill background watchers: don't restart them automatically; ask.
- **Tool output for a model must name the meaning** ("next action: call the customer on 30 Nov"), not a bare date (Demo 4).
- **Start OAuth/consent walkthroughs signed out** (the login-return bug only shows then).
- **LLM-as-judge without human labels:** measure against designed labels and say so; a judge disagreeing with your own product can be a product finding (4.2).
- **Real systems beat docs:** Salesforce single-currency orgs have no `DefaultCurrencyIsoCode`; Gmail "not spam" is `labelAdded`, not a new message; Pub/Sub console may refuse an endpoint edit (use Cloud Shell `gcloud … modify-push-config`).

## Session hand-off (2 Dec 2026 evening, M4 close)

**In one line:** 4.2 measured the tone judge against designed labels (κ 0.60 / 0.64; the gap = v1 final notices never naming the next step) → the user approved `collection_reminder@v2` (+ template v2 + code check) → 4.1 eval re-recorded, judge re-measured on the 25 re-drafted items (κ 0.92 / 0.96, target met vs designed labels) → ADR-032 moved 4.5 to 6.6b → M4 closed. Commits on `feat/m4-close` (local, not pushed). Reports: `evals/reports/4.1_collections_v1_v2.md`, `evals/reports/4.2_tone_judge.md`. Spend $0.3245 (OpenRouter).

## Session hand-off (1–2 Dec 2026, M4: 4.1, 4.3, 4.4, 4.6, OpenRouter, Demo 4)

**In one line:** four phases built by helper agents from written specs (4.1 collections, 4.3 e-invoicing, 4.4 MCP + our OAuth AS, 4.6 dashboard), stacked as PRs, all green on 1 Dec; the **Anthropic credit ran out** → the user chose **OpenRouter** (ADR-031, pinned to Anthropic, global tier only) → the 4.1 eval recorded and gated → the five stacked PRs merged on 2 Dec → **Demo 4 live** in the user's browser → 7 findings fixed in #84 the same day.

**Merged (all squash, green CI, branch deleted):**
| PR | What |
|---|---|
| #78 | 4.1 CollectionCase (`a54ba67`): migration 0022, ADR-028, cadence +1/+15/+30 (final notice, controller) / +45 call, drafts by Sonnet with code checks → template fallback, pauses (dispute, sales hold, promise, no AR contact), Collections page + Reminders settings, `make collections-scan` / `collections-record`, `demo-contact ROLE=billing`, exam 4.1; BUILD_LOG #050 |
| #79 | 4.3 e-invoicing (`70de8fc`): PINT AE checks in code, Peppol MLS via Standard Webhooks from the ASP (tenant from the URL), mock ASP, RE → task + collections pause, AP ≠ paid; migration 0023, ADR-029, exam 4.3; #051 |
| #80 | 4.4 MCP (`4583782`): our API as the OAuth 2.1 AS (PKCE S256, audience-bound tokens, rotation + reuse revocation), consent screen, `make mcp` (127.0.0.1:8001), 5 read tools + `propose_reminder`; migration 0024, ADR-030, exam 4.4; #052 |
| #81 | 4.6 dashboard (`f127bb0`): DSO (CFI), aging (one function shared with MCP), auto-apply with counts, queue health; exam 4.6. CI needed a close/reopen (GitHub missed the event); #053 |
| #82 (docs) | Checkpoint 1 Dec (the stacked PRs, the credit blocker, merge order) |
| #83 | OpenRouter provider (`796d3c5`): ADR-031, `LLM_GLOBAL_PRIMARY`, the 4.1 eval recorded (36 cases, $0.137) and gated; #049 |
| #84 | Demo 4 findings (`6dd7e81`): sign-in `next` (33 open-redirect cases), MCP `last_step` / `next_action` / `stop_reason`, Reject state, approver's word diff + edit checks + `repeated_text` (migration 0025), timeline wording, days overdue as-of, sf-seed wording; #054 |
| #85 (docs) | This docs PR: BUILD_LOG #050–#054, proof tracker, competition 04/05/07, INTERVIEW_PREP ×4, Doubts 67–70, checkpoint, progress (branch `docs/m4-demo4`, committed locally) |

**Spend 1–2 Dec:** OpenRouter **≈ $1.05** = 4.1 eval $0.137 + walkthrough $0.0885 + 4.2 $0.50 ($0.31 items + $0.19 judges) + **M4 close $0.3245** (4.1 v2 $0.141, tone re-drafts $0.090, judges $0.094); Anthropic **$0** (no credit); MCP answers $0 in our system (Claude Code bills the user's own plan); cloud $0; **AWS credit now $200** on the active account (unused).

**Lessons for every helper brief (new):** after a squash merge, later stacked branches conflict (merge main, take the branch side, then **prove** the resolved tree equals the CI-tested tree); "no checks" ≠ green (look for the run); a live walkthrough must start **signed out** for any OAuth/consent flow; tool output for a model must name the meaning ("next action: call the customer on 30 Nov"), not a bare date.

**Open findings from M4 (pick up in the phase named):**
- **4.3:** the CreditNoteSaga isn't wired to the e-invoice provider (the invoices-only mock counts as "not connected"); a real ASP adapter when one is chosen.
- **No invoice detail page** (the e-invoice status and the case are seen from Invoices / Collections only).
- ~~4.2 and 4.5 not started~~ → 4.2 done vs designed labels (#86 + `feat/m4-close`); 4.5 moved to 6.6b (ADR-032).
- **4.2 human calibration open:** `SPOTCHECK_20.csv` (20 blind items; the 10 production ones are now v2 drafts). Open question for it: Arabic reminders sign "Accounts Receivable / Rimalcrest Distribution LLC" in English (prompt rule 5) and some greet a Latin-script name.
- **The v2 final-notice sentence hasn't been seen in a live run yet** (Demo 4 used v1): show it in the next live demo.
- **Eval recorders: a `SystemExit` inside an asyncio task hangs the run** (seen when the tone re-draft hit its budget reservation): raise a normal exception, and size `--budget` for concurrency × worst case.
- **The recipient on screen is the presenter's real address** (Maryam Haddad's contact): the video needs the demo Gmail (pinned 13).
- `uv sync` dropped the optional `embed` group: `make embed-install` when needed.
- **OpenRouter 402 with `Retry-After`** (its in-flight budget) is treated as permanent (safe side: template, no retry).
- **Only the collections recorder honours `LLM_GLOBAL_PRIMARY`**; the other eval recorders still go to Anthropic first.
- **Anthropic credit exhausted:** top up later, or keep OpenRouter primary for recordings (pinned 7).
- **Price check:** OpenRouter bills Sonnet 5.5 cache reads at $0.10 / 1M; our `anthropic` catalog entry says $0.20: check on Anthropic's price page (a wrong value only over-estimates).
- The sales-hold pause of reminders is proven in CI only (not re-run live with the CRM connected).
- `propose_reminder` can't bring a step forward (no cadence jump; recorded, not built); MCP pre-registered clients only, localhost.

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
  - The hold task names the **org admin** as the account owner (a DE org has one licensed user, so the admin owns every account): fine for the demo; say it.
  - CRM copies (accounts, contacts, deals) are **kept after disconnect**: retention undecided (from #75).
  - The DE org must be logged into every 30 days (pinned 15).
- `find_similar_cases` runs **FTS-only** (3.6): restore vectors (flip `SIMILAR_CASES_MODE`, re-record with ≥ 4 GB free).
- `delivered_on` never filled (no delivery dates in the ERP seed): the agent asks for the delivery note.
- Live Odoo `create_credit_note` not run (odoo-marked contract tests); real Gmail **send** needs `gmail.send` (M4); a real ASP (4.3 runs on the mock ASP).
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
