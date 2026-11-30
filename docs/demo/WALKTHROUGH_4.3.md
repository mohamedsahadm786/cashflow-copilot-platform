# Walkthrough 4.3: e-invoicing (PINT AE → MLS → task + collections) — notes for the live run

**Status:** written with the build (1 Dec 2026), **not rehearsed yet**. The first live run
fixes these notes to what the screens really show (as 3.7b / 3.9 / 4.0 did). $0: no model is
called, no outside account is needed (the ASP is the in-process mock).

**The story:** Rimalcrest (TRN 100000000000099) sends Al Noor Medical Supplies (TRN
100000000000008) its invoice **INV-2026-0076**, **AED 24,085.00** VAT-inclusive (29 × syringes
at 185.00 + 48 × saline at 390.00), issued 16 Sep 2026, due 16 Oct 2026. The ASP **rejects** the
e-invoice (MLS **RE**, reason **BV** "Buyer TRN does not match the FTA register"): a task
appears, and the reminders for that invoice **pause** (an invoice that isn't a valid tax invoice
must not be chased). The AR team fixes it and resends; the ASP **accepts** (MLS **AP**): the task
closes, the case resumes, and the invoice is **still open**: AP is not a payment.

Checked against the corpus: `corpus/odoo_seeds/invoices.json` (INV-2026-0076: 24085.0, issued
2026-09-16, due 2026-10-16, the two lines), `corpus/master_data.json` (the TRNs). BV is a real
MLS reason code ("Business rule violation, fatal", Peppol MLS 1.0.0); the corpus uses it the
same way for INV-2026-0016. The PINT AE document splits the total as **22,938.10 net + 1,146.91
VAT − 0.01 payable rounding** (no net + 5% VAT hits 24,085.00 exactly).

## Before
1. `make up-lite` → `make demo p=…` (fresh demo data).
2. The user runs `make api` and `make web` in two PowerShell windows (the mock ASP calls the
   API's real webhook at `http://localhost:8000`).
3. Optional, to see the case first: `make collections-scan TENANT=rimalcrest TODAY=2026-11-15 NO_MODEL=1`
   → INV-2026-0076 `wait no_allowlisted_contact` (the 4.1 walkthrough's start).

## Steps (one per reply in the live walkthrough)
1. `make einvoice-submit TENANT=rimalcrest INVOICE=INV-2026-0076 OUTCOME=RE`
   - Expect: `submitted as doc_…`, `webhooks: 200 200 (one per MLS)`, `e-invoice status: rejected`.
2. Browser → **Invoices**: INV-2026-0076's E-invoice column **Rejected** + "Buyer TRN does not
   match the FTA register"; its status still **Open**.
3. **Needs a person**: "E-invoice rejected: Buyer TRN does not match the FTA register — fix and
   resend INV-2026-0076", with what to do.
4. `make collections-scan TENANT=rimalcrest TODAY=2026-11-15 NO_MODEL=1`
   - Expect: INV-2026-0076 `wait einvoice_rejected` (it comes before the contact check).
   - **Collections** → the case: `Paused: e-invoice rejected (fix and resend)`; its timeline
     "paused" with the reason.
5. (The fix happens in the ERP; the mock can't check it.) Resend:
   `make einvoice-submit TENANT=rimalcrest INVOICE=INV-2026-0076 OUTCOME=AP`
   - Expect: `webhooks: 200 200`, `e-invoice status: accepted`.
6. **Invoices**: **Accepted** (hover: "Delivered to the buyer's side (MLS AP). Not a payment."),
   status still **Open**, open amount AED 24,085.00. **Needs a person**: the rejection task is
   gone (done).
7. `make collections-scan TENANT=rimalcrest TODAY=2026-11-15 NO_MODEL=1` → the case resumed
   (then the 4.1 path: no allowlisted contact → the task, or a draft once the demo contact exists).
8. Optional (security): run step 1's command against a stopped API → "no API at …"; a webhook
   with a wrong signature is answered 401 and appears in **Audit** as `einvoice.webhook_refused`
   (sizes only).

## What to say (interview / demo)
- "The ASP's status is a Peppol MLS: AB, AP, RE. It's technical: AP means the buyer's side has
  the file, never that it's paid. Cash still comes from the bank match."
- "The webhook is Standard Webhooks: HMAC over id.timestamp.body, ±5 minutes of our clock,
  two secrets during rotation, every webhook-id once. The tenant comes from the URL's
  connection, never from the body."
- "A rejection is one task per submission and a paused collection case, in the same
  transaction as the status (outbox), so nothing is ever half-done."
