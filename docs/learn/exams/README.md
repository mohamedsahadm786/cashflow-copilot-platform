# Exams: the core logic, rebuilt by you (closed book)

**Why this exists:** Claude builds every piece so the project never waits (the user's choice, 12 Nov 2026). For each ✍️ core piece, you later rebuild it **without opening the real file**. Claude grades your answer against the real code. In interviews you can then say, truthfully: *"Claude wrote the first version; I rebuilt it myself and can explain every choice."*

**How:** open the exam file → follow its closed-book rules → write your answer in `attempts/` → say "grade exam X.Y".

| Exam | Topic | Real code (don't open before) | Status | Grade |
|---|---|---|---|---|
| [1.2](1.2_SCHEMA_V1.md) | Database models: tenants, invoices, cash, audit, events | `backend/src/cashflow/db/models/` | ⬜ not taken | — |
| [1.3](1.3_RLS.md) | RLS policies, the tenant transaction helper, the lookup function | `db/migrations/versions/0002_rls_tenancy.py`, `backend/src/cashflow/tenancy/` | ⬜ not taken | — |
| [1.4a](1.4a_AUTH.md) | Refresh rotation + reuse detection, login limits L1–L3, the permission check | `backend/src/cashflow/auth/service.py`, `auth/login_limits.py`, `auth/permissions.py`, `api/deps.py` | ⬜ not taken | — |
| [1.4b](1.4b_APPROVALS.md) | The approval algorithm (limits, maker–checker, manual action), idempotency, the token bucket | `backend/src/cashflow/auth/approvals.py`, `api/idempotency.py`, `ratelimit.py` | ⬜ not taken | — |
| [1.5](1.5_AUDIT_LOG.md) | The hash-chained audit log: append, verify, the append-only trigger | `backend/src/cashflow/audit/log.py`, migration `0005` | ⬜ not taken | — |
| [1.6](1.6_ERP_SYNC.md) | The idempotent ERP upsert + outbox row, the crash-safe cursor | `backend/src/cashflow/sync/erp.py` | ⬜ not taken | — |
| [1.7](1.7_MT940_PARSER.md) | The MT940 parser: fields, `:61:` regex, `:86:` attachment, reversals, SWIFT blocks | `backend/src/cashflow/bankfiles/mt940.py` | ⬜ not taken | — |
| [1.8](1.8_CASH_MATCHING.md) | Cash matching: cleaning, rules R1–R6, the bounded subset-sum | `backend/src/cashflow/matching/clean.py`, `rules.py`, `subset_sum.py` | ⬜ not taken | — |
| [2.1](2.1_LLM_GATEWAY.md) | The LLM gateway: tier → provider, the budget reservation (Lua), one-repair validation | `backend/src/cashflow/llm/gateway.py`, `budget.py` | ⬜ not taken | — |
| [2.2](2.2_CIRCUIT_BREAKER.md) | Circuit breaker (3 states, 2 opening rules, 1 trial) + fallback within the tier | `backend/src/cashflow/llm/breaker.py`, `gateway.py` | ⬜ not taken | — |
| [2.3](2.3_TEMPORAL.md) | The bank workflows: ingest + per-line wait, signals, reminders, activities safe to run twice | `backend/src/cashflow/workflows/bank.py`, `activities.py` | ⬜ not taken | — |
| [2.3b](2.3b_EVENT_BUS.md) | The event bus: SKIP LOCKED fan-out, claim + lease, inbox, retries, the signaller | migration `0008_event_deliveries.py`, `backend/src/cashflow/events/bus.py`, `signaller.py` | ⬜ not taken | — |
| [2.3c](2.3c_SCHEDULES.md) | Schedules (skip, catch-up, jitter, reconcile), the bank poll, the heartbeating ERP sync | `backend/src/cashflow/workflows/intake.py`, `schedules.py` | ⬜ not taken | — |
| [2.4a](2.4a_AI_MATCH.md) | The AI step: quarantine boundary, candidates, the code check, review-only | `backend/src/cashflow/matching/ai.py`, `service.py` (`ai_match_line`) | ⬜ not taken | — |
| [2.4b](2.4b_CALIBRATION.md) | Calibration: isotonic (PAV), ECE, AUROC, Clopper–Pearson, the auto-apply gate | `backend/src/cashflow/matching/calibration.py` | ⬜ not taken | — |
| [2.5](2.5_TRACING.md) | Tracing: setup, the Langfuse tier filter, the LLM span (no text), the outbox hop | `backend/src/cashflow/observability/tracing.py`, `genai.py`, `events/outbox.py`, `bus.py` | ⬜ not taken | — |
| [2.6](2.6_EVAL_GATE.md) | The eval gate: rules, comparison, waivers, percentile, the prompt lock | `backend/src/cashflow/evals/`, `evals/gate.py`, `llm/prompt_lock.py` | ⬜ not taken | — |
| [2.7](2.7_SSO.md) | OIDC SSO: PKCE, the sealed login cookie, the ID-token checks, the key cache, who it is | `backend/src/cashflow/auth/oidc.py`, `sso.py`, `sso_flow.py`, `service.py` (`sso_login`) | ⬜ not taken | — |
| [3.3](3.3_GROUNDING.md) | The extractor's grounding check (refs and amounts must be in the email, every written form) and the agent view (valid facts only, never `quoted_text`) | `backend/src/cashflow/mail/extract.py`, `llm/schemas.py` (`EmailFacts`, `EmailFactsForAgents`) | ⬜ not taken | — |
| [3.7](3.7_CREDIT_NOTE_SAGA.md) | The dispute decision (modify, re-checks, the decision round), the CreditNoteSaga's step order + idempotency, the failure policy (never reverse), the guarded send (allowlist + caps) | `backend/src/cashflow/workflows/credit_notes.py`, `disputes/decisions.py`, `disputes/credit.py`, `mail/outbound.py` | ⬜ not taken | — |
| [4.0](4.0_SALES_HOLD.md) | The sales-hold rule (AED only, the inclusive window, every release path, a person's release not re-asked), the evaluation's guards, the incremental CRM sync (`>=`, queryAll, backfill of newly linked accounts), CRM contacts never on the allowlist | `backend/src/cashflow/crm/holds.py`, `sync/crm.py`, `connectors/salesforce/` | ⬜ not taken | — |
| [4.1](4.1_COLLECTION_CASE.md) | The collection case: the cadence's next step (late start, 7-day gap), the code checks on a reminder draft (facts exact, forbidden content, tone), the state machine in one transaction (pauses, withdrawals, the final notice's controller rule) | `backend/src/cashflow/collections/cadence.py`, `checks.py`, `case.py`, `workflows/collections.py` | ⬜ not taken | — |
| [4.3](4.3_EINVOICE_WEBHOOK.md) | E-invoicing: the PINT AE totals in exact cents (the payable rounding amount), the Standard Webhooks signature (±5 min, two secrets), the MLS precedence table, the webhook's order of checks (tenant from the URL, receipts, 401/404/200) | `backend/src/cashflow/einvoice/`, `api/einvoice_webhook.py` | ⬜ not taken | — |
| [4.4](4.4_MCP_OAUTH.md) | MCP access: the authorization request (never redirect a bad client), PKCE S256, the code (60 s, once), refresh rotation + reuse detection, the gate's order (Origin, token audience, live grant, rate limit, step-up), scope ∩ role ∩ tenant | `backend/src/cashflow/oauth/`, `mcp/gate.py`, `mcp/tools.py`, `api/oauth.py` | ⬜ not taken | — |
| [4.6](4.6_DASHBOARD_METRICS.md) | The dashboard's metrics: aging buckets (one function for the dashboard and MCP), DSO (period-end, no division by zero), the cash split and the R1-only auto-apply rate (refunds out of the denominator, counts beside every %), open tasks by the inbox's reason codes, the 8 aggregate queries | `backend/src/cashflow/metrics/aging.py`, `metrics/dashboard.py`, `api/dashboard.py` | ⬜ not taken | — |

Grades: ✅ same decision (or equally right) · ⚠️ works but weaker · ❌ a real bug. Each graded exam adds its ❌ items, with the fix, to the bottom of its exam file.
