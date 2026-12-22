"""Each company's own invoice number format (fix list P2-17): inferring it from the ERP's
numbers, checking an admin's format, reading the written variants of a number as the
tenant's canonical one, and the scans that used to hard-code `INV-\\d{4}-\\d{4}` (cash
matching, the reminder checks, the dispute agent's invoice tools). No I/O.

The email extractor's side (the schema, `fit`, the grounding scan) is in
`test_mail_extract.py`."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from cashflow.collections.cadence import Step
from cashflow.collections.checks import ReplyRules, Rules, check_draft, check_edit
from cashflow.collections.facts import build_facts
from cashflow.disputes.tools import DisputeTools
from cashflow.invoices.numbering import (
    DEFAULT_PATTERN,
    clean_pattern,
    example_number,
    infer_pattern,
    normalise_to_tenant,
    numbers_in,
    pattern_problem,
    share_fitting,
    tenant_shape,
    without_numbers,
)
from cashflow.matching.clean import find_invoice_refs

ODOO = r"INV/\d{4}/\d{5}"
ODOO_NUMBERS = [f"INV/2026/{n:05d}" for n in range(1, 11)]
CORPUS_NUMBERS = [f"INV-2026-{n:04d}" for n in range(1, 101)]


# ------------------------------------------------------------------ inferring the format
def test_odoo_numbers_give_odoo_s_format() -> None:
    assert infer_pattern(ODOO_NUMBERS) == ODOO
    assert infer_pattern(["INV/2026/00001"]) == ODOO  # a new company's first invoice


def test_the_default_numbers_give_the_default_format_exactly() -> None:
    assert infer_pattern(CORPUS_NUMBERS) == DEFAULT_PATTERN
    assert infer_pattern(["INV-2026-0076"]) == DEFAULT_PATTERN


def test_other_shapes_are_written_as_regexes() -> None:
    assert infer_pattern(["s.2026.0001", "S.2026.0002"]) == r"S\.\d{4}\.\d{4}"
    assert infer_pattern(["FAC000123", "FAC000124"]) == r"FAC\d{6}"
    assert infer_pattern(["2026/INV+7"]) == r"\d{4}/INV\+\d{1}"


@pytest.mark.parametrize(
    "numbers",
    [
        ODOO_NUMBERS[:5] + CORPUS_NUMBERS[:5],  # 50/50
        ODOO_NUMBERS[:7] + CORPUS_NUMBERS[:3],  # 70%: under 80%
        [],
        ["", "  "],
        ["DRAFT", "DRAFT", "DRAFT"],  # letters only: not a number format
        ["ABC", "ABD", "ABE"],
    ],
    ids=["mixed-50-50", "70-percent", "empty", "blank", "letters-only", "letters-differ"],
)
def test_no_clear_format_gives_none(numbers: list[str]) -> None:
    assert infer_pattern(numbers) is None


def test_eighty_percent_is_enough() -> None:
    assert infer_pattern(ODOO_NUMBERS[:8] + CORPUS_NUMBERS[:2]) == ODOO


def test_share_fitting() -> None:
    assert share_fitting(ODOO_NUMBERS, DEFAULT_PATTERN) == 0.0
    assert share_fitting(CORPUS_NUMBERS, DEFAULT_PATTERN) == 1.0
    assert share_fitting([], DEFAULT_PATTERN) == 1.0  # no invoices: nothing to correct


# ------------------------------------------------------------------ an admin's format
@pytest.mark.parametrize(
    ("pattern", "why"),
    [
        ("", "empty"),
        ("INV[", "not a valid regular expression"),
        ("INV" + r"\d" * 50, "longer than 100"),
        (r"\d*", "fits an empty number"),
        ("(INV)?", "fits an empty number"),
        (r"(?=INV)INV\d{4}", "lookarounds"),
        (r"(?<!X)INV\d{4}", "lookarounds"),
        (r"(?i)inv\d{4}", "lookarounds"),
        (r"(?P<y>\d{4})", "lookarounds"),
        (r"INV(\d)\1", "backreferences"),
        (r"inv/\d{4}", "capitals"),
    ],
    ids=[
        "empty",
        "bad-regex",
        "too-long",
        "empty-match",
        "optional-everything",
        "lookahead",
        "lookbehind",
        "flag-group",
        "named-group",
        "backreference",
        "lower-case",
    ],
)
def test_a_bad_admin_format_is_refused_with_the_reason(pattern: str, why: str) -> None:
    problem = pattern_problem(pattern)
    assert problem is not None and why in problem


@pytest.mark.parametrize(
    "pattern", [DEFAULT_PATTERN, ODOO, r"[A-Z]{2}-\d{6}", r"S\.\d{4}\.\d{3}", r"\d{8}"]
)
def test_a_good_admin_format_is_accepted(pattern: str) -> None:
    assert pattern_problem(pattern) is None


def test_anchors_and_spaces_are_dropped_before_saving() -> None:
    assert clean_pattern(r"  ^INV/\d{4}/\d{5}$ ") == ODOO
    assert clean_pattern(r"COST\$") == r"COST\$"  # an escaped dollar is part of the format


def test_the_prompt_example_is_invented_and_fixed() -> None:
    assert example_number(DEFAULT_PATTERN) == "INV-2026-0042"  # = v1's own example
    assert example_number(ODOO) == "INV/2026/00042"
    assert example_number(r"FAC\d{6}") == "FAC000042"
    assert example_number(r"[A-Z]{2}\d+") is None


# ------------------------------------------------------------------ variants
@pytest.mark.parametrize(
    ("pattern", "shape"),
    [
        (DEFAULT_PATTERN, ("INV", "-", 4)),
        (ODOO, ("INV", "/", 5)),
        (r"INV\/\d{4}\/\d{5}", ("INV", "/", 5)),
        (r"S\.\d{4}\.\d{3}", ("S", ".", 3)),
        (r"^INV-\d{4}-\d{4}$", ("INV", "-", 4)),
    ],
)
def test_the_prefix_year_serial_shapes(pattern: str, shape: tuple[str, str, int]) -> None:
    found = tenant_shape(pattern)
    assert found is not None and (found.prefix, found.sep, found.serial_digits) == shape


@pytest.mark.parametrize(
    "pattern", [r"INV-\d{4}/\d{5}", r"FAC\d{6}", r"[A-Z]{3}/\d{4}/\d{5}", r"INV_\d{4}_\d{4}"]
)
def test_other_formats_have_no_shape(pattern: str) -> None:
    assert tenant_shape(pattern) is None


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("INV/2026/00001", "INV/2026/00001"),
        ("inv/2026/00001", "INV/2026/00001"),
        ("INV 2026 00001", "INV/2026/00001"),
        ("INV-2026-00001", "INV/2026/00001"),
        ("INV.2026.00001", "INV/2026/00001"),
        ("INV202600001", "INV/2026/00001"),  # 4 + 5 digits: unambiguous
        ("2026/00001", "INV/2026/00001"),
        ("2026-00001", "INV/2026/00001"),
        ("INV/٢٠٢٦/00001", "INV/2026/00001"),  # Arabic-Indic digits
        ("INV2026000001", None),  # 4 + 6 digits: a mistyped serial or another document
        ("INV/2026/0001", None),  # a serial one digit short
        ("INV/26/00001", None),  # a 2-digit year
        ("INV/2026/00001/00002", None),  # two numbers, not one
        ("PO/2026/00001", None),
        ("INV00001", None),  # no year: a short serial, only cash matching resolves it
    ],
)
def test_variants_of_a_slash_format(written: str, read: str | None) -> None:
    assert normalise_to_tenant(written, ODOO) == read


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("inv-2026-0076", "INV-2026-0076"),
        (" INV 2026 0076 ", "INV-2026-0076"),
        ("INV/2026/0076", "INV-2026-0076"),
        ("INV20260076", "INV-2026-0076"),
        ("INV-2026-00761", None),
        ("INV-26-76", None),
    ],
)
def test_variants_of_the_default_format(written: str, read: str | None) -> None:
    assert normalise_to_tenant(written, DEFAULT_PATTERN) == read


def test_a_format_without_a_shape_counts_exact_numbers_only() -> None:
    assert normalise_to_tenant("fac000123", r"FAC\d{6}") == "FAC000123"
    assert normalise_to_tenant("FAC 000123", r"FAC\d{6}") == "FAC000123"  # spaces dropped
    assert normalise_to_tenant("FAC-000123", r"FAC\d{6}") is None


# ------------------------------------------------------------------ scans
def test_numbers_in_a_text_are_whole_tokens_of_the_format() -> None:
    text = "re: inv/2026/00007, INV/2026/00008 and INV/2026/000081; XINV/2026/00009"
    assert numbers_in(text, ODOO) == ["INV/2026/00007", "INV/2026/00008"]
    assert "2026" not in without_numbers("paid INV/2026/00007", ODOO)


def test_cash_matching_reads_a_slash_tenant_s_bank_text() -> None:
    refs = find_invoice_refs(
        "TT TRF OASIS INV 2026 00001 INV-2026-00002 INV202600003 2026/00004 INV00005", ODOO
    )
    assert refs.numbers == (
        "INV/2026/00001",
        "INV/2026/00002",
        "INV/2026/00003",
        "INV/2026/00004",
    )
    assert refs.short_serials == ("00005",)


def test_cash_matching_of_the_default_is_unchanged() -> None:
    refs = find_invoice_refs(
        "ADHG PART PMT INV 2026 0073 INV-2026-0053/0054 2026-0042 INV0094", DEFAULT_PATTERN
    )
    assert refs.numbers == ("INV-2026-0053", "INV-2026-0073", "INV-2026-0054", "INV-2026-0042")
    assert refs.short_serials == ("0094",)
    # A slash tenant's numbers are not the default tenant's (another serial length).
    assert find_invoice_refs("INV/2026/00001", DEFAULT_PATTERN).numbers == ()


IBAN = "AE070330000110123456001"
DOMAIN = "rimalcrest-distribution.example.com"


def _odoo_rules() -> Rules:
    f = build_facts(
        seller_name="Rimalcrest Distribution LLC",
        customer_name="Al Noor Medical Supplies",
        contact_name="Priya Nair",
        invoice_number="INV/2026/00076",
        issue_date=dt.date(2026, 9, 16),
        due_date=dt.date(2026, 10, 16),
        currency="AED",
        open_amount=Decimal("24085.00"),
        invoice_total=Decimal("24085.00"),
        today=dt.date(2026, 10, 17),
        step=Step.FRIENDLY,
        language="en",
        relationship_tier=None,
        iban=IBAN,
        bank_label=None,
    )
    return Rules(f, [IBAN], [DOMAIN], invoice_pattern=ODOO)


GOOD_ODOO = (
    "Dear Priya Nair,\n\nA friendly reminder that invoice INV/2026/00076, due on 16 October"
    " 2026, has AED 24,085.00 open, 1 day after the due date. Please pay by bank transfer to"
    " IBAN AE07 0330 0001 1012 3456 001, quoting INV/2026/00076.\n\nAccounts Receivable"
)


def test_a_reminder_for_a_slash_tenant_passes_with_its_own_number() -> None:
    codes = {
        i.code for i in check_draft("Reminder: INV/2026/00076", GOOD_ODOO, "en", _odoo_rules())
    }
    assert "missing_invoice_number" not in codes and "invoice_not_in_facts" not in codes
    assert "amount_not_in_facts" not in codes and "number_not_in_facts" not in codes


def test_a_reminder_for_a_slash_tenant_naming_another_invoice_is_caught() -> None:
    body = GOOD_ODOO.replace("quoting INV/2026/00076", "quoting INV/2026/00077")
    issues = check_draft("Reminder: INV/2026/00076", body, "en", _odoo_rules())
    assert ("invoice_not_in_facts", "INV/2026/00077") in {(i.code, i.detail) for i in issues}
    broken = GOOD_ODOO.replace("quoting INV/2026/00076", "quoting INV 2026 77")
    issues = check_draft("Reminder: INV/2026/00076", broken, "en", _odoo_rules())
    assert "invoice_not_in_facts" in {i.code for i in issues}


def test_an_edited_reply_for_a_slash_tenant_may_not_add_an_invoice() -> None:
    subject = "Your dispute on INV/2026/00076"
    body = "We have reviewed your dispute on invoice INV/2026/00076.\n\nAccounts Receivable"
    rules = ReplyRules(ibans=[IBAN], year=2026, domains=[DOMAIN], invoice_pattern=ODOO)
    same = check_edit((subject, body), (subject, body + " Thanks."), reply=rules)
    assert "invoice_not_in_facts" not in {i.code for i in same}
    other = check_edit(
        (subject, body), (subject, body.replace("INV/2026/00076", "INV/2026/00099")), reply=rules
    )
    assert ("invoice_not_in_facts", "INV/2026/00099") in {(i.code, i.detail) for i in other}


@pytest.mark.parametrize(
    ("value", "pattern", "ref"),
    [
        (" inv/2026/00076 ", ODOO, "INV/2026/00076"),
        ("INV/2026/00076", DEFAULT_PATTERN, None),
        ("inv-2026-0076", DEFAULT_PATTERN, "INV-2026-0076"),
        ("INV-2026-0076", ODOO, None),
        ("INV-2026-0076; DROP", DEFAULT_PATTERN, None),
    ],
)
def test_the_dispute_agent_s_invoice_tools_take_the_tenant_s_numbers(
    value: str, pattern: str, ref: str | None
) -> None:
    assert DisputeTools._ref(value, pattern) == ref
