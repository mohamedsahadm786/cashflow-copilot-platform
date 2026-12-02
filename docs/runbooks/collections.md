# Runbook: collections (phase 4.1)

The collection cases run by themselves once the schedules exist; this runbook is for the
laptop and for a person checking or recording them. Design: ADR-028, BLUEPRINT §9.4 "As built
in 4.1". **Not checked live yet** (written 30 Nov 2026; the first live run updates it).

## 1. The make targets
| Command | What it does | Needs |
|---|---|---|
| `make schedules` | Creates `{t}:sched:collections-scan` (every 24 h) for each tenant with at least one invoice, next to the other schedules; deletes it for a tenant that has none | `make up` (Temporal) |
| `make collections-scan TENANT=rimalcrest TODAY=2026-11-15` | One pass **without Temporal**: opens the cases, drafts what is due, sends what a person approved; prints each case's next move. Run it again after an approval in the browser | `make up-lite`, `make demo` |
| `make collections-scan … NO_MODEL=1` | The same, every draft from the reviewed template (`fallback_reason = model_error:unavailable`): no AI call, $0 | as above |
| `make collections-record` | Records the eval suite live (`evals/collections`, Sonnet, capped at $1.50; it stops if a model call fails). Recorded 2 Dec 2026 through OpenRouter: `LLM_GLOBAL_PRIMARY=openrouter` for that command only (`docs/runbooks/llm-providers.md`) | an Anthropic key with credit, or `OPENROUTER_API_KEY` + `LLM_GLOBAL_PRIMARY=openrouter` |

`TODAY` is a UAE date: the corpus's invoices have fixed due dates, so a walkthrough picks the
day that shows the step it wants (Al Noor INV-2026-0076, due 16 Oct 2026: final notice from
15 Nov, the call task from 30 Nov). Without `TODAY`, the real UAE date.

`LLM_MODE` decides the drafts: `replay` (default) needs a recording of the exact facts (a
missing one is an error, never a silent template), `live` calls Sonnet (AI credit).

## 2. A case is stuck: what to look at
1. **Collections page** → the case: its status says why (`Paused: a dispute on the invoice`,
   `Waiting for approval`, …) and its timeline lists every move with its reason.
2. **Needs a person**: `collection_no_contact` (add the customer's billing/AP contact in the ERP,
   or `make demo-contact … ROLE=billing` on the demo), `collection_call_customer` (+45 days),
   `collection_promise_unverified` (a promise without a date in the email).
3. **Temporal UI** (http://localhost:8233): workflow `{tenant}:collection:{invoice}`; its query
   `status` answers the last decision (`wait:dispute`, `await_decision`, …).
4. A case whose workflow died is restarted by the next daily scan (the row is still active).

## 3. Stop or skip
On the case page: **Skip this step** (the waiting reminder is withdrawn and the case goes on to
the next step on its date) or **Stop reminders** (a comment is required; audited; the case
never restarts: one case per invoice, ever).
