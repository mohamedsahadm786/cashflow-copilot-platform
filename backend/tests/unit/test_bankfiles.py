"""Bank file parsers (phase 1.7): every corpus file, then each format's edge cases and traps."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from cashflow.bankfiles import BankFileError, detect_format, parse_bank_file
from cashflow.bankfiles.accounts import UnknownBankAccountError, mask, normalise_iban
from cashflow.bankfiles.base import money
from cashflow.config import REPO_ROOT
from cashflow.db.enums import BankFileFormat, Direction

BANK_DIR = REPO_ROOT / "corpus" / "bank_statements"
CORPUS_FILES = sorted(BANK_DIR.iterdir())

# (file, format, lines, credits): counted by hand from the files.
EXPECTED = {
    "bank_export_2026-10-26.csv": (BankFileFormat.CSV, 2, 1),
    "bank_export_2026-10-27.csv": (BankFileFormat.CSV, 2, 2),
    "bank_export_2026-11-03.csv": (BankFileFormat.CSV, 2, 1),
    "camt053_2026-10-28.xml": (BankFileFormat.CAMT053, 2, 1),
    "camt053_2026-10-29.xml": (BankFileFormat.CAMT053, 3, 2),
    "camt053_2026-10-30.xml": (BankFileFormat.CAMT053, 2, 2),
    "statement_2026-11-04.mt940": (BankFileFormat.MT940, 8, 4),
    "statement_2026-11-05.mt940": (BankFileFormat.MT940, 8, 4),
    "statement_2026-11-06.mt940": (BankFileFormat.MT940, 7, 4),
    "statement_2026-11-07.mt940": (BankFileFormat.MT940, 7, 4),
    "statement_2026-11-08.mt940": (BankFileFormat.MT940, 9, 6),
    "statement_2026-11-09.mt940": (BankFileFormat.MT940, 7, 4),
    "statement_2026-11-10.mt940": (BankFileFormat.MT940, 7, 4),
}


# ------------------------------------------------------------------ the 13 corpus files


def test_the_corpus_has_the_13_expected_files() -> None:
    assert [p.name for p in CORPUS_FILES] == sorted(EXPECTED)


@pytest.mark.parametrize("path", CORPUS_FILES, ids=lambda p: p.name)
def test_every_corpus_file_parses_and_balances(path: Path) -> None:
    fmt, n_lines, n_credits = EXPECTED[path.name]
    stmt = parse_bank_file(path.read_bytes())

    assert stmt.format is fmt
    assert len(stmt.lines) == n_lines
    assert sum(x.direction is Direction.CREDIT for x in stmt.lines) == n_credits
    assert stmt.opening_balance + stmt.total_credits - stmt.total_debits == stmt.closing_balance
    # The file name carries the statement date in every corpus file.
    assert stmt.statement_date.isoformat() in path.name
    assert stmt.currency == "AED"
    assert all(x.value_date == stmt.statement_date for x in stmt.lines)
    assert all(x.amount > 0 and x.amount == x.amount.quantize(Decimal("0.01")) for x in stmt.lines)


def test_the_corpus_holds_66_lines_and_39_payments() -> None:
    stmts = [parse_bank_file(p.read_bytes()) for p in CORPUS_FILES]
    lines = [x for s in stmts for x in s.lines]
    assert len(lines) == 66
    assert sum(x.direction is Direction.CREDIT for x in lines) == 39


def test_mt940_line_fields_al_noor_payment() -> None:
    """The AED 78,500 with no invoice number: the case the matching (1.8) has to work for."""
    stmt = parse_bank_file((BANK_DIR / "statement_2026-11-04.mt940").read_bytes())
    line = stmt.lines[3]
    assert line.line_no == 4
    assert line.value_date == dt.date(2026, 11, 4)
    assert line.amount == Decimal("78500.00")
    assert line.direction is Direction.CREDIT
    assert line.reference_text == "Payment AED 78500"
    assert line.bank_ref == "2611040004"
    assert stmt.account_iban == "AE070330000110123456001"
    assert stmt.opening_balance == Decimal("1234567.89")


def test_camt053_line_fields() -> None:
    stmt = parse_bank_file((BANK_DIR / "camt053_2026-10-28.xml").read_bytes())
    first, second = stmt.lines
    assert (first.amount, first.direction) == (Decimal("170570.00"), Direction.CREDIT)
    assert first.reference_text == "INV-2026-0066 ADHG"
    assert first.bank_ref == "CT2610280001"
    assert second.direction is Direction.DEBIT


def test_csv_line_fields() -> None:
    stmt = parse_bank_file((BANK_DIR / "bank_export_2026-11-03.csv").read_bytes())
    pay, fee = stmt.lines
    assert pay.amount == Decimal("303000.00")
    assert pay.reference_text == "EMIRATES RETAIL HLDG INV-2026-0053/0054"
    assert pay.bank_ref == "FT26307C1"
    assert (fee.amount, fee.direction) == (Decimal("57.75"), Direction.DEBIT)
    assert stmt.statement_date == dt.date(2026, 11, 3)  # 03/11 is 3 November, not March


# ------------------------------------------------------------------ format detection


@pytest.mark.parametrize("path", CORPUS_FILES, ids=lambda p: p.name)
def test_the_format_comes_from_the_content_not_the_name(path: Path) -> None:
    assert detect_format(path.read_bytes()) is EXPECTED[path.name][0]


def test_empty_file_is_refused() -> None:
    with pytest.raises(BankFileError, match="empty"):
        parse_bank_file(b"  \r\n")


# ------------------------------------------------------------------ money


@pytest.mark.parametrize(
    ("text", "comma", "expected"),
    [
        ("42387,00", True, "42387.00"),
        ("1,", True, "1.00"),  # SWIFT allows "1," for 1.00
        ("239,950.00", False, "239950.00"),
        ("57.75", False, "57.75"),
    ],
)
def test_money_reads_both_styles(text: str, comma: bool, expected: str) -> None:
    assert money(text, where="x", decimal_comma=comma) == Decimal(expected)


@pytest.mark.parametrize("text", ["12,345", "abc", "", "1.2.3"])
def test_money_refuses_non_amounts_and_3_decimals(text: str) -> None:
    with pytest.raises(BankFileError):
        money(text, where="x", decimal_comma=True)


# ------------------------------------------------------------------ MT940 edge cases

HEAD = ":20:STMT1\n:25:AE070330000110123456001/AED\n:28C:00001/00001\n:60F:C261104AED1000,00\n"


def mt940(body: str, closing: str = ":62F:C261104AED1000,00\n") -> bytes:
    return (HEAD + body + closing + "-\n").encode()


def test_mt940_reversals_flip_the_direction() -> None:
    stmt = parse_bank_file(
        mt940(
            ":61:2611041104RC100,00NTRFNONREF//B1\n:86:REVERSAL OF CREDIT\n"
            ":61:2611041104RD40,00NTRFNONREF//B2\n:86:REVERSAL OF DEBIT\n",
            closing=":62F:C261104AED940,00\n",
        )
    )
    assert [x.direction for x in stmt.lines] == [Direction.DEBIT, Direction.CREDIT]


def test_mt940_multi_line_86_supplementary_details_and_customer_ref() -> None:
    stmt = parse_bank_file(
        mt940(
            ":61:261104C500,00NTRFCUST-REF-1//BANKREF1\nSUPPLEMENTARY\n"
            ":86:TT TRF AL NOOR MEDICAL SUPPLIES INV-2026-\n0042 THANK YOU\n",
            closing=":62F:C261104AED1500,00\n",
        )
    )
    (line,) = stmt.lines
    assert line.reference_text == (
        "TT TRF AL NOOR MEDICAL SUPPLIES INV-2026- 0042 THANK YOU CUST-REF-1 SUPPLEMENTARY"
    )
    assert line.bank_ref == "BANKREF1"


def test_mt940_funds_code_and_no_bank_ref() -> None:
    stmt = parse_bank_file(
        mt940(":61:261104CD500,00NMSCNONREF\n", closing=":62F:C261104AED1500,00\n")
    )
    (line,) = stmt.lines
    assert (line.amount, line.direction) == (Decimal("500.00"), Direction.CREDIT)
    assert line.bank_ref is None
    assert line.reference_text is None  # NONREF and no :86:


def test_mt940_86_after_the_closing_is_not_glued_to_the_last_line() -> None:
    """Found by mutation testing: the last :61: has no :86: of its own, and the statement's
    own :86: comes after :62F:. It must not become that payment's reference text."""
    stmt = parse_bank_file(
        mt940(
            ":61:261104C500,00NTRFNONREF//B1\n",
            closing=":62F:C261104AED1500,00\n:86:INV-2026-0099 STATEMENT NOTE\n",
        )
    )
    assert stmt.lines[0].reference_text is None


def test_mt940_swift_blocks_crlf_and_intermediate_balances() -> None:
    body = (
        "{1:F01BANKAEADAXXX0000000000}{2:I940CUSTAEADXXXXN}{4:\r\n"
        ":20:STMT1\r\n:25:AE070330000110123456001\r\n:28C:2/2\r\n"
        ":60M:D261104AED50,00\r\n"
        ":61:261104C80,00NTRFNONREF//X\r\n:86:PAYMENT\r\n"
        ":62M:C261104AED30,00\r\n:86:STATEMENT INFO, NOT A LINE\r\n-}"
    )
    stmt = parse_bank_file(body.encode())
    assert stmt.opening_balance == Decimal("-50.00")  # D = overdrawn
    assert stmt.closing_balance == Decimal("30.00")
    assert [x.reference_text for x in stmt.lines] == ["PAYMENT"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (mt940(":61:2611041104C5,00NTRFNONREF\n"), "doesn't balance"),
        (HEAD.encode() + b":61:2611041104C5,00NTRFNONREF\n", "closing"),
        (mt940("").replace(b":25:AE070330000110123456001/AED", b":25:12345/678"), "no IBAN"),
        (mt940(":61:2611311104C5,00NTRFNONREF\n"), "not a valid date"),
        (mt940(":61:2611041104X5,00NTRFNONREF\n"), "unreadable"),
        (mt940(":61:2611041104C5,001NTRFNONREF\n"), "unreadable"),
        (mt940("", closing=":62F:C261104USD1000,00\n"), "currency"),
        (mt940("") + mt940(""), "more than one statement"),
        (b"hello\n:20:X\n:25:AE070330000110123456001\n:60F:C261104AED1,00\n", "before the first"),
        (b"{4:\n:20:X\n", "not closed"),
    ],
    ids=[
        "unbalanced",
        "no-closing",
        "no-iban",
        "bad-date",
        "bad-mark",
        "three-decimals",
        "currency-mismatch",
        "two-statements",
        "junk-first-line",
        "open-block4",
    ],
)
def test_mt940_bad_files_are_refused(data: bytes, message: str) -> None:
    with pytest.raises(BankFileError, match=message):
        parse_bank_file(data, BankFileFormat.MT940)


def test_mt940_error_messages_never_quote_the_account() -> None:
    bad = mt940(":61:not-a-line-for-AE070330000110123456001\n")
    with pytest.raises(BankFileError) as info:
        parse_bank_file(bad)
    assert "AE07" not in str(info.value)
    assert "line 5" in str(info.value)


# ------------------------------------------------------------------ camt.053 edge cases

NS = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"


def camt(entries: str, opening: str = "100.00", closing: str = "100.00", stmts: int = 1) -> bytes:
    def bal(code: str, amount: str) -> str:
        return (
            f"<Bal><Tp><CdOrPrtry><Cd>{code}</Cd></CdOrPrtry></Tp>"
            f'<Amt Ccy="AED">{amount}</Amt><CdtDbtInd>CRDT</CdtDbtInd>'
            "<Dt><Dt>2026-10-28</Dt></Dt></Bal>"
        )

    stmt = (
        "<Stmt><Acct><Id><IBAN>AE919900000000000000002</IBAN></Id><Ccy>AED</Ccy></Acct>"
        + bal("PRCD", opening)
        + bal("CLAV", "999.00")
        + bal("CLBD", closing)
        + entries
        + "</Stmt>"
    )
    return f'<?xml version="1.0"?><Document xmlns="{NS}"><BkToCstmrStmt>{stmt * stmts}'.encode() + (
        b"</BkToCstmrStmt></Document>"
    )


def entry(amount: str, ind: str, status: str = "<Sts>BOOK</Sts>", details: str = "") -> str:
    return (
        f'<Ntry><NtryRef>R1</NtryRef><Amt Ccy="AED">{amount}</Amt><CdtDbtInd>{ind}</CdtDbtInd>'
        f"{status}<BookgDt><Dt>2026-10-28</Dt></BookgDt>"
        f"<ValDt><DtTm>2026-10-29T09:00:00+04:00</DtTm></ValDt>{details}</Ntry>"
    )


def test_camt_older_version_payer_fields_pending_skipped_batch_joined() -> None:
    details = (
        "<NtryDtls><TxDtls><RltdPties><Dbtr><Nm>Al Noor Medical  Supplies</Nm></Dbtr>"
        "<DbtrAcct><Id><IBAN>AE110000000000000000099</IBAN></Id></DbtrAcct></RltdPties>"
        "<RmtInf><Ustrd>INV-2026-0042</Ustrd></RmtInf></TxDtls>"
        "<TxDtls><RmtInf><Strd><CdtrRefInf><Ref>INV-2026-0043</Ref></CdtrRefInf></Strd>"
        "</RmtInf></TxDtls></NtryDtls>"
    )
    data = camt(
        entry("78500.00", "CRDT", details=details)
        + entry("5.00", "CRDT", status="<Sts><Cd>PDNG</Cd></Sts>")
        + entry("20.00", "DBIT", status="<Sts><Cd>BOOK</Cd></Sts>"),
        closing="78580.00",
    )
    stmt = parse_bank_file(data)
    assert len(stmt.lines) == 2  # the pending entry is not a booked movement
    pay = stmt.lines[0]
    assert pay.payer_name == "Al Noor Medical Supplies"
    assert pay.payer_account == "AE110000000000000000099"
    assert pay.reference_text == "INV-2026-0042 INV-2026-0043"
    assert pay.value_date == dt.date(2026, 10, 29)  # from ValDt/DtTm
    assert stmt.lines[1].payer_name is None


BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">]>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08">&lol3;</Document>"""

XXE = b"""<?xml version="1.0"?>
<!DOCTYPE d [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08">&xxe;</Document>"""


@pytest.mark.parametrize("data", [BILLION_LAUGHS, XXE], ids=["billion-laughs", "xxe"])
def test_camt_xml_attacks_are_refused(data: bytes) -> None:
    with pytest.raises(BankFileError, match="DTD"):
        parse_bank_file(data)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (camt(entry("5.00", "CRDT")), "doesn't balance"),
        (camt("", stmts=2), "2 statements"),
        (camt("").replace(b"camt.053", b"camt.052"), "not a camt.053"),
        (camt("").replace(b"<Cd>CLBD</Cd>", b"<Cd>XXXX</Cd>"), "closing"),
        (camt(entry("5.00", "SIDEWAYS"), closing="105.00"), "CdtDbtInd"),
        (
            camt(entry("5.00", "CRDT").replace('Ccy="AED"', 'Ccy="USD"'), closing="105.00"),
            "currency",
        ),
        (b"<Document><unclosed>", "well-formed"),
    ],
    ids=["unbalanced", "two-stmts", "wrong-ns", "no-closing", "bad-ind", "usd", "broken"],
)
def test_camt_bad_files_are_refused(data: bytes, message: str) -> None:
    with pytest.raises(BankFileError, match=message):
        parse_bank_file(data, BankFileFormat.CAMT053)


# ------------------------------------------------------------------ CSV edge cases

CSV_HEAD = "Account Number,AE399910000000000000003\nCurrency,AED\nStatement Date,03/11/2026\n\n"


def test_csv_columns_are_read_by_name_in_any_order() -> None:
    data = (
        CSV_HEAD
        + "balance,CREDIT,Debit,Reference,Description,Value Date\n"
        + '"1,000.00",,,,Opening Balance,03/11/2026\n'
        + '"1,500.50",500.50,,FT1,AL NOOR,03/11/2026\n'
    ).encode()
    stmt = parse_bank_file(data)
    (line,) = stmt.lines
    assert (line.amount, line.reference_text, line.bank_ref) == (
        Decimal("500.50"),
        "AL NOOR",
        "FT1",
    )
    assert stmt.closing_balance == Decimal("1500.50")


CSV_COLS = "Transaction Date,Value Date,Description,Reference,Debit,Credit,Balance\n"
OPEN_ROW = "03/11/2026,03/11/2026,OPENING BALANCE,,,,100.00\n"


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (OPEN_ROW + "03/11/2026,03/11/2026,X,R,,5.00,104.00\n", "running balance"),
        (OPEN_ROW + "03/11/2026,03/11/2026,X,R,1.00,5.00,104.00\n", "exactly one"),
        (OPEN_ROW + "03/11/2026,03/11/2026,X,R,,,100.00\n", "exactly one"),
        ("03/11/2026,03/11/2026,X,R,,5.00,105.00\n", "before the OPENING"),
        (OPEN_ROW + "2026-11-03,2026-11-03,X,R,,5.00,105.00\n", "DD/MM/YYYY"),
        (OPEN_ROW + "03/11/2026,03/11/2026,X\n", "fewer cells"),
    ],
    ids=["bad-running-balance", "both", "neither", "no-opening", "iso-date", "short-row"],
)
def test_csv_bad_rows_are_refused(rows: str, message: str) -> None:
    with pytest.raises(BankFileError, match=message):
        parse_bank_file((CSV_HEAD + CSV_COLS + rows).encode(), BankFileFormat.CSV)


def test_csv_without_the_table_or_header_is_refused() -> None:
    with pytest.raises(BankFileError, match="no transaction table"):
        parse_bank_file(b"just,some\ntext,here\n", BankFileFormat.CSV)
    with pytest.raises(BankFileError, match="Account Number"):
        parse_bank_file((CSV_COLS + OPEN_ROW).encode(), BankFileFormat.CSV)


# ------------------------------------------------------------------ 2.4c: whose account


def test_an_iban_is_normalised_or_refused() -> None:
    assert normalise_iban(" ae07 0330 0001 1012 3456 001 ") == "AE070330000110123456001"
    for bad in ("", "AE07", "1234 5678 9012 3456", "AE07-0330-0001-1012-3456-001"):
        with pytest.raises(ValueError, match="not an IBAN"):
            normalise_iban(bad)


def test_the_refusal_masks_the_account_but_keeps_it_for_the_task() -> None:
    assert mask("AE550990000000000009123") == "AE55…9123"
    err = UnknownBankAccountError("AE550990000000000009123")
    assert isinstance(err, BankFileError)  # the upload (422) and the poll (rejected/) handle it
    assert "AE55…9123" in str(err) and "AE550990000000000009123" not in str(err)
    assert err.iban == "AE550990000000000009123"
