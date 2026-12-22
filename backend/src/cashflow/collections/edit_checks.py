"""The code checks on a person's edit of a draft (Demo 4 finding 4, 2 Dec 2026).

    issues = await edit_issues(session, message)     # [] = the edit may be approved

A model's reminder draft passes 4.1's checks before a person sees it; until now a person's
edit of it (or of a dispute's reply) passed nothing, and in the walkthrough an accidental
edit doubled a sentence that the second approver didn't notice. Now:

- **a collection reminder**: the full 4.1 checker (`check_draft`: facts exact, language,
  required elements, forbidden content, length, tone) with the facts **as of the day the
  draft was made** (its days overdue), against the tenant's IBANs and domains;
- **a dispute's reply** (3.7's reviewed template): facts exact against what the drafted
  text holds, forbidden content, foreign links, addresses and IBANs, length;
- both: a sentence repeated by the edit (`repeated_text`).

Only what the edit **introduced** counts (`check_edit`). Called by the API for the screen
(`approve_blocked_reason`, `edit_issues`) and by `outbound.approve_message`, the guard.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.collections.cadence import Step
from cashflow.collections.case import prepare, tenant_domains, uae_date
from cashflow.collections.checks import Issue, ReplyRules, check_edit
from cashflow.db.models.access import Tenant
from cashflow.db.models.actions import OutboundMessage
from cashflow.db.models.cash import TenantBankAccount
from cashflow.db.models.collections import CollectionCase, CollectionDraft

ISSUE_TEXT = {
    "repeated_text": "a sentence is repeated",
    "too_long": "too long",
    "language_mismatch": "not in the customer's language",
    "amount_not_in_facts": "an amount that isn't the invoice's",
    "number_not_in_facts": "a number that isn't in the facts",
    "invoice_not_in_facts": "another invoice number",
    "date_not_in_facts": "a date that isn't the invoice's",
    "iban_not_tenant": "an IBAN that isn't ours",
    "forbidden_email_address": "an email address outside our domain",
    "forbidden_link": "a link outside our domain",
    "missing_invoice_number": "the invoice number is missing",
    "missing_amount": "the open amount is missing",
    "missing_due_date": "the due date is missing",
    "missing_payment_details": "our IBAN is missing",
    "tone_too_strong": "too strong for this step",
    "tone_final_missing": "a final notice must say it is final",
    "tone_next_step_missing": "a final notice must say a member of our team will contact them",
}


def issues_text(issues: list[Issue]) -> str:
    """ "a sentence is repeated: “please contact us …”; an amount …" (plain text)."""
    parts = []
    for i in issues:
        what = ISSUE_TEXT.get(i.code)
        if what is None and i.code.startswith("forbidden_"):
            what = f"forbidden wording ({i.code.removeprefix('forbidden_').replace('_', ' ')})"
        parts.append(f"{what or i.code}: “{i.detail}”")
    return "; ".join(parts)


async def edit_issues(s: AsyncSession, m: OutboundMessage) -> list[Issue]:
    """What the edit of `m` broke ([] when it was never edited)."""
    if m.edited_by is None or m.original_body is None or m.original_subject is None:
        return []
    original = (m.original_subject, m.original_body)
    edited = (m.subject, m.body)
    made_on = uae_date(m.created_at)
    if made_on is None:  # pragma: no cover - created_at has a server default
        raise LookupError(f"outbound message {m.id} has no created_at")
    if m.collection_case_id is not None:
        draft = (
            await s.execute(select(CollectionDraft).where(CollectionDraft.message_id == m.id))
        ).scalar_one_or_none()
        case = await s.get(CollectionCase, m.collection_case_id)
        if draft is not None and case is not None:
            prepared = await prepare(s, case, Step(draft.step), made_on)
            if prepared is not None:
                return check_edit(
                    original, edited, reminder=(prepared.facts.language, prepared.rules)
                )
    ibans = list(await s.scalars(select(TenantBankAccount.iban)))
    rules = ReplyRules(
        ibans=ibans,
        year=made_on.year,
        domains=await tenant_domains(s),
        invoice_pattern=(await s.execute(select(Tenant.invoice_number_pattern))).scalar_one(),
    )
    return check_edit(original, edited, reply=rules)
