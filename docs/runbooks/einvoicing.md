# Runbook: e-invoicing (phase 4.3)

The tenant's ERP issues the invoice; its **ASP** (Accredited Service Provider) sends it as
**PINT AE** over Peppol and tells us the status back as a **Peppol MLS** (AB received, AP
accepted, RE rejected) through a signed webhook. Design: ADR-029; BLUEPRINT §5.3, §10.2, §11.2
"as built 4.3". Today only the **mock ASP** exists (dev and test). **Not checked live yet**
(written 1 Dec 2026; the first walkthrough updates it).

## 1. The make targets
| Command | What it does | Needs |
|---|---|---|
| `make einvoice-submit TENANT=rimalcrest INVOICE=INV-2026-0076 OUTCOME=RE REASON="…"` | Builds our invoice as PINT AE, checks it against our data (totals in cents, TRNs, dates), "submits" it to the mock ASP, which calls **our real webhook** with a signed AB, then RE (reason code `CODE=BV` by default; `SV`, `FD` possible) | `make up-lite`, `make demo`, **`make api` running** (or `IN_PROCESS=1`) |
| `make einvoice-submit … OUTCOME=AP` | The same, ending in AP (accepted). A second submission of an invoice is refused while one is live (submitted / received / accepted): resubmit only after a rejection | as above |
| `make einvoice-rotate TENANT=rimalcrest` | A new webhook secret; the previous one still verifies (2 active). A real ASP is then given the new one | `make up-lite` |
| `make collections-scan TENANT=rimalcrest TODAY=2026-11-15 NO_MODEL=1` | Shows the collection case paused `einvoice_rejected` (or resumed) without Temporal; with the event bus and workers running, the `collections` relay wakes the case by itself | `make up-lite` |

The first `einvoice-submit` creates the tenant's ASP connection (`mock://asp`, display name
"ASP (mock)"): a fresh `whsec_` secret, sealed like every connection secret; the seller's TRN
and name from `corpus/master_data.json`. `APP_ENV=prod` refuses the mock.

## 2. The webhook (what the ASP calls)
`POST /webhooks/einvoice/{connection_id}` with the Standard Webhooks headers `webhook-id`,
`webhook-timestamp`, `webhook-signature: v1,<base64 HMAC-SHA256 of "id.timestamp.body">`, and
the body `{"type": "einvoice.mls", "timestamp": "…", "data": {"document_id": "…", "mls_xml": "<ApplicationResponse…>"}}`.

| Answer | Why | What to do |
|---|---|---|
| 200 `accepted` + verdict | applied (or `stale` / `repeat` / `conflict`: recorded, not applied) | nothing; a `conflict` (AP after RE or the reverse) is in the audit: ask the ASP which is right |
| 200 `duplicate` | the same `webhook-id` again (a retry) | nothing (counted in `einvoice_webhook_receipts.replays`) |
| 401 | unknown or disabled connection, a bad signature, a timestamp more than 5 minutes from **our** clock | audit `einvoice.webhook_refused` (sizes only). Check the ASP has the current secret (rotation) and that the server clocks are right (NTP) |
| 400 | not an MLS we can use (JSON, identifiers, codes, an MLS about another document) | audit `einvoice.webhook_unusable`; ask the ASP |
| 404 | a document we don't know (yet) | the ASP retries; if it persists, the submission was never recorded (look for `einvoice.submitted`) |
| 413 | body over 512 KB | ask the ASP (an MLS is ~1 KB) |

## 3. A rejection: what a person does
1. **Needs a person** → "E-invoice rejected: <reason> — fix and resend INV-…" (kind
   `einvoice_rejected`, reason `invoice_einvoice_rejected`).
2. **Invoices** → the invoice's E-invoice column: **Rejected** + the reason. **Collections** →
   the case: `Paused: e-invoice rejected (fix and resend)`: no reminder goes out for an invoice
   that isn't a valid tax invoice yet.
3. Fix the cause in the ERP (e.g. the customer's TRN), then resend: `make einvoice-submit …`
   (a real ASP: the ERP resends). When the new document is **AP**: the task closes by itself,
   the case resumes at its next look. **AP is never a payment**: the invoice stays open until
   the bank line arrives and matches.

## 4. Where to look
- `einvoice_submissions` (one row per document; `status`, `mls_code`, `reason_code`,
  `reason_text`, `task_id`), `einvoice_status_events` (every MLS with its `verdict`),
  `einvoice_webhook_receipts` (every `webhook-id`).
- Audit actions: `einvoice.connected`, `einvoice.submitted`, `einvoice.received`,
  `einvoice.accepted`, `einvoice.rejected`, `einvoice.status_ignored`,
  `einvoice.webhook_refused`, `einvoice.webhook_unusable`, `einvoice.webhook_replayed`,
  `einvoice.secret_rotated`.
- Outbox: `einvoice.submitted`, `einvoice.accepted`, `einvoice.rejected` (the `collections`
  consumer takes the last two).

## 5. Limits (honest)
- Our checks are not the official schematron (the ASP runs that). Our builder writes what our
  checks and the demo need (BTAE-02 yes; BTAE-07/08/10, allowances, other VAT categories no).
- **Credit notes are not sent to the ASP yet:** with only the mock connected, the
  CreditNoteSaga still says "e-invoice not connected" (audited) and goes on.
- The XML is not stored (only its SHA-256): our invoice rebuilds it.
