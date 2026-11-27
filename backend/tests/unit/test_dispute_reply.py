"""The dispute reply's fixed templates and the decision checks (phase 3.7): no model, every
value ours, amounts formatted, the language chosen by rule; a decision re-checked against
today's numbers."""

from __future__ import annotations

import ast
import inspect
from decimal import Decimal

import pytest

from cashflow.db.enums import DecidedAction, Language, ReplyLanguage
from cashflow.disputes import reply
from cashflow.disputes.decisions import check_decision
from cashflow.disputes.reply import ReplyFacts, money, render_reply, reply_language

FACTS = ReplyFacts(
    contact_name="Ravi Menon",
    dispute_ref="D-2026-0001",
    invoice_number="INV-2026-0076",
    credit_note_number="RINV/2026/00001",
    amount=Decimal("24085"),
    seller_name="Rimalcrest Distribution LLC",
)


def test_english_reply_names_the_dispute_the_credit_note_and_the_amount() -> None:
    r = render_reply(FACTS, ReplyLanguage.EN)
    assert r.subject == "Credit note RINV/2026/00001 for dispute D-2026-0001"
    assert "Dear Ravi Menon," in r.body
    assert "credit note RINV/2026/00001 for AED 24,085.00 against invoice INV-2026-0076" in r.body
    assert r.body.rstrip().endswith("Rimalcrest Distribution LLC")
    assert r.template == "credit_note_reply@v1" and r.language is ReplyLanguage.EN


def test_arabic_reply_keeps_the_numbers_exact() -> None:
    r = render_reply(FACTS, ReplyLanguage.AR)
    assert r.subject == "إشعار دائن RINV/2026/00001 بخصوص النزاع D-2026-0001"
    assert "24,085.00 درهم إماراتي" in r.body
    assert "INV-2026-0076" in r.body and "D-2026-0001" in r.body
    assert "Dear" not in r.body


def test_bilingual_reply_has_both_english_first() -> None:
    r = render_reply(FACTS, ReplyLanguage.BILINGUAL)
    en, ar = r.body.split(reply.SEPARATOR)
    assert en == render_reply(FACTS, ReplyLanguage.EN).body
    assert ar == render_reply(FACTS, ReplyLanguage.AR).body
    assert r.subject.startswith("Credit note") and "إشعار دائن" in r.subject


@pytest.mark.parametrize(
    ("amount", "text"),
    [
        (Decimal("4299"), "4,299.00"),
        (Decimal("0.5"), "0.50"),
        (Decimal("1234567.891"), "1,234,567.89"),
        (Decimal("3600.00"), "3,600.00"),
    ],
)
def test_amounts_have_separators_and_two_decimals(amount: Decimal, text: str) -> None:
    assert money(amount) == text


@pytest.mark.parametrize(
    ("email", "contact", "customer", "expected"),
    [
        ("mixed", Language.EN, Language.EN, ReplyLanguage.BILINGUAL),
        ("ar", None, Language.EN, ReplyLanguage.AR),  # the customer wrote in Arabic
        ("en", Language.AR, Language.AR, ReplyLanguage.EN),
        (None, Language.AR, Language.EN, ReplyLanguage.AR),  # no email: the contact's
        (None, None, Language.AR, ReplyLanguage.AR),  # else the customer's
    ],
)
def test_language_rule(
    email: str | None, contact: Language | None, customer: Language, expected: ReplyLanguage
) -> None:
    assert reply_language(email, contact, customer) is expected


def test_the_reply_module_never_imports_a_model() -> None:
    tree = ast.parse(inspect.getsource(reply))
    imported = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    }
    assert not any(m.startswith(("cashflow.llm", "anthropic", "openai")) for m in imported)


def test_an_empty_contact_name_still_greets() -> None:
    r = render_reply(
        ReplyFacts("  ", "D-1", "INV-2026-0001", "CN-1", Decimal("1"), "S"), ReplyLanguage.EN
    )
    assert r.body.startswith("Dear Customer,")


# ------------------------------------------------------------------ decision checks
FULL, PARTIAL = DecidedAction.FULL_CREDIT, DecidedAction.PARTIAL_CREDIT


@pytest.mark.parametrize(
    ("action", "amount", "claimed", "open_amount", "ok"),
    [
        (PARTIAL, Decimal("3000.00"), Decimal("3600.00"), Decimal("37380.00"), True),
        (FULL, Decimal("3600.00"), Decimal("3600.00"), Decimal("37380.00"), True),
        (FULL, Decimal("3000.00"), Decimal("3600.00"), Decimal("37380.00"), False),  # not all
        (PARTIAL, Decimal("4000.00"), Decimal("3600.00"), Decimal("37380.00"), False),  # > claim
        (PARTIAL, Decimal("500.00"), None, Decimal("400.00"), False),  # > open amount
        (PARTIAL, Decimal("400.00"), None, Decimal("400.00"), True),  # no claim named
        (PARTIAL, None, None, Decimal("400.00"), False),  # a credit needs an amount
        (PARTIAL, Decimal("10.00"), None, None, False),  # no invoice
        (DecidedAction.REJECT_CLAIM, None, Decimal("3600.00"), Decimal("1.00"), True),
        (DecidedAction.REQUEST_EVIDENCE, Decimal("5.00"), None, None, False),  # no amount
    ],
)
def test_check_decision(
    action: DecidedAction,
    amount: Decimal | None,
    claimed: Decimal | None,
    open_amount: Decimal | None,
    ok: bool,
) -> None:
    errors = check_decision(action, amount, claimed=claimed, open_amount=open_amount)
    assert (errors == []) is ok, errors
