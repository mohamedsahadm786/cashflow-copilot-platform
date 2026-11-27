"""The reply to a customer once their credit note is issued: a **fixed template, no model**
(phase 3.7, approved 27 Nov 2026).

    rendered = render_reply(ReplyFacts(...), ReplyLanguage.AR)

**Why no model.** The message says one thing that must be exactly right: which credit note,
for how much, against which invoice, under which dispute number. Every one of those comes
from our own rows (the credit note the ERP created, master data); a template filled by
code can't misstate an amount, can't be steered by the customer's email (none of its text
is used), costs nothing, and replays identically. A model would add risk and no value to a
three-sentence confirmation. Drafting with a model is for collections (tone per stage,
phase 4), where the wording is the point.

**Language** (`reply_language`): the language the customer wrote in, when we know it (the
dispute email's `language`: `mixed` → both, in one message, English first); otherwise the
contact's preferred language, else the customer's (master data).

Amounts: `AED 4,299.00` in English and `4,299.00 درهم إماراتي` in Arabic (Western digits, as
UAE invoices print them). Every value is ours; the contact's name comes from master data.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from cashflow.db.enums import Language, ReplyLanguage

TEMPLATE = "credit_note_reply@v1"
SEPARATOR = "\n\n— — —\n\n"

_EN_SUBJECT = "Credit note {number} for dispute {ref}"
_EN_BODY = """Dear {name},

Thank you for contacting us about dispute {ref} on invoice {invoice}.

We have issued credit note {number} for AED {amount} against invoice {invoice}. It reduces \
the amount due on that invoice; no action is needed from you.

If you have any questions, please reply to this email and quote {ref}.

Kind regards,
Accounts Receivable
{seller}"""

_AR_SUBJECT = "إشعار دائن {number} بخصوص النزاع {ref}"
_AR_BODY = """السيد/السيدة {name} المحترم/ة،

شكرًا لتواصلكم معنا بخصوص النزاع رقم {ref} المتعلق بالفاتورة {invoice}.

لقد أصدرنا الإشعار الدائن رقم {number} بمبلغ {amount} درهم إماراتي على الفاتورة {invoice}، \
ويُخفِّض المبلغ المستحق على هذه الفاتورة، ولا يلزم أي إجراء من طرفكم.

لأي استفسار، يُرجى الرد على هذه الرسالة مع ذكر الرقم {ref}.

مع خالص التحية،
قسم الذمم المدينة
{seller}"""


@dataclass(frozen=True, slots=True)
class ReplyFacts:
    contact_name: str
    dispute_ref: str
    invoice_number: str
    credit_note_number: str
    amount: Decimal
    seller_name: str


@dataclass(frozen=True, slots=True)
class Rendered:
    subject: str
    body: str
    language: ReplyLanguage
    template: str = TEMPLATE


def money(amount: Decimal) -> str:
    """`4,299.00`: thousands separators, always 2 decimals."""
    return f"{amount.quantize(Decimal('0.01')):,.2f}"


def reply_language(
    email_language: str | None, contact_language: Language | None, customer_language: Language
) -> ReplyLanguage:
    if email_language == "mixed":
        return ReplyLanguage.BILINGUAL
    if email_language in ("en", "ar"):
        return ReplyLanguage(email_language)
    return ReplyLanguage((contact_language or customer_language).value)


def render_reply(facts: ReplyFacts, language: ReplyLanguage) -> Rendered:
    values = {
        "name": facts.contact_name.strip() or "Customer",
        "ref": facts.dispute_ref,
        "invoice": facts.invoice_number,
        "number": facts.credit_note_number,
        "amount": money(facts.amount),
        "seller": facts.seller_name,
    }
    en = (_EN_SUBJECT.format(**values), _EN_BODY.format(**values))
    ar = (_AR_SUBJECT.format(**values), _AR_BODY.format(**values))
    if language is ReplyLanguage.EN:
        subject, body = en
    elif language is ReplyLanguage.AR:
        subject, body = ar
    else:
        subject, body = f"{en[0]} | {ar[0]}", en[1] + SEPARATOR + ar[1]
    return Rendered(subject, body, language)
