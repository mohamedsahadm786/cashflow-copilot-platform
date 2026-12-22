"""The "needs a person" inbox (phase 3.9): why each item waits, and what to do about it.

    reason = email_reason(action, details, classification)   # one email in the inbox
    advice = task_advice(kind, details, title)                # one open ar_task

**Nothing is hidden** (the 3.8 finding: the classifier's one live miss sent a real
customer's query to spam). The inbox lists every email a person must look at:

- `needs_review` emails, with the reason written in the email's own audit row where it
  happened (no second copy that could drift): the sender gate (`email.sender_unverified` →
  `unverified_sender`), the classifier (`email.classification_failed`: a schema failure after
  the repair, a provider refusal, the budget spent, the provider down → `classifier_refused`),
  the extractor or the grounding check (`email.facts_rejected` → `facts_rejected`), the size
  limit (`email.rejected_too_large` → `too_large`);
- `spam` emails (still `classified`: the pipeline stops for them), so a person can see a
  real customer wrongly put there;

and every open `ar_tasks` row (manual actions incl. `mailbox_reauth_required`, e-invoice
tasks, saga failures, unmatched cash), with one sentence of what to do. Codes, not free
text: the inbox shows the email's subject and sender (plain text, labelled untrusted) but
never its body; the body has its own audited view.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# The audit actions that put an email in `needs_review`, and the inbox's word for each.
REVIEW_ACTIONS: Mapping[str, str] = {
    "email.sender_unverified": "unverified_sender",
    "email.classification_failed": "classifier_refused",
    "email.facts_rejected": "facts_rejected",
    "email.rejected_too_large": "too_large",
}
SPAM = "spam"
UNKNOWN = "needs_review"  # a needs_review email whose audit row is missing (never seen)

EMAIL_ADVICE: Mapping[str, str] = {
    "unverified_sender": (
        "Check who sent it (call the customer on a number you already have). If the sender "
        "is a real contact, add them to the customer's contacts in the ERP: the next sync "
        "re-checks this email (if it is under 30 days old) and closes this task."
    ),
    "classifier_refused": (
        "The classifier gave no valid answer. Read the original and handle it by hand "
        "(open a dispute, log the remittance, or reply)."
    ),
    "facts_rejected": (
        "The facts read from it did not match the email (an invoice number or amount that "
        "isn't written there), or could not be read. Read the original and handle it by hand."
    ),
    "too_large": "Too large to read here. Open it in the mailbox itself.",
    SPAM: (
        "Sorted as spam, so nothing was done with it. If it is a real customer's email, "
        "handle it by hand; if it is spam or phishing, leave it."
    ),
    UNKNOWN: "Read the original and handle it by hand.",
}

# Task reasons (`ar_tasks.details.reason`) and what a person does about each.
TASK_ADVICE: Mapping[str, str] = {
    "unverified_sender": EMAIL_ADVICE["unverified_sender"],
    "email_too_large": EMAIL_ADVICE["too_large"],
    "mailbox_reauth_required": (
        "The mailbox's authorization expired or was revoked. A tenant admin reconnects it "
        "(make gmail-connect); mail waits in the mailbox meanwhile."
    ),
    "mailbox_history_expired": (
        "The mailbox's sync history expired. Check the mailbox for mail received in the "
        "window named in the task: it may not have been fetched."
    ),
    "unknown_bank_account": (
        "A bank file came for an account we don't know. Add the account in Settings → Bank "
        "accounts if it is yours, then load the file again."
    ),
    "einvoice_rejected": (
        "The ASP rejected the credit note's e-invoice. Fix the credit note in the ERP and "
        "resubmit it; the dispute stays open until it is accepted."
    ),
    # 4.3: the ASP rejected one of our invoices (MLS RE).
    "invoice_einvoice_rejected": (
        "The ASP rejected this invoice's e-invoice (the reason is in the title). Fix the"
        " invoice in the ERP (e.g. the buyer's TRN), then resend it (make einvoice-submit)."
        " Reminders for the invoice are paused until a resubmission is accepted."
    ),
    "einvoice_no_status": (
        "No e-invoice status after 48 hours. Check the credit note's status with the ASP."
    ),
    "no_recipient": (
        "No allowlisted contact to reply to. Add the customer's contact, then reply by hand."
    ),
    "not_sendable": (
        "The approved reply could not be sent from here. Send it by hand or connect a "
        "mailbox that can send."
    ),
    "saga_create_refused": "The ERP refused the credit note. Decide the dispute again.",
    # 4.1: collections.
    "collection_call_customer": (
        "The reminders for this invoice have ended (+45 days). Call the customer's finance"
        " team, agree a payment date, and note it on the case."
    ),
    "collection_no_contact": (
        "No allowlisted AR / finance contact for this customer, so no reminder was drafted."
        " Add the contact in the ERP (or the customer's master data); the case resumes."
    ),
    "collection_promise_unverified": (
        "A promise to pay named no date we could find in the email. Reminders are paused 7"
        " days: read the email and confirm the date with the customer."
    ),
    "saga_create_unknown": (
        "The ERP did not answer: the credit note may or may not exist there. Look it up in "
        "the ERP by the dispute number before doing anything; never create a second one."
    ),
    "above_every_limit": (
        "Above every approval limit in this company. Handle it in the ERP under your "
        "delegation of authority."
    ),
    # Kinds whose details carry a sentence instead of a code (the matcher's own words).
    "unmatched_cash": (
        "Match the payment by hand in the review queue (Unmatched tab), or ask the payer "
        "what it is for."
    ),
    # 4.0: a large open CRM deal pauses reminders to the customer (cashflow.crm.holds).
    "sales_hold": (
        "Reminders to this customer are paused while the deal is open. Confirm with the "
        "account owner named in the task, then release the hold if collections may go on "
        "(controller or tenant admin). It also ends by itself when the deal closes."
    ),
    "check_deal_currency": (
        "The deal is not in AED, so no automatic sales hold was set. Check the amount in "
        "AED with the account owner, and pause reminders by hand if it is a large deal."
    ),
}
CODE = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
SAGA_PREFIX = "saga_"
SAGA_ADVICE = (
    "A step after the credit note failed. The credit note is NOT reversed: check it in the "
    "ERP by the dispute number and finish the remaining step by hand."
)


@dataclass(frozen=True, slots=True)
class EmailReason:
    code: str  # unverified_sender | classifier_refused | facts_rejected | too_large | spam
    detail: str | None  # the step's own code (e.g. SchemaError, facts_not_in_email)
    advice: str


def email_reason(
    action: str | None, details: Mapping[str, Any] | None, classification: str | None
) -> EmailReason:
    """Why one inbox email waits: its latest review audit row, else its class (spam)."""
    code = REVIEW_ACTIONS.get(action or "")
    if code is None:
        code = SPAM if classification == SPAM else UNKNOWN
    raw = (details or {}).get("reason")
    # The gate's and the size limit's own reason only repeats the code.
    detail = None if raw in (None, "unverified_sender", "email_too_large") else str(raw)[:200]
    return EmailReason(code, detail, EMAIL_ADVICE[code])


def task_reason(kind: str, details: Mapping[str, Any]) -> str:
    """The task's reason code. The above-limit task (1.4b) names none, so it gets one; a
    reason that is a sentence (the matcher's, 1.x) is not a code, so the kind stands in."""
    reason = details.get("reason")
    if isinstance(reason, str) and CODE.match(reason):
        return reason
    if "subject_type" in details and "amount" in details:
        return "above_every_limit"
    return kind


def task_detail(details: Mapping[str, Any]) -> str | None:
    """A reason written as a sentence (shown under the code), else None."""
    reason = details.get("reason")
    if isinstance(reason, str) and reason and not CODE.match(reason):
        return reason[:300]
    return None


def task_advice(kind: str, details: Mapping[str, Any], title: str) -> str:
    """One sentence of what to do; the task's own title when nothing better is known."""
    reason = task_reason(kind, details)
    if reason in TASK_ADVICE:
        return TASK_ADVICE[reason]
    if reason.startswith(SAGA_PREFIX):
        return SAGA_ADVICE
    return title
