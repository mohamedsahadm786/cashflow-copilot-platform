"""Property tests (Hypothesis): random valid statements, written out in each format.

For thousands of random statements (any number of lines, any amounts, negative balances,
empty texts), two properties must hold:
1. **Round trip:** write it as MT940 / camt.053 / CSV → parse → the same lines come back.
2. **The money check bites:** change the closing balance by any non-zero amount → refused.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from cashflow.bankfiles import BankFileError, BankLineDTO, parse_bank_file
from cashflow.bankfiles.base import clean_text
from cashflow.db.enums import BankFileFormat, Direction

IBAN = "AE070330000110123456001"
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Line:
    value_date: dt.date
    amount: Decimal
    direction: Direction
    text: str
    bank_ref: str | None


@dataclass(frozen=True)
class Statement:
    day: dt.date
    opening: Decimal
    lines: tuple[Line, ...]

    @property
    def closing(self) -> Decimal:
        moved = sum(
            (x.amount if x.direction is Direction.CREDIT else -x.amount for x in self.lines),
            Decimal(0),
        )
        return self.opening + moved


cents = st.integers(min_value=1, max_value=10**12).map(lambda c: Decimal(c) * CENT)
dates = st.dates(min_value=dt.date(2020, 1, 1), max_value=dt.date(2035, 12, 31))
texts = st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -/.", max_size=60)
refs = st.none() | st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", min_size=1, max_size=16)
lines = st.builds(Line, dates, cents, st.sampled_from(Direction), texts, refs)
statements = st.builds(
    Statement,
    dates,
    st.integers(min_value=-(10**12), max_value=10**12).map(lambda c: Decimal(c) * CENT),
    st.lists(lines, max_size=20).map(tuple),
)


# ------------------------------------------------------------------ writers (test side)


def _swift(amount: Decimal) -> str:
    return f"{abs(amount):.2f}".replace(".", ",")


def write_mt940(s: Statement, closing: Decimal) -> bytes:
    def bal(tag: str, amount: Decimal) -> str:
        mark = "C" if amount >= 0 else "D"
        return f":{tag}:{mark}{s.day:%y%m%d}AED{_swift(amount)}\n"

    out = [f":20:STMT1\n:25:{IBAN}/AED\n:28C:00001/00001\n", bal("60F", s.opening)]
    for x in s.lines:
        mark = "C" if x.direction is Direction.CREDIT else "D"
        tail = f"//{x.bank_ref}" if x.bank_ref else ""
        out.append(f":61:{x.value_date:%y%m%d}{mark}{_swift(x.amount)}NTRFNONREF{tail}\n")
        out.append(f":86:{x.text}\n")
    out.append(bal("62F", closing))
    return ("".join(out) + "-\n").encode()


def write_camt(s: Statement, closing: Decimal) -> bytes:
    def bal(code: str, amount: Decimal) -> str:
        ind = "CRDT" if amount >= 0 else "DBIT"
        return (
            f"<Bal><Tp><CdOrPrtry><Cd>{code}</Cd></CdOrPrtry></Tp>"
            f'<Amt Ccy="AED">{abs(amount):.2f}</Amt><CdtDbtInd>{ind}</CdtDbtInd>'
            f"<Dt><Dt>{s.day.isoformat()}</Dt></Dt></Bal>"
        )

    entries = []
    for x in s.lines:
        ind = "CRDT" if x.direction is Direction.CREDIT else "DBIT"
        ref = f"<NtryRef>{x.bank_ref}</NtryRef>" if x.bank_ref else ""
        entries.append(
            f'<Ntry>{ref}<Amt Ccy="AED">{x.amount:.2f}</Amt><CdtDbtInd>{ind}</CdtDbtInd>'
            f"<Sts><Cd>BOOK</Cd></Sts><ValDt><Dt>{x.value_date.isoformat()}</Dt></ValDt>"
            f"<NtryDtls><TxDtls><RmtInf><Ustrd>{x.text}</Ustrd></RmtInf></TxDtls></NtryDtls>"
            "</Ntry>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><BkToCstmrStmt>'
        f"<Stmt><Acct><Id><IBAN>{IBAN}</IBAN></Id><Ccy>AED</Ccy></Acct>"
        f"{bal('OPBD', s.opening)}{bal('CLBD', closing)}{''.join(entries)}"
        "</Stmt></BkToCstmrStmt></Document>"
    ).encode()


def write_csv(s: Statement, closing: Decimal) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerows([["Account Number", IBAN], ["Currency", "AED"]])
    w.writerow(["Statement Date", f"{s.day:%d/%m/%Y}"])
    w.writerow([])
    w.writerow(
        ["Transaction Date", "Value Date", "Description", "Reference", "Debit", "Credit", "Balance"]
    )
    day = f"{s.day:%d/%m/%Y}"
    w.writerow([day, day, "OPENING BALANCE", "", "", "", f"{s.opening:,.2f}"])
    balance = s.opening
    for i, x in enumerate(s.lines, start=1):
        credit = x.direction is Direction.CREDIT
        balance += x.amount if credit else -x.amount
        shown = closing if i == len(s.lines) else balance  # the tampered value goes last
        w.writerow(
            [
                f"{x.value_date:%d/%m/%Y}",
                f"{x.value_date:%d/%m/%Y}",
                x.text,
                x.bank_ref or "",
                "" if credit else f"{x.amount:,.2f}",
                f"{x.amount:,.2f}" if credit else "",
                f"{shown:,.2f}",
            ]
        )
    return buf.getvalue().encode()


WRITERS: dict[BankFileFormat, Callable[[Statement, Decimal], bytes]] = {
    BankFileFormat.MT940: write_mt940,
    BankFileFormat.CAMT053: write_camt,
    BankFileFormat.CSV: write_csv,
}


def expected_lines(s: Statement) -> list[BankLineDTO]:
    return [
        BankLineDTO(
            line_no=i,
            value_date=x.value_date,
            amount=x.amount,
            currency="AED",
            direction=x.direction,
            payer_name=None,
            payer_account=None,
            reference_text=clean_text(x.text),
            bank_ref=x.bank_ref,
        )
        for i, x in enumerate(s.lines, start=1)
    ]


# ------------------------------------------------------------------ the properties


@pytest.mark.parametrize("fmt", list(BankFileFormat))
@settings(max_examples=150, deadline=None)
@given(s=statements)
def test_round_trip_keeps_every_line_and_balances(fmt: BankFileFormat, s: Statement) -> None:
    assume(all(clean_text(x.text) != "OPENING BALANCE" for x in s.lines))  # the CSV marker
    parsed = parse_bank_file(WRITERS[fmt](s, s.closing))

    assert parsed.format is fmt
    assert list(parsed.lines) == expected_lines(s)
    assert parsed.opening_balance == s.opening
    assert parsed.closing_balance == s.closing
    assert parsed.opening_balance + parsed.total_credits - parsed.total_debits == s.closing
    assert parsed.statement_date == s.day


@pytest.mark.parametrize("fmt", list(BankFileFormat))
@settings(max_examples=150, deadline=None)
@given(
    s=statements,
    off_by=st.integers(min_value=-(10**9), max_value=10**9).filter(bool).map(lambda c: c * CENT),
)
def test_any_wrong_closing_balance_is_refused(
    fmt: BankFileFormat, s: Statement, off_by: Decimal
) -> None:
    assume(all(clean_text(x.text) != "OPENING BALANCE" for x in s.lines))
    # A CSV has no closing record: its closing is the last row's balance, so it needs a row.
    assume(fmt is not BankFileFormat.CSV or s.lines)
    with pytest.raises(BankFileError, match="balance"):
        parse_bank_file(WRITERS[fmt](s, s.closing + off_by))
