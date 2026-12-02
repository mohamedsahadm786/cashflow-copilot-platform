"""The reviewed reminder templates, English and Arabic, one per step (phase 4.1; no model).

    subject, body = render(facts)        # collection_template@v2

Used when the model's draft fails a code check (`cashflow.collections.checks`) or the model
can't answer: the case still gets a correct reminder, and the case records why
(`fallback_reason`). Every value comes from the checked facts; a unit test runs every
template through the same checks the model's drafts must pass, for every step and language.

The wording follows the approved tones: friendly (pre-due and step 1), firm (step 2),
final (step 3: says it is the final notice and names the next step, a member of our team
will contact them; still no threats, no legal language, no
charges, no discounts). Amounts are written `AED 24,085.00` in English and
`24,085.00 درهم إماراتي` in Arabic (Western digits, as the 3.7 reply); dates `16 October
2026` / `16 أكتوبر 2026`.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from cashflow.collections.cadence import Step
from cashflow.collections.checks import MONTHS_AR, MONTHS_EN
from cashflow.collections.facts import ReminderFacts

# v2 (phase 4.2's finding, with `collection_reminder@v2`): the final notice names the next
# step (a member of our team will contact them). v1 was the same text without that sentence.
TEMPLATE = "collection_template@v2"


def en_date(d: dt.date) -> str:
    return f"{d.day} {MONTHS_EN[d.month - 1].capitalize()} {d.year}"


def ar_date(d: dt.date) -> str:
    return f"{d.day} {MONTHS_AR[d.month - 1]} {d.year}"


def en_amount(currency: str, amount: Decimal) -> str:
    return f"{currency} {amount:,.2f}"


def ar_amount(currency: str, amount: Decimal) -> str:
    name = "درهم إماراتي" if currency == "AED" else currency
    return f"{amount:,.2f} {name}"


def _en(f: ReminderFacts) -> tuple[str, str]:
    hello = f"Dear {f.contact_name}," if f.contact_name else "Dear Accounts Payable team,"
    who = f" at {f.customer_name}" if f.customer_name and f.contact_name else ""
    amount, due = en_amount(f.currency, f.open_amount), en_date(f.due_date)
    pay = (
        f"Please pay by bank transfer to {f.seller_name}, IBAN {f.iban}, quoting "
        f"{f.invoice_number} as the reference."
    )
    sign = f"Kind regards,\nAccounts Receivable\n{f.seller_name}"
    if f.step is Step.PRE_DUE:
        subject = f"Upcoming due date: invoice {f.invoice_number}"
        text = (
            f"This is a courtesy note that invoice {f.invoice_number}, for {amount}, falls due"
            f" on {due}. {pay} If payment is already on its way, thank you."
        )
    elif f.step is Step.FRIENDLY:
        subject = f"Payment reminder: invoice {f.invoice_number}"
        text = (
            f"We hope all is well{who}. Our records show that invoice {f.invoice_number},"
            f" due on {due}, still has {amount} open. {pay} If you have already paid,"
            " thank you, and please ignore this reminder."
        )
    elif f.step is Step.FIRM:
        subject = f"Second reminder: invoice {f.invoice_number} is past due"
        text = (
            f"Invoice {f.invoice_number} was due on {due} and {amount} remains unpaid. {pay}"
            " Please arrange payment, or reply to let us know when it will be made. If there"
            " is a problem with the invoice, tell us and we will look into it."
        )
    else:
        subject = f"Final notice: invoice {f.invoice_number}"
        text = (
            f"This is our final notice for invoice {f.invoice_number}. It was due on {due},"
            f" and {amount} is still outstanding. {pay} Please settle it, or contact us"
            " today so we can agree a payment date. If we don't hear from you, a member of"
            " our team will contact you to discuss it. If there is a problem with the"
            " invoice, please tell us."
        )
    return subject, f"{hello}\n\n{text}\n\n{sign}"


def _ar(f: ReminderFacts) -> tuple[str, str]:
    hello = (
        f"السيد/السيدة {f.contact_name} المحترم/ة،"
        if f.contact_name
        else "السادة قسم الحسابات الدائنة المحترمين،"
    )
    amount, due = ar_amount(f.currency, f.open_amount), ar_date(f.due_date)
    pay = (
        f"يرجى السداد بتحويل بنكي إلى {f.seller_name}، رقم الآيبان {f.iban}، مع ذكر رقم"
        f" الفاتورة {f.invoice_number} كمرجع للتحويل."
    )
    sign = f"مع خالص التحية،\nقسم الحسابات المدينة\n{f.seller_name}"
    if f.step is Step.PRE_DUE:
        subject = f"تذكير بموعد استحقاق الفاتورة {f.invoice_number}"
        text = (
            f"نود تذكيركم بأن الفاتورة رقم {f.invoice_number} بمبلغ {amount} تستحق بتاريخ"
            f" {due}. {pay} وإذا كان السداد قيد التنفيذ، فنشكركم على ذلك."
        )
    elif f.step is Step.FRIENDLY:
        subject = f"تذكير بالسداد: الفاتورة {f.invoice_number}"
        text = (
            f"نأمل أن تكونوا بخير. تشير سجلاتنا إلى أن الفاتورة رقم {f.invoice_number} التي"
            f" استحقت بتاريخ {due} لا يزال عليها مبلغ {amount} غير مسدد. {pay} وإذا كنتم قد"
            " سددتم المبلغ بالفعل، فنشكركم ونرجو تجاهل هذا التذكير."
        )
    elif f.step is Step.FIRM:
        subject = f"تذكير ثانٍ: الفاتورة {f.invoice_number} متجاوزة موعد الاستحقاق"
        text = (
            f"استحقت الفاتورة رقم {f.invoice_number} بتاريخ {due} ولا يزال مبلغ {amount} غير"
            f" مسدد. {pay} نرجو ترتيب السداد أو إبلاغنا بموعده. وإذا كانت هناك مشكلة في"
            " الفاتورة، فيرجى إعلامنا لنتابعها."
        )
    else:
        subject = f"إشعار نهائي: الفاتورة {f.invoice_number}"
        text = (
            f"هذا إشعار نهائي بخصوص الفاتورة رقم {f.invoice_number} التي استحقت بتاريخ {due}،"
            f" ولا يزال مبلغ {amount} مستحقاً. {pay} نرجو السداد أو التواصل معنا اليوم للاتفاق"
            " على موعد السداد. وإذا لم يصلنا ردكم، فسيتواصل معكم أحد أعضاء فريقنا لمناقشة"
            " الأمر. وإذا كانت هناك مشكلة في الفاتورة، فيرجى إعلامنا."
        )
    return subject, f"{hello}\n\n{text}\n\n{sign}"


def render(f: ReminderFacts) -> tuple[str, str]:
    """(subject, body) of the step's template in the facts' language."""
    if f.step is Step.CALL:
        raise ValueError("the call step has no email")
    return _ar(f) if f.language == "ar" else _en(f)
