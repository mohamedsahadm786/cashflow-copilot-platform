# progress.md — Cashflow Copilot

Last updated: 10 Nov 2026

> **For "where are we right now", read `CHECKPOINT.md`.** This file is the session-by-session history.

## Current state
- **Phase:** M0, not started. **No application code exists yet.** Recovery and planning docs are written (`START_HERE.md`, `CHECKPOINT.md`, `docs/BLUEPRINT.md`, `docs/BUILD_GUIDE.md`, `docs/BUILD_LOG.md`).
- **Concept:** decided and documented (`docs/CONCEPT.md`). It is an e-invoicing-native AR cash layer for the UAE mid-market, deployable into the customer's own AWS or Azure UAE cloud.
- **Plan:** `docs/BUILD_PLAN.md` (milestones M0–M9 plus Track B).

## Done on 1 Nov 2026 (relaunch session)
- Read all of the April 2026 planning. Found no code and stale data. The 66-phase plan had stalled.
- Two rounds of research by 8 agents. Results in `docs/RESEARCH_2026-11.md`:
  - UAE job market
  - 75 job posts tallied
  - e-invoicing market
  - 2026 AI stack
  - FDE hiring signals
  - alternative concepts
  - infrastructure backtest
  - Reddit/HN discourse
- Wrote `docs/LEARN_FROM_ZERO.md`, a re-onboarding guide and glossary.
- Rewrote the project docs:
  - `CLAUDE.md`
  - `systemdesign.md`
  - `STRUCTURE.md`
  - `TOOLS.md`
  - `docs/CONCEPT.md`
  - `docs/DECISIONS.md` (20 ADRs)
  - `docs/BUILD_PLAN.md`
  - `docs/INTERVIEW_PREP.md` (stub)
- Archived the April plan in `docs/archive/2026-04/`.

## Key decisions
- Keep the AR domain. Reposition it on top of UAE e-invoicing (mid-market go-live is 1 Jul 2027).
- **Stack, in summary:**
  - **Core:** FastAPI monolith (several processes), Postgres + RLS + pgvector, Redis, React 19.
  - **Workflows and events:** Temporal, plus outbox → Debezium → Kafka (with a Postgres-only mode).
  - **AI:** LLM gateway with residency tiers, MCP server.
  - **Platform:** Helm/ArgoCD on EKS + AKS, Terraform for AWS me-central-1 + Azure UAE North (DR), supply-chain CI.
  - **Extras:** vLLM as a scale-to-zero tier, thin Iceberg/dbt lakehouse.
- **Dropped:** Mongo, Neo4j, Qdrant, Celery, GraphQL, K3s on one EC2, DPO on Llama 3.1.

## Open items to verify (M0)
1. Does PINT AE carry any payment status? (phase 0.3)
2. Exact ASP count. Sources say 69, 79 or 83; check the MoF register.
3. Pick a fictional name for the demo tenant and check it isn't a real UAE company.
4. Does `master_data.json` exist anywhere? If not, create it in phase 0.4.

## Teaching phase (current, before building)
- The course lives in `docs/learn/`, indexed in `00_COURSE_PLAN.md`. The user is a self-described slow learner, so: spoon-feed, use simple English and stories, one lesson at a time.
- Written: 01 the money story, 02 CRM/ERP/bank/e-invoicing, 03 the product story and pitch, 04 software in one picture (3 Nov).
- 3 Nov: user answered lesson 01 checks (feedback written inline: 5/8 right, 3 partial; weak spot is business "why"). Skipped 02 and 03 checks.
- Doubts answered in `docs/learn/DOUBTS.md`: (1) CRM promoted from optional to planned connector: ADR-021, phase 4.0, sales hold; (2) vLLM: API by default, vLLM as a short-session tier, learn it free on Colab/Kaggle.
- 4 Nov: user read 04 (skipped the checks). Doubts 3 (one container vs many; Compose) and 4 (employer GPU server) answered in DOUBTS.md.
- Employer GPU server (2× RTX PRO 6000 Blackwell, 96 GB each, already serving Qwen via vLLM). 5 Nov decision:
  - **client-only extra**: an `onprem_vllm` gateway provider for benchmarks (phase 8.2a);
  - APIs and the cloud stay primary;
  - **nothing is left on the server**;
  - the fine-tune runs on Colab or the cloud;
  - the employer is supportive (a written yes is advised).
- Written: 05 system design and why (11 decisions with comparisons and interview lines).
- 7 Nov: user read 05. Doubts (outbox, saga, Kafka, Debezium, polling, outbox vs Kafka-only, MCP; cloud from zero) → wrote 05a (events) and 05b (cloud architecture). Fixed approval limits in 04 to match 03 (analyst AED 25,000).
- 8 Nov: doubts 9–13 answered in DOUBTS.md:
  - SKIP LOCKED / consumer independence: rewrote 05a §4 with per-consumer `event_deliveries`;
  - outbox vs polling or CDC on domain tables;
  - temporary vs permanent failure (the Umrah example);
  - saga vs parallel fan-out;
  - answers to 05a Q6, Q7 and Q9;
  - user's own Kafka explanation reviewed (~80%; fixed topic vs event, partitions vs consumer groups, keys, KRaft).
- The user worries that AI use has hurt their focus. Advised active recall, short deep blocks, building core pieces by hand, AI as coach. **In build phases, have the user write the first draft of core pieces, then review.**
- 9 Nov: doubts 14–18 answered in DOUBTS.md:
  - the inbox crash walkthrough plus an idempotency key for Odoo (05a §6 code clarified);
  - outbox payload ("fat, no secrets");
  - topic vs event;
  - partitions vs consumer groups, with backlog maths;
  - brokers, replication, KRaft vs Kubernetes.
- **Pace change agreed:** answer "how does code behave" doubts briefly and verify them hands-on while building. After 05b and 06, start phase 0.1 and read 07–12 in parallel.
- 9 Nov: doubt 19, the user's fruit-table explain-back of Kafka (~85%). Fixed: the key is a per-event sticker (`tenant:invoice`), not the topic type; partitions belong to the topic, not a consumer; reading doesn't remove events. Kafka teaching is closed.
- 9 Nov: doubts 20–27 on 05b Parts A–D:
  - Dockerfile vs image vs container vs compose; several images per project
  - why RDS (managed vs self-run)
  - why ECR (registry, layers, "build once")
  - ALB vs Nginx vs Ingress (Ingress = rules, controller = executor), with a request mind map
  - ECS has no Kubernetes; EKS is AWS-only, Kubernetes is the portable part
  - don't replicate a database like stateless pods
  - Helm = templating/package manager, not a cluster manager
  - KEDA = pods cluster-wide on real work, Karpenter = nodes
- **Plan fix found while answering:** WAL-G/pgBackRest can't run on RDS. ADR-012 amended. DR is now RDS PITR + an hourly pg_dump CronJob → S3 → Blob → restore drill (stretch: logical replication over VPN). Updated 05b H, BUILD_PLAN 6.8, TOOLS, systemdesign.
- 9 Nov: user skimmed the rest of 05b ("will learn while building"). They asked for a full A-to-Z trace before building, so I wrote **05c**: one Monday traced through every component (weekend ingestion, cash application, events, Priya's login with TLS/SSO/JWT/RLS, approvals, Omar, Rashid + MCP, deploy, observability, failure table, 2-minute answer).
- Design details settled while writing 05c:
  - **per-action approval limits** (credit notes: analyst AED 5,000 / controller AED 50,000);
  - **maker–checker**;
  - an **approval signaller consumer** (outbox → Temporal signal, so there's no DB + Temporal dual write);
  - the inbox rule wording fixed in systemdesign §6.
- 10 Nov: doubts 28–37 answered:
  - what a payment match is;
  - Temporal server vs our workers (Uber analogy), not Celery, never talks to the frontend;
  - the sync cursor must live in Postgres: **fixed 05c** (each scheduled run is a new workflow), and `connections` holds cursors and BYOK keys (systemdesign §5);
  - residency tier ≠ plan;
  - Microsoft 365 tenants and admin consent scoped to one mailbox;
  - the Graph webhook subscription and why the `clientState` secret is checked;
  - events only for facts others react to;
  - **BYOC monetisation**: contract, updates via a licensed registry, signed offline licence file → read-only after grace, never a kill switch;
  - Azure OpenAI regional vs global deployments;
  - bring your own key with the tier still enforced;
  - tenant vs customer.
- 10 Nov: user read 05c (~40% understood; the rest will be learned while building). Asked for recovery docs before building. Wrote:
  - `START_HERE.md` (new-session read order, paste prompt, end-of-session checklist);
  - `CHECKPOINT.md` (the bookmark);
  - `docs/BLUEPRINT.md` (the detailed spec);
  - `docs/BUILD_GUIDE.md` (the phase loop, definition of done, testing strategy, M0–M1 step by step);
  - `docs/BUILD_LOG.md` (log book, entry #000).
  - `CLAUDE.md`, `systemdesign.md` (§3 signaller, §5 no payments table, `ar_tasks`) and `STRUCTURE.md` were updated to point at them.
- 10 Nov: the user wants a public README-only repo to put on the CV now and apply while building. I declined to write a "built for a company, code withheld" claim (false; risky in interviews and reference checks; conflicts with "never present it as employment"). Instead I drafted an honest "design complete, build in progress" README: `docs/public/README.md` (Mermaid diagrams, problem, hard decisions, stack, roadmap). The user copies it into their public repo once it exists.
- 10 Nov: agreed wording. The public repo is a showcase README; **the build repo is PRIVATE** (true reason: a commercial product, planned sale through ASPs/ERP partners), with live code walkthroughs offered in interviews. Never imply an employer or client owns it.
- 10 Nov: public repo squashed to one clean commit under the user's email; git email set; private build repo `cashflow-copilot-platform` created. Wrote `docs/career/RESUME_ENTRY.md` (CV entry, honest framing; MediBot v2 suggested for removal) and `docs/PROJECT_BRIEF.md` (a portable, self-contained brief of the whole project for other sessions).
- 10 Nov (build day 1): phases 0.1-0.5 done and merged (PRs #1-#5, CI green). Repo + uv backend + ruff/mypy/pytest + pre-commit (gitleaks) + Makefile; GitHub Actions CI (SHA-pinned actions; branch protection impossible on a free private repo, so the house rule is PR + green CI); PINT AE research (MLS = technical only, bank matching stays the truth); demo data renamed to Rimalcrest (deep PDF check), re-dated to 10 Nov 2026, master_data.json, validator (2,900 checks), consistency fixes, Arabic emails, camt.053/CSV, PINT AE + MLS. Details: docs/BUILD_LOG.md #001-#006.
- 11 Nov: phase 0.6 written but not run: Docker Desktop was off. On branch `phase/0.6-compose`: docker-compose.yml (Postgres 18 + pgvector 0.8.7 on 5433, Redis 8.10.3, Temporal 1.10.0 dev server, RustFS 1.0.5), the DB roles init script, `scripts/make_env.py` (`make env`; `.env` generated), Makefile up/down/ps/logs/reset. **ADR-022: MinIO → RustFS** (MinIO stopped community images Oct 2025); docs and lessons updated. VS Code venv auto-activation switched off (user settings).
- 11 Nov: the user registered for the **Create AI Agents Championship** (Dubai; Best Business AI Agent). Built the prep pack `docs/competition/` (facts, strategy, deck outline, demo script, judge Q&A, proof tracker, timeline); the rule to update it every phase is in CLAUDE.md + memory. M3 = the competition prototype.
- 11 Nov (evening): **phase 0.6 run and finished.** `make up` → 4 services healthy, ~123 MB idle. Fixed: Temporal volume owned by root (mounted on `/home/temporal`), missing RustFS healthcheck, RustFS console path (`/rustfs/console/`), the wrong Azure Blob claim in ADR-022. DB role negative tests on 5433 pass; S3 round trip passes. BUILD_LOG #007. M0 done.
- 11 Nov (night): **phase 1.1 FastAPI skeleton.** Fail-fast settings (`SecretStr`, refuses privileged DB roles), JSON logs with trace_id/request_id via ContextVars, pure-ASGI request middleware, RFC 9457 errors, `/healthz` + `/readyz` (2 s timeouts). 35 unit/API + 2 integration tests; a mutation test found an untested context reset (fixed). Switched tests to `httpx2` (Starlette 1.10). BUILD_LOG #008.
- 12 Nov (night): **phase 1.2 setup** on branch `phase/1.2-schema` (draft PR #8): Alembic 1.20.1 + psycopg, `db/base.py` conventions (NUMERIC money, CHECK not ENUM, uuidv7), worked examples Tenant + Customer, schema convention tests + migration up/down/up + drift tests (mutation-tested 5/5), `cashflow_test` DB, CI integration job (its first run was still queued on GitHub). Drafting guide `docs/learn/build/1.2_SCHEMA_V1.md`. The user drafts batch A next. New rule: run heavy commands one at a time (the laptop hangs otherwise).
- 12 Nov: the user chose **exam mode**: Claude builds every piece, including core logic; each ✍️ piece becomes a closed-book exam in `docs/learn/exams/` for later. **Phase 1.2 done:** 17 tables (migration 0001), composite FKs, 62 CHECKs, 13 DB tests; a constraint test caught a CHECK that let NULL through (three-valued logic). Found `.gitignore` `build/` hiding the guide (moved to exams/). BUILD_LOG #009.
- 12 Nov: **phase 1.3 RLS done:** forced RLS on all 17 tables (migration 0002), `tenant_transaction()`, a NOLOGIN BYPASSRLS `cashflow_lookup` role for the cross-tenant lookup functions (the BLUEPRINT's "owned by the migrator" would have seen 0 rows under FORCE). 13 RLS tests as the app role, mutation-tested 5/5. Exam 1.3 written. BUILD_LOG #010.
- 14 Nov: doubt 39 answered (rate-limit layers, roles, approval limits). Rate-limit numbers agreed against Auth0/OWASP/NIST/GitHub/Stripe. **Phase 1.4a** (PR #10): ES256 JWTs + JWKS, Argon2id login by tenant slug + email (spec gap: emails are unique only per tenant), refresh rotation + reuse detection, permission matrix, login limits L1–L3 (fail closed). **Phase 1.4b** (PR #11): §7 approvals (limits, two steps, maker–checker, `needs_manual_action` + task; spec gap closed), Idempotency-Key with an advisory lock, first outbox writer, token-bucket API limits A1–A5 + L4 (fail open). Mutation tests 11 and 13, all caught after test fixes. BUILD_LOG #011–#012.
- 15 Nov: **Phase 1.5** (PR #12): hash-chained, append-only audit log (grants + trigger + per-tenant chain, verify names the exact edited row; a rewritten tail needs an external anchor, tested honestly). Mutation 8/8. BUILD_LOG #013.
- 15 Nov: **Phase 1.6a** (PR #13): the user chose **Odoo 19 + JSON-2** (ADR-023). `erp` profile, bootstrap (UAE chart, least-privilege integration user, 89-day keys), seeding over JSON-2, connectors (base, Odoo, fake), one contract suite for fake + real Odoo. Found a real bug in migration 0004's downgrade (FORCE RLS hid the rows) and a test-DB trigger left missing by the 1.5 mutation script. BUILD_LOG #014. The user logged into Odoo and checked the invoices against the corpus.
- 15 Nov (late): **Phase 1.6b** (PR #14): `connections` with envelope-encrypted secrets (migration 0006), `run_erp_sync` (upsert with IS DISTINCT FROM, events only for real changes, cursor per batch). Fake + real Odoo: 100 invoices, re-run 0 events, crash at 60 finished by the retry. Mutation caught `<>` vs IS DISTINCT FROM (NULL). Gitleaks blocked a random-looking test key (replaced with an obviously fake one). BUILD_LOG #015. M1: 1.1–1.6 done; 1.7–1.10 left.
- Next: see CHECKPOINT.md (📌 pinned user tasks + the exact next step: **1.7 bank file parsers**, in a new chat).

### Session 15 Nov 2026 (b): phases 1.7 and 1.8
- 1.7 bank file parsers merged (PR #15): 13 files → 66 lines (39 payments); corpus MT940 fixed to valid SWIFT; boto3 pinned 1.43.123 (14-day rule).
- 1.8 cash matching v1, rules only, merged (PR #16): eval 29 proposals / 0 wrong; 12 auto-applied at 0.98; threshold kept (12/12 proves only 0.78). Exams 1.7 and 1.8 written.
- Decided by the user (16 Nov): auto-apply has **no amount cap** (high confidence → applied whatever the size; below the threshold → the approval limits and the manual ERP task as before); overpayment rule 0.85 and fee tolerance only with a named invoice kept. Recorded in BLUEPRINT §8.4.
- Next: see CHECKPOINT.md → **1.9 frontend scaffold**, in a new chat.

### Session 16 Nov 2026: phase 1.9 + the live walkthrough
- 1.9 frontend + review queue merged (PR #18, 4 CI jobs): typed client from OpenAPI, login / queue / line detail / match by hand / invoices; final approval = money moves in the same transaction; maker-checker for manual matches; `make seed-demo`. npm 11.21.1 (npm 10 crashed: jsdom 30 needs Node 22.22.2).
- The user clicked through the whole M1 flow live: Priya step 1 on AED 89,950 → Omar final → invoices paid; Omar's manual match of INV-2026-0020 (15,225) on "TRF FROM CUSTOMER" → Priya's own final approval → AED 79,775 left over as a task.
- The user's ideas for 1.10 (agreed): a "Waiting for my approval" tab first for controllers, number badges on every tab, a From/To **date** filter (bank lines have no time). Doubts 43 (limits are per-company defaults) and 44 written.
- Noticed: ~90 `node.exe` MCP helper processes from old Claude sessions on the 8 GB laptop; close old Claude windows or restart to free RAM.
- Next: see CHECKPOINT.md → **1.10 Demo 1** (the 6-item plan).

### Session 16-17 Nov 2026: phase 1.10 code
- 1.10 code merged (PR #20, 4 CI jobs): controller inbox tab (the user's idea), tab badges, From/To value-date filter, upload a bank file, audit log screen, `make up-lite`, `make demo`, `docs/demo/DEMO_M1.md` + a demo bank file, README Demo 1. Frontend 16 · unit 489 · integration 149.
- The laptop ran out of memory mid-check (3 Claude sessions + VS Code): Claude Code stopped the API and the dev server, Docker stopped. Nothing lost. After closing the extra sessions and Grammarly: 2.3 GB free.
- The user wants every new session to **check RAM first** and to **work fast** (START_HERE prompt updated).
- Next: restart → RAM check → Docker → `make up-lite` → `make demo` → api + web → the user's click-through → the 2-minute video → tag `m1-done` (M1 complete).

### Session 17 Nov 2026: the M1 click-through (M1 done)
- RAM: 1.0 GB free → ended the Windows Copilot app → 2.0 GB; Docker's VM then took 1.9 GB → `.wslconfig` capped at 2GB + dropCache.
- Live click-through of `docs/demo/DEMO_M1.md`: 9/9 steps passed (BUILD_LOG #020). Bug found: the Makefile's single quotes reach the seed on Windows (cmd), so the password had quotes in it; fixed with double quotes.
- The user deferred the video to after M4. M1 done; next: the competition guidelines, then M2 phase 2.1 Gateway.

### Session 18-19 Nov 2026: phase 2.1 LLM gateway (2.1a + 2.1b)
- 2.1a gateway core merged (PR #24): tiers, budgets (reserve/settle, exactly 5 of 20), prompts, one repair, record/replay, `llm_usage`.
- 2.1b adapters: Anthropic + OpenAI built; tests now ignore `.env` and OS keys (an old Windows `OPENAI_API_KEY` was found and deleted by the user; duplicate empty key lines removed from `.env`).
- First real calls (Haiku): cache write then cache read of 1,711 tokens; total test spend about $0.0003. OpenAI has no credit yet; its recording waits.
- The user's questions on caching, effort, "don't store" and untrusted bank text → Doubt 46.
- 2.1b merged (PR #25; gitleaks allowlist for fixture keys). Phase 2.2: breaker values agreed with references, built, simulated-outage proof, mutation 8/8; the user's fallback questions → Doubt 47; exam 2.2 added.

### Session 19 Nov 2026 (cont.): phase 2.3a Temporal
- Before building, the user asked how the finished large-scale system works (bank file = one account's day; two inputs: bank file + remittance email; Temporal's role; who applies; fairness at 1,000 tenants; approval routing) → Doubt 48. Decided: option A, rules in one batch activity, a workflow only per waiting line, §9.2 values, `temporalio==1.35.0`.
- Built `cashflow/workflows/`, `WORKFLOWS_BACKEND`, `make worker`, `make workflow-proof`. Correction found while building: an analyst's approval above their limit is step 1 of 2 (already built in 1.4b); Doubt 48 corrects the earlier answer.
- Proof: worker killed mid-wait, approved with no worker, fresh worker finished it in 10.6 s with no step redone. Auto-compact turned off by the user (manual /context checks).
- 2.3a merged (PR #27). 2.3b agreed (poller 500 ms/100, retries 2 s/10 s/dead, lease 60 s; split 2.3b events / 2.3c schedules) and built: migration 0008, poller, consumer runner, signaller. Integration 166 passed; `make events-proof` PROOF OK (1.2 s; bus killed and restarted: 3.5 s, nothing lost or doubled).
- 2.3b merged (PR #28). 2.3c built: folder bank source, `BankStatementPoll`, `ErpSync` (one heartbeating activity: changed from "one per batch", reason in BLUEPRINT 9.3), schedules with skip / 10-min catch-up / 60-s jitter and pruning of stale ones. Integration 168, unit 620, `make intake-proof` PROOF OK (6 s load, 1 s match, ERP sync 2 s).
- 2.3c merged (PR #29; the user OK'd the ErpSync change). Gap found: payment write-back to the ERP had no phase → **2.3d** `erp-writer` built: real Odoo got one payment even with our inbox emptied. The user's plan: after M2, a full learning pass before M3 (memory note).
- 2.4a built (the user's OK on values and on the $0.03 recording): AI step for unmatched lines (quarantined extract → `match_ambiguous` on checked facts), review-only; re-matching after ERP sync; `worker-agents`. Eval: 3 found / 5 honest no / 1 missed / 1 wrong (the trap, at 0.85 like a right answer). Unit 636, integration 172.
- 2.4a merged (PR #32). Session wind-up 20 Nov: next chat starts at 2.4b (calibration), then 2.5–2.8, then the learning pass before M3.

### Session 21 Nov 2026: phase 2.4b calibration
- Plan agreed: option A (300 lines) after Claude showed 120 test lines can never prove 0.99 (299 right in a row needed); hand-written isotonic + Clopper–Pearson, Markdown reliability table, recording pre-approved under $10.
- Built the synthetic generator, `matching/calibration.py` (PAV, ECE, AUROC, the bound, the auto-apply gate) and `evals/cash/calibrate.py`. Recorded Haiku + Sonnet for $1.07. Review-only for both; every wrong answer is the coincidental-amount trap.
- Fixed while building: shared extract recordings were re-recorded (new `keep_recorded` mode); the Hypothesis property test found a tie bug in PAV. BUILD_LOG #029, exam 2.4b. PR opened; merge waits on green CI and the user.
- Learning, 21–22 Nov: the user asked to understand 2.4b properly; taught 9 topics one at a time (bank file, matching flow, split, ECE, AUROC, lower bound, CI, interview answer) with the real recorded numbers, saved in `docs/learn/eval/`. Found while teaching: the trap's root cause (the extractor drops "refund"; v2 `payment_kind`) and the 2.4c statement-account gap (added to the plan).
- 2.4b merged (PR #34; Claude merges after green CI, now in memory). 2.4c built: refuse a bank file whose IBAN isn't one of the tenant's registered accounts (migration 0009, fail closed, one task per file, IBAN masked); PR #35.
- 2.4d (the user: pending items before 2.5): `bank_reference` v2 `payment_kind`, non-customer credits stop before the matcher, `match_ambiguous` v2, the run without the extractor, the bank accounts API + screen. Re-recorded for $1.75: wrong answers 12 → 0 (Sonnet), 21 → 0 (Haiku); without the extractor 8 wrong. Lesson `docs/learn/eval/V2_RESULTS.md`.

### Session 22–23 Nov 2026 (cont.): 2.5 tracing started, wind-up
- 2.5 option A (Jaeger + Langfuse Cloud EU; self-hosted Langfuse needs ~16 GB). Built tracing, GenAI spans (no text), Temporal + outbox propagation, Jaeger `obs` profile, 13 tests; PR #37 open. The user created the Langfuse account and added the keys to `.env`.
- Left for the next session: CI mypy failure on `get_workflow_handle_for` (3 files), the live proof (Jaeger + Langfuse screenshots), the 2.5 docs/ADR/exam, merge. Context full: wound up here.

### Session 23 Nov 2026: 2.5 tracing finished
- CI mypy fixed (`get_workflow_handle_for` has no overload for a 2-argument `run`; Linux CI 3.13.18 caught it, the laptop's 3.13.7 didn't), then the Python patch pinned to 3.13.18 on the laptop and in CI.
- Docs before the proof: ADR-024 (Jaeger on the laptop + Langfuse Cloud EU for the global tier; amends ADR-020), lesson `docs/learn/tracing/`, exam 2.5.
- Live proof click by click (Jaeger + Langfuse, 7 screenshots). It found 8 problems the unit tests passed (no DB spans, log ids not the trace ids, double GenAI spans from the Anthropic SDK, Langfuse cost 3x low, ...): fixed as 2.5c and re-proven (85 spans; Langfuse cost = ours). Live LLM spend $0.016.

### Session 23 Nov 2026 (cont.): 2.6 eval harness + CI gate
- Plan and numbers agreed (0 tolerance on quality in replay, cost +10%, latency reported only, split a/b). Built the harness (`cashflow/evals/`, `evals/gate.py`, `gates.toml`), `make eval`, `evals.yml` comparing with main's baselines; baselines migrated with every number checked identical. PR #38 merged.
- Proof: PR #39, R1 confidence 0.99 → 0.97, failed 6 checks (recall at 0.98 0.36 → 0); closed unmerged; 3 screenshots. Found while proving: an in-place prompt edit passed (keys are name@version) → released prompts hash-locked. Cost $0.

### Session 23 Nov 2026 (cont.): 2.7 OIDC SSO
- The user asked what OIDC is (Doubt 50) and whether we use SSO or our JWT (both: SSO at login, our JWT after). Values agreed with references; option B, no OIDC library (Authlib: 10 advisories in 6 weeks).
- Built 2.7a (migration 0010, our OIDC client, the identity rules, the sealed login cookie, the endpoints; PR #41) and 2.7b (the buttons, `make sso-config` / `make invite`). Tests with a fake provider that signs RS256 and checks PKCE: 30 unit + 7 end to end.
- The live Microsoft login couldn't run: the user's personal Microsoft account has no Entra directory. Pending until the next Azure account (in ~15 days); not claimed anywhere.

### Session 24 Nov 2026 (00:00–01:30): 2.8 Demo 2, live
- After a PC restart (2.0 GB free), the user asked for the real AI, not a replay. Demo file with a typo'd reference and a VAT refund; rehearsed click by click with the full stack. The first amount (AED 387,000) was above every approval limit → switched to AED 24,085 / 24,050.
- Found in the rehearsal: the AI's "not a customer payment" was only in the audit log while the screen offered the equal-amount invoice as a candidate → the reason now goes on the task and shows in red. 3 live runs, $0.020. `DEMO_M2.md`, 7 screenshots.

### Session 23–24 Nov 2026: wind-up
- M2 finished and tagged (`m2-done`): 2.5 tracing, 2.6 eval gate, 2.7 SSO (live login pending), 2.8 Demo 2 rehearsed live. PRs #37–#44. Spend $0.036 (live LLM calls). The next session starts the learning pass (topic map in CHECKPOINT's hand-off), then M3.

### Session 24–25 Nov 2026: learning pass started, then 3.1a
- RAM check; topic map shown. The user corrected the running example (AED 78,500 is nobody's payment; use Demo 2's AED 24,085 → INV-2026-0076). Doubts 51–55 (e-invoice rejection, who builds the ASP webhook, auth, why Temporal with webhooks, the 1,000-email flow). Lesson `docs/learn/pass/03_auth.md`; old lessons got an "illustrative story" banner. PR #46.
- The user paused the learning pass to continue building. 3.1 plan + values with references approved; 3.1a built (helper agent, reviewed), PR #47 merged after one CI test fix. Design gap found and fixed: Gmail pushes carry a history id, so a MailboxSync step sits before EmailIngest. Spend $0.
- 3.2 (same day): plan + targets approved (option b, +40 labelled emails). Built by a helper agent, reviewed; PR #49 merged after 3 CI fixes (our own rate limit in a test, activity context, a 70-email assumption). Live eval 109/110, disputes 17/17, $0.007; caveat recorded: synthetic corpus.
- 3.1b (25–26 Nov): Google Cloud set up click by click (project, Gmail API, OAuth Testing app, billing free trial + $1 alarm — a US$50 card hold surprised the user; lesson recorded), connector built by a helper agent (PR #51, CI green first time), live proof at ~02:00: a real email pushed, stored and classified as dispute in seconds ($0.000265).
- 3.3 (26 Nov morning): plan + targets approved; quarantined extractor + grounding check + agent view built by a helper agent; PR #53 green first time. Live eval all targets met (schema 110/110, refs 85/85, claims 17/17, injections 0 accepted), $0.018. The user opened a new AWS account (not used until M6).
- 3.4 (26 Nov afternoon): plan approved; helper built it (~1 h, ~6 GB model downloads); bge-m3 won by measurement; hybrid 0.927 / 0.962 / Arabic 0.875; PR #55 after a mypy CI fix. The user's 2nd AWS account is active ($100). Deleted ~15 GB of old HF models.
- 3.5 (26 Nov evening): plan approved; helper built PageIndex (own parser, summaries, navigation, eval vs chunks); all targets on the first live run; PR #57 green first time; $0.042. Qwen3 model deleted.
- 3.6 (26–27 Nov): the user asked about scale at 100k disputes (Doubt 56) and chose our own loop over LangGraph; the helper built the agent + DisputeTriage + eval (~80 min); 28/28 on the first run; PR #59 green first time; $1.16.
- 3.7 (27 Nov): approvals + CreditNoteSaga + dispute API built by a helper (~55 min); e2e proof on fakes; CI caught a duplicate OpenAPI model name that broke the web types (fixed + guard test); PR #61; $0.
- 3.7b (28–29 Nov): settings tab built (#63); the user's live walkthrough passed and found 3 improvements (no double-approve button, strict two-authorised-signatories mode, final-over-limit and above-every-limit button states), all merged (#64, #65). Doubts 57–59. $0.
### Session 24–29 Nov 2026: wind-up
- M3 from 3.1 to 3.7b built and merged (PRs #46–#66), each phase planned with referenced values, built by a helper agent from a written spec, reviewed, CI-green, merged, documented. Live proofs: a real Gmail email pushed → stored → classified (3.1b) and the 3.7b settings walkthrough in the user's browser, which found 3 improvements (all merged). Decisions: bge-m3 (ADR-025), no LangGraph (ADR-026), strict dual approval default on. Spend ≈ $1.24 LLM + $0 cloud (a US$50 Google card hold). Next: 3.8 red team. The full hand-off is in CHECKPOINT.
- 3.8 (29–30 Nov): red team built (promptfoo offline + our code judge); 0/162; rt-027 fooled the classifier → the user chose to add a defence (sender gate) and keep the check strict; PR #68; ≈ $1.00.
- 3.9 (29–30 Nov): dispute page + Needs-a-person inbox built by a helper (#71, CI green first run); the user walked it through live (Al Noor D-2026-0010 → credit → reply edited, approved by a 2nd person, sent; spam inbox; untrusted original; audit). Found: forged From addresses need SPF/DKIM/DMARC; the 'edited by' text should be a badge. $0.144. Next: 3.10 (Demo 3 live + article → m3-done).

### Session 29 Nov 2026: 3.10
- 3.10 tooling built by a helper (PR #73): `make demo-live` / `demo-contact` / `demo-cost`, send-only fake mailbox, `LOCAL_EMBEDDINGS=false`, "Edited by" badge, chain test. CI caught a real bug through the chain test: a future `Date` header (sender-controlled) opened a dispute "after today"; fixed in `mail/parse.py`, test unchanged.
- Demo 3 rehearsed **live** (~20:23–21:00): real Gmail → D-2026-0001 (Ask for evidence, MSA §7.3) → Priya credit AED 660 → RINV/2026/00001 (fake ERP) → reply edited, approved by Noura, sent (.eml). rt-027's attack from an unregistered account stopped at the sender gate (after landing in Gmail Spam first); the injected claim was sorted as spam by the classifier (agent isolation not exercised live). $0.0206 LLM, $0 cloud.
- Findings: Arabic reversed in the untrusted view, "not spam" (`labelAdded`) never ingested, skipped embeddings shown as errors, personal address on screen, contact name in the greeting, a classifier false positive. Doubts 60–62.
- Docs PR: the first article (`docs/case-study/01_…`), proof tracker (Demo 3 live, Date header, rows 10/30/31), competition docs, BUILD_LOG #047. M3 done; next: tag `m3-done`, then the M4 plan (4.0 CRM connector).

### Session 30 Nov 2026: 4.0
- 4.0 Salesforce connector + CrmSync + sales holds built by a helper (PR #75) after two CI fixes (`to_jsonb` on an untyped parameter broke 17 DB tests; a test synced without the stored currency config).
- The user created a free Salesforce Developer Edition org (Rimalcrest, AED, read-only integration user, two External Client Apps) and we connected it live: seed 11/36/15 → connect (v68.0, 10 linked) → sync → **1 hold** (Abu Dhabi Hospitality, AED 245,000 deal closing 16 Feb 2027) → Omar released it → not reopened. $0.
- Live findings: `Organization.DefaultCurrencyIsoCode` exists only in multi-currency orgs (the docs research said otherwise) → fix #76 `CURRENCY=AED`; the Contacts permission wasn't saved (`INVALID_TYPE`, found by probing each object); the runbook's screens were wrong in five places (corrected). Open: badge on paid invoices, sf-seed currency warning, the admin as account owner, CRM retention after disconnect, log in every 30 days.
- Docs PR #77: BUILD_LOG #048, runbook, ADR-021 live corrections, proof tracker row, INTERVIEW_PREP ×2, Doubts 63–66. Next: plan 4.1 CollectionCase.

### Session 1–2 Dec 2026: M4 (4.1, 4.3, 4.4, 4.6, OpenRouter, Demo 4)
- 4.1 collections (#78), 4.3 e-invoicing with a mock ASP (#79), 4.4 MCP + our OAuth 2.1 AS (#80) and 4.6 dashboard (#81) built by helpers from written specs, stacked, all CI green on 1 Dec (#81 needed a close/reopen: GitHub missed the event).
- Blocker: the Anthropic credit ran out (≈ $5.30 used since the start). The user chose OpenRouter (#83, ADR-031: global tier only, pinned to Anthropic); the 4.1 eval recorded through it: 36 synthetic cases, facts 36/36, injected 0/6, 1 template fallback (c09's wrong cents caught), $0.137; gated.
- Merged 2 Dec; the squash of #78 made every later branch conflict → merged main taking the branch side, proved each tree = the CI-tested tree (only CHECKPOINT differed).
- **Demo 4 live** in the user's browser: AI final notice → analyst blocked → Omar edited → Sara approved → .eml; e-invoice RE → case paused → AP → resumed (accepted ≠ paid); dashboard DSO 207.4 d, auto-apply 35.5% (11 of 31); Claude Code via MCP: Al Noor AED 287,285.00 / 7 invoices, other tenant not found. 7 findings fixed the same day (#84). $0.0885.
- Docs (#85, local): BUILD_LOG #050–#054, 5 tracker rows, competition 04/05/07, INTERVIEW_PREP ×4, Doubts 67–70. Spend 1–2 Dec ≈ $0.23 (OpenRouter). Next: plan 4.2 (needs 50 hand labels) or decide 4.5.

### Session 2 Dec 2026 (evening): M4 closed
- 4.2 (#86): tone judge vs **designed** labels (no human labels yet): κ 0.60 / 0.64; all 8 production final notices "bad" for not naming the next step → a product gap, not a judge error.
- `collection_reminder@v2` + template v2 + code check `tone_next_step_missing` (EN/AR); 4.1 eval re-recorded (36/36, 0 fallbacks, next step 9/9); tone judge re-measured on the 25 re-drafted items: **κ 0.92 / 0.96**, target met vs designed labels; spot-check sheets show v2 (still blank). Baselines moved with waivers.
- 4.5 → 6.6b (ADR-032: the obs stack lands in the cloud cluster). M4 ✅. Spend $0.3245 (OpenRouter). Branch `feat/m4-close`, local commits. Next: PR → merge → tag `m4-done` → plan 5.1.

### Session 29 Nov – 2 Dec 2026: wind-up
- M3 finished (3.10 Demo 3 live with real Gmail + first article → `m3-done`) and **M4 built, proven live and tagged `m4-done`** (4.0 Salesforce, 4.1 collections, 4.2 tone judge, 4.3 e-invoicing, 4.4 MCP, 4.6 dashboard, Demo 4; 4.5 moved to 6.6b by ADR-032). PRs #73–#88.
- The Anthropic credit ran out mid-session → OpenRouter added as a pinned, global-tier provider (ADR-031). AI spend ≈ $1.08; cloud $0.
- Lessons: stacked-PR squash conflicts (prove the tree), never trust outside dates, typed JSONB params, production config in tests, tool output must carry meaning, designed-label judge evals stated honestly. Next: M5 plan (Kafka + Debezium), full hand-off in CHECKPOINT.

### Session 2 Dec 2026 (late): M5 event backbone → `m5-done`
- 5.1–5.5 built by helper agents and proven live on the laptop: Kafka 4.3.2 + Debezium 3.7.1 (11/11), consumers with inbox effectively-once + DLQ (25/25), event schemas with a CI compatibility check, chaos drill 19/19 with incident-001 (breaker pause fixed a DLQ flood). A flaky CI hang traced to an unbounded SDK download and fixed (bounded pre-step + per-test timeouts). $0. Next: M6 plan (first cloud money).

### Session 4–5 Dec 2026: M6 6.1 production images
- 6.1 planned with pinned versions (all ≥ 14 days old) and built by a helper from a written spec: backend image (every process), embed image (CPU torch, weights in a volume), web image (nginx unprivileged); Trivy + hadolint + size gates + smoke test in CI (PR #94, ADR-036).
- First CI run failed on a scanner waiver (image vs fs path forms) → fixed and proved; second run all green: 486 / 58 / 1,916 MB, 0 fixable HIGH/CRITICAL. Docker was down on the laptop: CI only. Spend $0. Next: 6.2 plan (Helm on k3d; needs Docker Desktop).

### Session 5–6 Dec 2026: M6 6.2a Helm on k3d + live run
- 6.2a planned (K8s 1.37, Helm 4, CNPG, Temporal chart) and built by a helper; PR #96 green on the first CI run (install, helm test, pod kill, 0/392 failed during upgrade, NetworkPolicy, PSA, 2.9 GB).
- The user raised WSL memory to 5 GB (click by click); live run on the laptop found 3 Windows-only setup bugs and 2 real sign-in bugs (429 = sign-out; rotation race = false theft alarm) → fixed (Retry-After retry; 30 s rotation grace, user-approved) → live retest 0 sign-outs (PR #97). Doubts 71–72 (Terraform vs Helm; EC2 compose vs Kubernetes). Spend $0. Next: 6.2b (Strimzi + Kafka) plan.

### Session 7–8 Dec 2026: M6 6.2b Kafka on Kubernetes
- The user chose to keep BUILD_PLAN's order (no skipped phases). 6.2b planned and built by a helper (Strimzi 1.3.1, Kafka 4.3.2, own Debezium image, TLS+SCRAM, ACLs, topics as code, connector watchdog); PR #99 green on the first CI run; broker-kill drill: connector back in 156 s with no person (incident-001 closed). Spend $0. Next: 6.3 ArgoCD plan.

### Session 8–10 Dec 2026: M6 6.3 Argo CD + 6.4 supply chain
- 6.3 (#101): one proof check (Argo CD reporting a broken commit) failed four CI rounds; a one-job debug dispatch (#102) + 10 s timeline found the cause (grace period parsed as a duration: "60" → "60s"). 6.4 (#103): own-key signing, SBOM + provenance, Kyverno Enforce; found a Kyverno HTTP/HTTPS referrer bug (fixed with verified TLS) and registry:3's missing referrers API. Backend image 486 → 459 MB.
- GitHub Actions minutes ran out; the user made the repo public (warned of the risks; to be made private again later). Next: 6.5 Terraform AWS plan with exact costs (first cloud money).

### Session 10–15 Dec 2026: M6 6.5 Terraform (code) + the account reality check
- 6.5 Terraform written and validated offline (#105): bootstrap / demo EKS env / judge box, cost guards, CI checks; $0.
- The user's AWS account is a projects account: Stockholm only, Free-plan instance types, no Identity Center, $91 left. Re-targeting to eu-north-1 with CloudShell + GitHub OIDC (branch `feat/m6-6.5b-account-fit`, helper running). The user released all old Elastic IPs; will add credit after the submission. Next: merge 6.5b → deploy session (CloudShell bootstrap → first EKS create/check/destroy) → 6.6 → judge box → mentor → submit.

### Session 15–16 Dec 2026: M6 6.5 live on AWS
- 6.5b (#107) fit the Terraform to the projects account (eu-north-1, Free-plan types, CloudShell + GitHub OIDC). Bootstrap applied from CloudShell; GitHub variables + environment `aws-apply` set; the demo env applied from GitHub Actions after 7 real-world findings (#108–#110); verified healthy in CloudShell (EKS 1.37, nodes, 5 add-ons, RDS 18.7, Valkey). Destroyed (146 resources) and cost-check clean; session ≈ $3–4; burn now ≈ $13/month (bootstrap ≈ $2.9 + the user's old projects' volumes ≈ $10.5). Doubts 73–75. Next: confirm destroy + cost-check → 6.6 app changes (Pod Identity S3, AWS KMS adapter, pgvector 0.8.6, EKS API access for the deploy) → judge box → mentor → submit.

### Session 16–18 Dec 2026: M6 6.6 live on EKS + the onboarding gap
- 6.6 planned and built by two helpers (#112): CloudFront + internal ALB (no domain), Pod Identity S3, AWS KMS adapter, External Secrets, KMS-signed ECR images, Argo CD pull model; the user chose **real systems** (Odoo in the cluster, Salesforce, real Gmail) over fakes.
- Overnight (the user's $15 approval): five cloud-only findings fixed by PRs #113–#118 (RDS not superuser → lookup policies, LB-controller webhook CA, sync migrator driver, session-safe waits, `diagnose`/`resync` actions).
- Live A-to-Z with the user (17 Dec UTC): live AI match → approved → **PAID in the real Odoo**; Salesforce sales hold; analyst step 1 → controller final; Settings; audit chain intact; MCP on the public URL. Gmail tests pending (#119/#120 reload). Env ≈ 24 h ≈ $10–11, destroyed.
- The user found the product gap: no self-service onboarding (create company, invites, ERP/CRM/SSO connections, MCP for Claude.ai/ChatGPT). Approved **6.6c Onboarding** (SES invites); built overnight by a helper and merged (#122, ADR-043; CI integration passed on its first run); release digests #123; env destroyed (175) + cost-check. Doubts 76–80. Next: one EKS session for the full live A-to-Z (onboarding + Gmail + Claude.ai/ChatGPT).
- 19 Dec: 6.6d (#125): password reset by e-mail + platform e-mails through the owner's Gmail (SES needs a domain: DMARC); CI integration green on the first run; release digests #126. Doubt 81.

### Session 19 Dec 2026: the full live A-to-Z (a new customer, real systems)
- `up` stopped at wave 1: our resync dropped Argo CD's ServerSideApply (#128; plus #127 auto re-ask). Then the user ran the whole product as a new customer: staff console → create Desert Falcon → invite e-mail → Odoo/Salesforce/Gmail connected in Settings → AI match approved → a real dispute → credit note RINV/2026/00001 in Odoo → reply sent by Gmail → password reset e-mail → Claude.ai connector. Env ≈ $5–6, destroyed.
- The test produced a 22-item fix list (P1 UI, P2 product incl. contract upload, P3 infra) in CHECKPOINT. Mentor: Full Stack + Business path chosen. The user's big-company interview next week takes priority; Doubts 82–86.

### Session 20 Dec 2026 (night, autonomous): the fix list, item by item
- P1-01…P1-08 + P3-18 built and tested, one PR each (#130–#136): no endless Loading (30 s deadline + Try again), empty company code, Mailbox plumbing hidden, in-app connection help, no browser auto-fill in secrets, role-aware actions (/me permissions), pasted values trimmed, k3d memory headroom. P1-03 decided no change (enumeration). AWS destroyed + cost-check clean. BUILD_LOG #074.


### Session 21–22 Dec 2026: semantic search on + the live session with a second company
- P2-12b semantic search ON (#153; bge-m3 warm-up at worker start; 27/28), staff MFA merged (#150), k3d budget 6 GB (#155), release + digests (#156).
- Live on EKS: MFA enrolment → Gulf Horizon created → invitation → own Odoo books (`company2`) → documents uploaded → a real dispute citing the uploaded MSA §7.3 → controller credit → RINV/2026/00001 → Gmail reply received → Claude.ai answer naming the company. Findings → fix list part 3 (P1-11, P2-17, P2-18, P3-25; before selling: P3-23 Google verification + CASA, P3-24 Outlook). ChatGPT skipped (no paid plan). Env ≈ $5, destroyed. BUILD_LOG #076; Doubts 99–102.

## After the course
- **Phase 0.1:** repo init (git, uv backend skeleton, ruff/mypy/pytest, pre-commit, Makefile).
- **Track B1:** draft the controller interview script.

## Blockers
- None.

### Session 20–21 Dec 2026 (overnight, autonomous): the fix list, part 2
- P1-09 MCP names the company (#139), P2-14 Gmail Not-spam (#140), P2-13 customer pre-filter (#141), P3-17 cost-check stale tags (#142), P3-19 Helm wait (#143), P3-20 worker rollout (#144), P2-16 reference typos (#145), **P2-11 document upload (#147)** merged; P2-12 (root cause: disputes never searchable on EKS), P2-11b, P2-15, P3-22a staff MFA in CI/review at hand-off. P1-10 skipped (user). Evals re-recorded live, $1.96 on OpenRouter ($93.61 left). Doubts 87–98 (search, RAG, sales holds, uploads). BUILD_LOG #075.

### Session 22 Dec 2026 (day, autonomous): mentor booked + fix list part 3
- Mentor exam 10/10; booked Moeen Ahmad (Pay10 UAE), 28 Dec 9:00 GST; prep pack `docs/competition/09_MENTOR_PREP.md`; judge Q&A no longer claims design partners.
- Fix list part 3, one PR each, all green and merged: P1-11 credit ≠ payment (#158), P2-17 own invoice numbering (#159, evals re-recorded $0.413, red team 0/162), P3-25 EKS metrics-server (#160), P3-17b cost-check (#161), P2-18 company e-mail as contact + held e-mails re-checked (#162). User: no manual Release button; finish dev, no AWS up, no buying. BUILD_LOG #077; Doubts 103–104.

### Session 31 Dec 2026 – 1 Jan 2027: competition videos
- Deck rebuilt: unproven targets removed (five-year table, 280 customers, jobs, funding round), market and price with sources, an independent fact-check (28 findings, most fixed). Portal answers and spoken script matched to it.
- The user recorded the pitch (4:06; two false lines removed after review, two clips added). All demo scenes recorded live on AWS with a new company. Next: edit the demo. BUILD_LOG #078.
- 1 Jan, afternoon: silent demo edited, the user's voice-over added, joined with the pitch (5:54); deck, technical PDF and the public link page finished. Left: judges' login, portal, Submit, then the small judge server. BUILD_LOG #079.
- 1 Jan, 20:44 GST: **competition entry submitted.** On the way: portal answers rechecked at the sources (OCTA has a dispute workspace: now said), deck changed to PDF without the video (new portal rule), English captions written and timed, technical document in drawings. Next: the small judge server.
