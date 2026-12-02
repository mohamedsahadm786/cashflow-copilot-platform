"""Demo 4 finding 4 (2 Dec 2026): a person's edit passes the same code checks as a draft.

The running example: Al Noor's INV-2026-0076, AED 24,085.00, due 16 Oct 2026, the final
notice. In the walkthrough an accidental edit doubled a sentence ("…help resolve it. please
contact us…") and the second approver didn't notice.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from cashflow.collections.cadence import Step
from cashflow.collections.checks import ReplyRules, Rules, check_edit, repeated_text
from cashflow.collections.edit_checks import issues_text
from cashflow.collections.facts import build_facts

IBAN = "AE070330000110123456001"
FACTS = build_facts(
    seller_name="Rimalcrest Distribution LLC",
    customer_name="Al Noor Medical Supplies",
    contact_name="Maryam Haddad",
    invoice_number="INV-2026-0076",
    issue_date=dt.date(2026, 9, 16),
    due_date=dt.date(2026, 10, 16),
    currency="AED",
    open_amount=Decimal("24085.00"),
    invoice_total=Decimal("24085.00"),
    today=dt.date(2026, 11, 15),
    step=Step.FINAL_NOTICE,
    language="en",
    relationship_tier=None,
    iban=IBAN,
    bank_label=None,
)
RULES = Rules(FACTS, [IBAN], ["rimalcrest-distribution.example.com"])
SUBJECT = "Final notice: INV-2026-0076"
BODY = (
    "Dear Maryam Haddad,\n\nThis is our final notice for invoice INV-2026-0076, due on 16"
    " October 2026. AED 24,085.00 is still outstanding. Please pay by bank transfer to IBAN"
    f" {IBAN}. If anything is unclear, please contact us to help resolve it.\n\n"
    "Accounts Receivable\nRimalcrest Distribution LLC"
)


def reminder(body: str, subject: str = SUBJECT) -> list[str]:
    return [i.code for i in check_edit((SUBJECT, BODY), (subject, body), reminder=("en", RULES))]


def test_a_clean_edit_passes() -> None:
    assert reminder(BODY + "\nThank you.") == []
    assert reminder(BODY.replace("Dear Maryam Haddad", "Dear Ms Haddad")) == []


def test_the_walkthrough_doubled_sentence_is_caught() -> None:
    doubled = BODY.replace(
        "help resolve it.", "help resolve it. please contact us to help resolve it."
    )
    assert reminder(doubled) == ["repeated_text"]


def test_facts_forbidden_content_required_elements_and_length() -> None:
    assert "amount_not_in_facts" in reminder(BODY.replace("24,085.00", "20,000.00"))
    assert "missing_amount" in reminder(BODY.replace("AED 24,085.00 is", "The balance is"))
    assert "forbidden_legal" in reminder(BODY + "\nOtherwise our lawyers will act.")
    assert "forbidden_discount" in reminder(BODY + "\nPay this week for a 5% discount.")
    assert "iban_not_tenant" in reminder(BODY.replace(IBAN, "AE990330000110999999001"))
    assert "forbidden_link" in reminder(BODY + "\nPay at https://pay-now.example.net/x")
    assert "too_long" in reminder(BODY + "\n" + "Thank you for your business. " * 60)
    assert "tone_final_missing" in reminder(
        BODY.replace("our final notice", "a reminder"), subject="Reminder: INV-2026-0076"
    )


def test_only_what_the_edit_introduced_counts() -> None:
    """An issue the drafted text already had (a fact that drifted since) is not the
    editor's doing; the same check on both texts cancels it."""
    drifted = BODY.replace("still outstanding.", "still outstanding, 31 days after its due date.")
    issues = check_edit((SUBJECT, drifted), (SUBJECT, drifted + "\nThank you."),
                        reminder=("en", RULES))  # fmt: skip
    assert issues == []


def test_a_dispute_reply_edit_is_checked_against_its_own_draft() -> None:
    subject = "Credit note for INV-2026-0076"
    body = (
        "Dear Dr. Sabbagh,\n\nWe have issued credit note RINV/2026/00001 for AED 1,200.00"
        " against invoice INV-2026-0076.\n\nAccounts Receivable"
    )
    rules = ReplyRules(ibans=[IBAN], year=2026, domains=["rimalcrest-distribution.example.com"])

    def reply(edited: str) -> list[str]:
        return [i.code for i in check_edit((subject, body), (subject, edited), reply=rules)]

    assert reply("Dear Dr. Sabbagh, edited.") == []  # 3.9's test edit: shorter is fine
    assert reply(body.replace("1,200.00", "12,000.00")) == ["amount_not_in_facts"]
    assert reply(body.replace("INV-2026-0076", "INV-2026-0077")) == ["invoice_not_in_facts"]
    assert reply(body + "\nNo interest will be waived.") == [
        "forbidden_charges",
        "forbidden_discount",
    ]
    assert reply(body + "\nWrite to billing@evil.example.com.") == ["forbidden_email_address"]
    sentence = "Please contact us if anything is unclear about this credit note."
    assert reply(f"{body}\n{sentence} {sentence}") == ["repeated_text"]


def test_repeated_text_ignores_short_lines_and_repeats_the_draft_had() -> None:
    assert repeated_text("Thanks.", "Thanks. Thanks.") == []
    line = "Please quote the invoice number when you pay."
    assert repeated_text(f"{line} {line}", f"{line} {line}") == []
    assert [i.code for i in repeated_text(line, f"{line}\n{line}")] == ["repeated_text"]


def test_the_reason_is_plain_words() -> None:
    issues = check_edit(
        (SUBJECT, BODY),
        (
            SUBJECT,
            BODY.replace(
                "help resolve it.", "help resolve it. please contact us to help resolve it."
            ),
        ),
        reminder=("en", RULES),
    )
    assert issues_text(issues).startswith("a sentence is repeated: “please contact us")


def test_an_edit_that_drops_the_next_step_is_caught() -> None:
    """collection_reminder@v2: a final notice names the next step; an edit can't remove it
    (a v1 draft that never had it is not the editor's doing: only what the edit introduced)."""
    nxt = " If we don't hear from you, a member of our team will contact you to discuss it."
    v2 = BODY.replace("to help resolve it.", "to help resolve it." + nxt)
    issues = check_edit((SUBJECT, v2), (SUBJECT, v2.replace(nxt, "")), reminder=("en", RULES))
    assert [i.code for i in issues] == ["tone_next_step_missing"]
    assert "will contact them" in issues_text(issues)
