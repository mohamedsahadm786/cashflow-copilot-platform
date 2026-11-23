# Demo 2 (M2): an ambiguous payment matched by the AI, explained, approved, and its cost traced

**What it shows:** the rules can't decide two payments in today's bank file. The AI reads them (a quarantined model with no tools reads the untrusted bank text; a second model chooses among the tenant's own open invoices), suggests the right invoice for one **with its reasons and an honest confidence**, and recognises the other as a **VAT refund** that must not be matched to an invoice, even though its amount equals one. A person approves; the money is applied; the trace shows what each AI call cost. **Live model calls, not a replay** (about $0.007 per run).

Rehearsed 24 Nov 2026 (phase 2.8): screenshots in `docs/proofs/2.8/`.

**Before recording (about 10 minutes; restart the PC first on the 8 GB laptop):**
1. Docker Desktop running. `make up` (Postgres, Redis, Temporal, RustFS) and `make obs-up` (Jaeger).
2. `make demo p=Demo-Rimalcrest-2026` → Rimalcrest: 12 applied automatically, 17 for review, 10 unmatched.
3. Five terminals in `backend\`, each first set (PowerShell) `$env:WORKFLOWS_BACKEND="temporal"; $env:LLM_MODE="live"`:
   `uv run python -m cashflow.workflows.worker` · `uv run python -m cashflow.workflows.agents_worker` · `uv run python -m cashflow.events.run` · `uv run uvicorn --factory cashflow.main:create_app --port 8000 --no-access-log`; and in `frontend\`: `npx vite`.
4. Chrome → http://localhost:5173, maximised; a second tab on http://localhost:16686 (Jaeger). Keep `docs\demo\statement_2026-11-12_ai.mt940` ready.
5. The Anthropic key in `.env` (the demo calls the real models).

| Who | Email | Password | Limit |
|---|---|---|---|
| Priya Nair, analyst | priya@rimalcrest-distribution.example.com | the one given to `make demo` | AED 25,000 |

---

## The script (about 2 minutes)

| # | Time | Click | Say |
|---|---|---|---|
| 1 | 0:00 | The login page: point at **Sign in with Microsoft / Google**, then sign in as Priya with a password. | "Companies sign in with their Microsoft or Google work accounts; today Priya uses a demo password." *(Live Microsoft sign-in: not yet shown, see below.)* |
| 2 | 0:10 | **Upload bank file** → `statement_2026-11-12_ai.mt940`. The message: 2 payments, 0 applied, 2 unmatched. | "Today's file has two payments our rules can't decide: no usable invoice number, no payer name." |
| 3 | 0:25 | Wait ~15 s, **F5**: **Waiting for review 18**, **Unmatched 11**. | "In the background, the AI step ran: a small model reads the untrusted bank text with no tools; a second model chooses only among this company's open invoices." |
| 4 | 0:40 | Open **AED 24,085.00 · INV PAYMENT INV-2026-0O76** (bottom of the list). Read the panel: **AI: match ambiguous@v2 · confidence 0.700**. | "The reference has a typo, a letter O instead of a zero. The AI suggests INV-2026-0076 and says why: the amount matches exactly, and it ruled out the near miss at 24,050. It only says 0.70, because the amount is the only link. Below 0.98 a person decides." |
| 5 | 1:00 | **Approve AED 24,085.00** → "Approved and applied". **Applied 1**. | "Within Priya's limit: approved, applied to the invoice, recorded in the audit log, and posted to the ERP." |
| 6 | 1:15 | **Unmatched** tab → **AED 24,050.00 · VAT REFUND FTA REF 57827**. Point at the red **⚠ AI: not a customer payment (refund); a person decides**. | "This one is a tax refund whose amount happens to equal an open invoice. The AI recognised it as a refund, so our code never let it near the matching model, and it warns the analyst not to match it." |
| 7 | 1:35 | Jaeger tab → the upload's trace → **chat claude-sonnet-5-5** → Attributes: `cashflow.llm.cost_usd 0.0058`, `mode live`, `prompt match_ambiguous@v2`, no prompt text anywhere. | "Every AI call is traced: model, tokens, cost, the prompt version. Never the customer's data. This decision cost half a cent." |
| 8 | 1:50 | (End on the trace.) | "Rules for the easy ones, AI for the hard ones, a person for the money, and every step measured." |

**If something goes wrong:** stop the five processes, `make demo p=Demo-Rimalcrest-2026`, start them again, upload again. The AI's wording changes between runs (real calls); its verdicts were the same in all three rehearsal runs.

## What each claim rests on (for questions)

| Claim | Proof |
|---|---|
| The rules can't decide these two lines | `rules.decide()` → NoMatch; `docs/proofs/2.8/02_…` (Unmatched 10 → 11, Review 17 → 18) |
| A quarantined model reads the bank text; the matcher sees only checked facts | BLUEPRINT §8.3, §14; `matching/ai.py`; BUILD_LOG #027 |
| 0.70, and why it isn't auto-applied | The prompt asks for ≤ 0.5–0.7 when only the amount links; auto-apply needs a calibration on **real** labelled lines (2.4b: review-only) |
| The refund never reached the matcher | `payment_kind` (2.4d, BUILD_LOG #031); the rehearsal's trace: 2 Haiku calls, 1 Sonnet call |
| The warning on the refund line | Found in this rehearsal and fixed (BUILD_LOG #035); `test_ai_match_live.py`, the frontend test |
| Cost per call, no customer text on spans | BUILD_LOG #032; `docs/proofs/2.8/07_trace_sonnet_cost.png` |
| Live calls | `LLM_MODE=live`; three runs, $0.020 in total |

## Not shown yet (don't claim it)
- **A live "Sign in with Microsoft":** built and tested with a fake provider (2.7); the live login waits for an Entra directory (CHECKPOINT pinned item 8).
- Disputes, e-invoices, emails: M3+.
