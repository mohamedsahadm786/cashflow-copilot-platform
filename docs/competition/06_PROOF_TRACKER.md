# Proof tracker: every claim → the evidence behind it

A claim may appear in the deck, video or Q&A **only** when its row says ✅. Updated after every phase.

| Claim | Proof | Status | Phase / source |
|---|---|---|---|
| Built on the UAE e-invoicing standard (PINT AE / Peppol) | Spec research + 10 PINT AE sample invoices with MLS replies | ✅ | 0.3, 0.5b (`docs/discovery/pint-ae-notes.md`, `corpus/einvoices/`) |
| E-invoicing doesn't confirm payment; bank matching is needed | The two Peppol status layers, documented with sources | ✅ | 0.3 |
| Handles real UAE bank formats | MT940, camt.053 and UAE CSV exports in the demo data; parsers built and tested in 1.7 | ✅ | 0.5b / 1.7 |
| Arabic and English | 20 Arabic/bilingual emails in the demo data | ✅ data / ⬜ agent | 0.5b / 3.x |
| Realistic, consistent demo data | 2,900 automated cross-file checks, 0 errors, in CI | ✅ | 0.5 |
| Engineering quality | CI on every change, strict types, secret scanning, build log | ✅ | 0.1–0.2 |
| One-command local stack (Postgres + pgvector, Redis, Temporal, S3), all healthchecked, ~123 MB idle | `make up` + `docker compose ps` + `docker stats` (BUILD_LOG #007) | ✅ | 0.6 |
| Least-privilege database roles (app role can't bypass RLS or change the schema) | Negative role tests over port 5433 (BUILD_LOG #007) | ✅ | 0.6 |
| Errors never leak internals; every request is traceable | problem+json tests (no SQL, stack trace or rejected input), trace_id on every error and log line, `/readyz` outage demo (BUILD_LOG #008) | ✅ | 1.1 |
| The database refuses impossible money and cross-tenant links | Constraint tests: open amount never below 0 or above the total, an invoice can't point at another tenant's customer, one bank file stored once (BUILD_LOG #009) | ✅ | 1.2 |
| Tenant data isolation enforced by the database | 13 RLS tests as the app role: no tenant → 0 rows, no cross-tenant read or write, no leak through the connection pool, every tenant table forced; mutation-tested (BUILD_LOG #010) | ✅ | 1.3 |
| Secure login: short tokens, rotating refresh tokens, brute-force limits | 19 auth integration tests (one 401 for every failure, replayed token → family revoked, L1–L3 limits, Redis down → fail closed) + every role × permission over HTTP; mutation-tested (BUILD_LOG #011) | ✅ | 1.4a |
| Approval limits + maker–checker: no AI or single person moves big money | 24 approval tests over HTTP: 25,000.00 vs 25,000.01, the Al Noor 78,500 two-person flow, two analysts can't combine, above every limit → manual task, double-click acts once, cross-tenant 404; mutation-tested (BUILD_LOG #012) | ✅ | 1.4b |
| Fair use: per-user and per-tenant rate limits | 13 rate-limit tests against Redis (token bucket, no 2× at a boundary, capped after idle, 429 + Retry-After, fails open) | ✅ | 1.4b |
| Works with a real ERP: Odoo 19, 100 invoices, read and write | Contract suite (17 tests) against a fake and a real Odoo 19 via JSON-2; seeded from the corpus with every total checked; payments idempotent by reference; mutation-tested (BUILD_LOG #014) | ✅ | 1.6a |
| Keeps in sync with the ERP safely: 100 invoices, re-runs change nothing, crash-safe | Sync tests: second run 0 changes / 0 events; one payment = 1 update + 1 event; a crash at 60 of 100 finished by the retry with no duplicates; also from the real Odoo 19; secrets envelope-encrypted; mutation-tested (BUILD_LOG #015) | ✅ | 1.6b |
| Reads real bank formats (MT940, camt.053, CSV); every file loaded once and only if it balances | 13 corpus files → 66 lines (39 payments); Hypothesis round trip in all 3 formats; the same file twice (also at the same second) = one statement; unbalanced, oversized and XML-attack files refused with nothing stored; crash-safe; mutation-tested 18/18 (BUILD_LOG #016) | ✅ | 1.7 |
| Tamper-evident audit trail: every approval and security event recorded, edits detectable | 16 audit tests: app can't edit, the owner is refused by a trigger, an insider's edit is named to the exact row; logins, locks, token theft, approvals and limit changes audited; mutation-tested (BUILD_LOG #013). Limit stated: a rewritten tail needs the external anchor (S3, later) | ✅ | 1.5 |
| Rules-first cash matching: suggestions are right, double payments aren't re-applied, money can't be applied twice | `evals/cash` on all 39 corpus payments: 29 suggestions, 0 wrong; 12 auto-applied (R1 only), 17 for one-click review, 10 tasks; look-alike double payments left for a human; the database decides like the eval on every line; a concurrent double apply = once; mutation-tested 19/19 (BUILD_LOG #017) | ✅ | 1.8 |
| A working review queue: a person sees the suggestion and why, approves within their limit, and the money moves; nobody approves their own match | Live click-through on the demo data (screenshots `docs/screenshots/1.9_*`): analyst step 1 → controller approves → invoices paid; manual match refused for its maker; 11 frontend tests + 11 cash API tests; mutation-tested 5/5 (BUILD_LOG #018). A 2-minute video comes in 1.10 | ✅ | 1.9 |
| A full demo path: upload a bank file → matched at once → the right person approves (a controller's own inbox) → the audit log proves it | API + frontend tests for inbox, badges, date filter, upload (dedupe, 10 MB, refused files) and the audit screen (BUILD_LOG #019); live click-through of all 9 steps on 17 Nov, audit "Chain intact: 78 entries" (BUILD_LOG #020); the video is recorded after M4 | ✅ live / ⬜ video | 1.10 |
| Auto-applies only at ≥ 99% precision | `evals/cash`: 12/12 at 0.98 = precision 1.00, but the 95% lower bound is only 0.78. Say "no wrong match in our eval", **not** "99% proven", until ~300 labelled lines | ⬜ | 1.8 → 2.4 |
| AI matching recall improvement | Eval before/after | ⬜ | 2.4 |
| Prompt-injection resistant | promptfoo red-team suite: 0 successful attacks (English + Arabic) | ⬜ | 3.8 |
| Dispute agent cites contract clauses | `evals/disputes` + demo | ⬜ | 3.6 |
| UAE data residency | Gateway routing tests ("never leaves its tier") | ✅ gateway test (2.1a) / ⬜ a UAE provider + cloud (8.1) | 2.1 / 8.1 |
| AI spend is capped per tenant | 20 concurrent $1 calls vs a $5 budget → exactly 5 pass (`test_llm_stores.py`) | ✅ (2.1a) | 2.1a |
| Survives a provider outage without leaving the tenant's residency tier | Simulated outage (`test_llm_gateway.py`): Anthropic down → breaker opens → OpenAI answers all 20; recovers after 60 s; a `uae_managed` tenant gets "retry later", never OpenAI | ✅ (2.2) | 2.2 |
| A payment waiting for approval survives the worker dying | `make workflow-proof`: worker hard-killed while the line waits → approved with no worker running → a fresh worker finishes it (`applied`, 10.6 s), no step redone (BUILD_LOG #024) | ✅ (2.3a) | 2.3 |
| An approval reaches its workflow through the outbox; the event bus can die without losing or doubling anything | `make events-proof`: approved with no manual signal → workflow ended in 1.2 s; bus killed, approval while down, restarted → ended in 3.5 s; one delivery + one inbox row per event (BUILD_LOG #025) | ✅ (2.3b) | 2.3 |
| A bank file dropped for a tenant is loaded and matched by a schedule, with no click | `make intake-proof`: file in `var/bank_drop/rimalcrest/` → loaded in 6 s → auto-applied 1 s later (invoice paid); ERP-sync schedule run completed (BUILD_LOG #026) | ✅ (2.3c) | 2.3 |
| Every applied payment is posted to the customer's ERP exactly once | `make test-odoo`: AED 1.00 payment on a real Odoo invoice; redelivered with our inbox emptied → still one payment (BUILD_LOG #027) | ✅ (2.3d) | 2.3 |
| AI suggests matches for the payments the rules can't decide, safely (quarantine, code checks, a person approves) | `evals/cash/run_ai.py` on the 10 hard corpus lines: 3 found, 5 honest "no", 1 missed, 1 wrong (the planted trap, caught by review); recorded for $0.029, replayed free in CI (BUILD_LOG #028) | ✅ (2.4a) | 2.4 |
| Real model calls are tested for free in CI; prompt caching works | `make llm-smoke` (19 Nov): call 2 read 1,711 cached tokens ($0.000056 vs $0.000262); the recorded answer replays in CI with no key | ✅ (2.1b) | 2.1b |
| Time saved for an AR team | **Only** from a design partner or a timed demo; otherwise "target" | ⬜ | Track B |
