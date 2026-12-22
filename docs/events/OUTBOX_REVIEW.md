# Outbox review (phase 5.1, 2 Dec 2026)

**The rule (ADR-006):** a domain change and the event that announces it are written in **one
database transaction**: `cashflow.events.outbox.add_event(session, …)` only adds a row to the
caller's session (it has no session of its own and never commits), so the event commits or
rolls back with the change. Every row carries the envelope's columns (BLUEPRINT 10.1):
`id` (= `event_id`), `tenant_id`, `event_type`, `schema_version` (1), `aggregate_type`,
`aggregate_id`, `partition_key` (`{tenant}:{aggregate}`), `occurred_at`, the JSONB `payload`
(never a secret, never raw email text; `_trace` = the W3C trace context when tracing is on).

**How this review stays true:**
- `backend/tests/unit/test_outbox_review.py` reads every `add_event(...)` call in the code:
  each event type must appear in the table below (a new event without a row fails CI), and
  each call must pass the caller's session.
- `backend/tests/integration/test_events_bus.py::test_the_event_commits_and_rolls_back_with_its_change`:
  a change + its event, then an exception → neither exists; committed → both exist, with
  the envelope's columns filled.

**Method:** every `add_event` call (22 sites), every `audit.append` action (≈ 70), and every
status assignment in `backend/src/cashflow` (`grep "\.status = |set_status(|values(status"`),
read in context. A change needs an event when another part of the system, or a replay for
audit, needs to know it happened: money, documents, decisions, customer communication, the
state of an approvable item. Progress inside one workflow whose outcome is announced, and
configuration / security changes (audit only), don't.

## 1. Changes that write their event (all in the same transaction)

| # | Domain change (where) | Event type | Aggregate (topic in Kafka mode) | Same transaction? | Test that proves it |
|---|---|---|---|---|---|
| 1 | Bank statement parsed, credit lines stored (`bankfiles/ingest.py::_write_lines`) | `ar.bank_line.received` | `bank_statement` | ✅ same `s` as the lines | `test_bank_ingest.py` (4 events for 4 credits; a re-upload adds none) |
| 2 | Invoice created or changed by the ERP sync (`sync/erp.py::_upsert_invoices`) | `ar.invoice.synced` | `invoice` | ✅ one batch = rows + events + cursor | `test_erp_sync.py` (100 events; unchanged rows add none) |
| 3 | An approval decision (approve / step 1 / reject) on a proposal, credit note or message (`auth/approvals.py::_record`) | `ar.approval.recorded` | the subject type (`payment_proposal`, `credit_note`, `outbound_message`) | ✅ approval row + status + event | `test_approvals.py::test_every_decision_writes_an_outbox_event` |
| 4 | **Above every limit: the subject leaves the queue as `needs_manual_action` + a controller task** (`auth/approvals.py::_manual_action_task`) | `ar.approval.needs_manual_action` (**new in 5.1**) | the subject type | ✅ task + status + event | `test_approvals.py::test_above_every_limit_becomes_a_manual_task` |
| 5 | Payment applied: invoices' open amounts, line status, allocations `applied` (`matching/service.py::apply_proposal`) | `ar.payment.applied` (one per invoice) | `invoice` | ✅ | `test_cash_matching.py` (14 events), `test_events_bus.py`, `make events-proof`, `make events-kafka-proof` |
| 6 | Dispute opened (`disputes/triage.py::open_dispute`) | `ar.dispute.opened` | `dispute` | ✅ `ON CONFLICT DO NOTHING` + event only when inserted | `test_disputes.py` (1 event) |
| 7 | Agent's recommendation stored (`disputes/triage.py::store_recommendation`) | `ar.dispute.recommended` | `dispute` | ✅ conditional UPDATE + event | `test_disputes.py` |
| 8 | A decision on a dispute (final, step 1, manual task, reject) (`disputes/decisions.py::_announce`) | `ar.dispute.decided` | `dispute` | ✅ | `test_credit_note_saga.py::test_reject_closes_the_dispute_with_no_action` |
| 9 | Credit note issued + dispute resolved, invoice reduced (`disputes/credit.py::resolve`) | `ar.credit_note.issued`, `ar.dispute.resolved` | `credit_note`, `dispute` | ✅ | `test_credit_note_saga.py::test_approve_credit_resolve_reply_and_send_end_to_end` |
| 10 | Reply drafted (`disputes/credit.py::draft_reply`) | `ar.outbound_message.drafted` | `outbound_message` | ✅ | `test_credit_note_saga.py::_drafted` (**assertion added in 5.1**) |
| 11 | Saga compensation: note cancelled or dispute `needs_manual_action` + task (`disputes/credit.py::failed`) | `ar.dispute.saga_failed` | `dispute` | ✅ | `test_credit_note_saga.py::test_an_erp_that_stays_down_…` (**assertion added in 5.1**) |
| 12 | A decision on an outbound message (`mail/outbound.py::_announce`) | `ar.outbound_message.decided` | `outbound_message` | ✅ | `test_credit_note_saga.py::_drafted` (**added in 5.1**), `test_collections.py` |
| 13 | The guarded send's end states: blocked / sent / failed (`mail/outbound.py::_log`) | `ar.outbound_message.*` = `.blocked`, `.sent`, `.failed` | `outbound_message` | ✅ status + audit + event | `test_credit_note_saga.py` (blocked ×2, sent, idempotent send) |
| 14 | Sales hold opened / released (`crm/holds.py::_open`, `_release`) | `sales_hold.opened`, `sales_hold.released` | `sales_hold` | ✅ hold + task + audit + event | `test_crm_sync.py`, `test_sales_holds_api.py` |
| 15 | A collection case's moves (`collections/case.py::_log`): reminder drafted / approved / sent / requested, case paused / resumed / closed, step skipped | `collection.*` = `collection.reminder_drafted`, `.reminder_approved`, `.reminder_sent`, `.reminder_requested`, `.case_paused`, `.case_resumed`, `.case_closed`, `.step_skipped` | `collection_case` | ✅ status + audit + event | `test_collections.py` (each kind), `test_mcp.py` (requested) |
| 16 | E-invoice submitted; an MLS accepted / rejected applied (`einvoice/service.py`) | `einvoice.submitted`, `einvoice.accepted`, `einvoice.rejected` | `einvoice_submission` | ✅ | `test_einvoicing.py` |
| 17 | Email stored (`workflows/mail_activities.py::fetch_email`) | `ar.email.received` | `email` | ✅ insert + event only when inserted | `test_mailbox.py` (110 events) |
| 18 | Email classified (`classify_email`) | `ar.email.classified` | `email` | ✅ conditional UPDATE + event | `test_mailbox.py` |
| 19 | Email facts stored, valid or not (`extract_email_facts`) | `ar.email.facts_extracted` | `email` | ✅ | `test_mailbox.py` |
| 20 | **6.6c:** a company created in the platform console (`platform/tenants.py::create_company`): tenant row, default limits, first admin invited | `tenant.created` | `tenant` | ✅ tenant + limits + invitation + audit + event | `test_onboarding.py::test_company_two_is_created_and_isolated` |
| 21 | **P2-11:** contracts and policies uploaded from Settings → Documents (`documents/uploads.py`): `create_upload`, `_finish` (the tree's own transaction via `index_document(on_written=...)`), `mark_failed`, `delete_document` | `document.uploaded`, `document.indexed`, `document.index_failed`, `document.replaced`, `document.deleted` | `document` | ✅ upload row / tree + status + replaced document deleted / failure / delete, each with its audit row | `test_document_uploads.py` (4 uploaded + 4 indexed; replaced; index_failed; deleted) |
| 22 | **P2-18:** an email the sender gate held, released because the ERP sync added its sender (`mail/sender.py::release_known_senders`): `needs_review` → `classified`, its `unverified_sender` task `done` with the resolution | `ar.email.sender_verified` | `email` | ✅ row lock + email + task + audit + event | `test_sender_recheck.py` (1 event; a second sync adds none) |

## 2. Changes with no event, on purpose

| Change | Why no event | Revisit |
|---|---|---|
| Proposal made / line to `review` / `unmatched` / AI no-match / a person's re-match (`matching/service.py`) | Progress inside the line's `CashApplication`; `BankStatementIngest` starts the workflow directly, and the outcome (`ar.payment.applied` or a decision) is announced | 5.3 `notifications` ("a proposal waits for you"), M7 analytics |
| Credit note `created_in_erp` / `e_invoice_submitted` / MLS on a credit note (`disputes/credit.py`) | Steps inside the `CreditNoteSaga`; its outcome is announced (`ar.credit_note.issued` or `ar.dispute.saga_failed`) | when a consumer needs the steps |
| Email to `needs_review` (unverified sender, classifier / extractor refused, too large) | Progress inside `EmailIngest`; the task + audit row carry it; the "Needs a person" inbox reads them | 5.3 `notifications` |
| A draft's wording edited (`mail/outbound.py::edit_message`) | Same status (`draft`); the decision that follows is announced (row 12) | — |
| A message back to `approved` because it can't be sent (`not_sendable`) | Back to an earlier state + a task; nothing left the building | — |
| Reminder of a waiting decision (`workflows/*activities.py`, `*.reminder_sent` audit) | No state change: an audit row is the dedupe key | — |
| Settings: approval limits, dual approval, email caps, sales-hold and dunning settings, bank accounts, SSO, invitations (6.6c: invite / resend / revoke / accept, role changes, deactivations, the AI-app switch), connections (connect / disconnect / error), OAuth grants, logins | Configuration and security, not business facts; each is an `audit_log` row | 5.3: the planned `audit.event` (BLUEPRINT 10.2) puts **every** audit row on the outbox, which closes this list too |
| ERP writer's results (`erp.payment_registered` / `erp.payment_refused` + task) | A consumer's own effect of `ar.payment.applied`; its idempotency is the inbox + the ERP ref | — |

## 3. Gaps found and fixed in 5.1

| Gap | Fix | Test |
|---|---|---|
| The approval engine's "above every limit" outcome changed the subject's status to `needs_manual_action` and opened a task **with no event** (every other outcome of the engine writes one) | `ar.approval.needs_manual_action` in the same transaction (payload: subject, task id, amount, invoice ids, who raised it, their role; no comment) | `test_approvals.py::test_above_every_limit_becomes_a_manual_task` asserts the row, its tenant, version, key and payload |
| `ar.outbound_message.drafted` and `ar.dispute.saga_failed` were written but **no test asserted them** | Assertions added to the existing saga tests (no test narrowed) | `test_credit_note_saga.py` |
| Nothing kept the review current | `test_outbox_review.py` (every event type in the code has a row here; every call passes the caller's session) | itself |

## 4. Both backends (5.2)

- `EVENTS_BACKEND=postgres` (default): the poller marks rows `dispatched_at`, consumers use `event_deliveries` + `inbox`.
- `EVENTS_BACKEND=kafka`: Debezium reads the **inserts** from the WAL (publication `cashflow_outbox`, `publish = 'insert'`), so the poller's `UPDATE … dispatched_at` and any later cleanup `DELETE` never reach Kafka. The poller refuses to run (`cashflow.events.run`), so nothing is delivered twice. Rows are kept in both modes (the Postgres poller and audit replay need them); cleanup is the planned `platform:sched:outbox-cleanup` (BLUEPRINT 9.3), not built yet.
- Kafka-mode consumers (5.3) use the **same** `inbox` table and consumer names, so even an event that reached a consumer through both roads is handled once.
