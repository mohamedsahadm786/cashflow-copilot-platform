"""MT940: the SWIFT end-of-day customer statement, as plain text (✍️ exam 1.7).

A file is a list of **fields**. A field starts at the beginning of a line with `:TAG:` and
runs until the next tag; lines without a tag continue the field before them.

    :20:STMT26110400001                          reference of this statement
    :25:AE070330000110123456001/AED              the account (here IBAN/currency)
    :28C:00001/00001                             statement number / page
    :60F:C261104AED1234567,89                    opening balance: C/D, YYMMDD, currency, amount
    :61:2611041104C78500,00NTRFNONREF//2611040004     one movement (layout below)
    :86:Payment AED 78500                        free text about the :61: just above it
    :62F:C261104AED1521630,89                    closing balance
    -                                            end of the message

`:61:` layout (SWIFT field 61):

    261104   value date YYMMDD                  (required)
    1104     entry date MMDD                    (optional)
    C        C, D, RC or RD                     (RC = reversal of a credit: money goes out)
    D        funds code, a letter               (optional, 3rd letter of the currency)
    78500,00 amount, decimal comma              (required)
    NTRF     transaction type: N/S/F + 3 chars  (required)
    NONREF   the customer's reference, ≤ 16     ("NONREF" = none)
    //2611040004  the bank's reference, ≤ 16    (optional)
    a second line: supplementary details, ≤ 34  (optional)

Choices:
- Opening `:60F:` or `:60M:` (M = "carried over from the previous page"), closing `:62F:` or
  `:62M:`. Both are booked balances, so the money check works the same way.
- A `:86:` belongs to the `:61:` right before it. A `:86:` after the closing balance is
  information about the whole statement and is not a bank line.
- `:86:` is wrapped at 65 characters by the bank; we join the pieces with one space. An
  invoice number cut in two ("INV-2026-" / "0042") comes out as "INV-2026- 0042", which the
  matching clean-up (BLUEPRINT 8.1, "broken forms") still finds.
- Structured `:86:` with `?20`… subfields (a German bank habit) is not split; UAE banks send
  free text, so it goes into `reference_text` as it is.
- SWIFT block headers (`{1:…}{2:…}{4:` … `-}`) are removed first; only block 4 is the text.
- Years are 2 digits: `26` = 2026 (the SWIFT rule for statements).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal

from cashflow.bankfiles.base import (
    IBAN,
    BankFileError,
    BankLineDTO,
    StatementDTO,
    clean_text,
    decode_text,
    money,
)
from cashflow.db.enums import BankFileFormat, Direction

_TAG = re.compile(r"^:(?P<tag>[0-9]{2}[A-Z]?):(?P<rest>.*)$")
_BALANCE = re.compile(
    r"(?P<mark>[CD])(?P<date>[0-9]{6})(?P<ccy>[A-Z]{3})(?P<amount>[0-9]{1,15},[0-9]{0,2})"
)
_STATEMENT_LINE = re.compile(
    r"(?P<value_date>[0-9]{6})"
    r"(?P<entry_date>[0-9]{4})?"
    r"(?P<mark>RC|RD|C|D)"
    r"(?P<funds>[A-Z])?"
    r"(?P<amount>[0-9]{1,12},[0-9]{0,2})"
    r"(?P<type>[NSF][A-Z0-9]{3})"
    r"(?P<customer_ref>.{1,16}?)"
    r"(?://(?P<bank_ref>.{1,16}))?"
)
# The direction the money actually moved. A reversal undoes the opposite movement.
_MARKS = {
    "C": Direction.CREDIT,
    "D": Direction.DEBIT,
    "RC": Direction.DEBIT,  # reversal of a credit: the money goes back out
    "RD": Direction.CREDIT,  # reversal of a debit: the money comes back in
}


@dataclass(frozen=True, slots=True)
class _Field:
    tag: str
    text: str  # continuation lines joined with "\n"
    line: int  # where it starts in the file, for error messages


def parse(data: bytes) -> StatementDTO:
    fields = _fields(_block4(decode_text(data)))
    if sum(f.tag == "20" for f in fields) > 1:
        raise BankFileError("more than one statement in the file (one file = one statement)")

    account = currency = None
    opening: tuple[Decimal, str, dt.date] | None = None
    closing: tuple[Decimal, str, dt.date] | None = None
    lines: list[BankLineDTO] = []
    # The :61: waiting for its :86:, kept as raw parts until we know its text.
    pending: tuple[_Field, re.Match[str], str | None] | None = None

    def flush(info: str | None) -> None:
        nonlocal pending
        if pending is not None:
            lines.append(_line(len(lines) + 1, pending, info, currency or ""))
            pending = None

    for f in fields:
        if f.tag == "25":
            account = _iban(f)
        elif f.tag in ("60F", "60M"):
            opening = _balance(f)
            currency = opening[1]
        elif f.tag == "61":
            flush(None)  # the previous :61: had no :86:
            if opening is None:
                raise BankFileError(f"line {f.line}: :61: before the opening balance")
            first, _, supplementary = f.text.partition("\n")
            match = _STATEMENT_LINE.fullmatch(first.rstrip())
            if match is None:
                raise BankFileError(f"line {f.line}: :61: unreadable")
            pending = (f, match, supplementary or None)
        elif f.tag == "86" and pending is not None:
            flush(f.text)
        elif f.tag in ("62F", "62M"):
            flush(None)
            closing = _balance(f)
        # Every other tag (:20:, :28C:, :64:, :65:, :86: after the closing) is not needed.
    flush(None)

    if account is None:
        raise BankFileError(":25: (the account) is missing")
    if opening is None or closing is None:
        raise BankFileError("the opening (:60F:) or closing (:62F:) balance is missing")
    if closing[1] != opening[1]:
        raise BankFileError(":62F: currency differs from :60F:")
    return StatementDTO(
        format=BankFileFormat.MT940,
        account_iban=account,
        currency=opening[1],
        statement_date=closing[2],
        opening_balance=opening[0],
        closing_balance=closing[0],
        lines=tuple(lines),
    )


def _block4(text: str) -> str:
    """A file straight from SWIFT wraps the statement in blocks: keep only block 4."""
    start = text.find("{4:")
    if start == -1:
        return text
    end = text.find("-}", start)
    if end == -1:
        raise BankFileError("SWIFT block 4 is not closed with -}")
    return text[start + 3 : end]


def _fields(text: str) -> list[_Field]:
    fields: list[_Field] = []
    for no, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        if not line or line == "-":
            continue
        if m := _TAG.match(line):
            fields.append(_Field(m["tag"], m["rest"], no))
        elif fields:
            last = fields[-1]
            fields[-1] = _Field(last.tag, f"{last.text}\n{line}", last.line)
        else:
            raise BankFileError(f"line {no}: text before the first field")
    if not fields:
        raise BankFileError("no MT940 fields found")
    return fields


def _date(yymmdd: str, *, where: str) -> dt.date:
    try:
        return dt.date(2000 + int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:6]))
    except ValueError as exc:
        raise BankFileError(f"{where}: not a valid date") from exc


def _iban(f: _Field) -> str:
    """`:25:` is "IBAN/CCY", "IBAN", or "BANKCODE/ACCOUNT". We need an IBAN."""
    for part in f.text.replace(" ", "").split("/"):
        if IBAN.fullmatch(part.upper()):
            return part.upper()
    raise BankFileError(f"line {f.line}: :25: has no IBAN")


def _balance(f: _Field) -> tuple[Decimal, str, dt.date]:
    m = _BALANCE.fullmatch(f.text.strip())
    if m is None:
        raise BankFileError(f"line {f.line}: :{f.tag}: unreadable")
    where = f"line {f.line}"
    amount = money(m["amount"], where=where, decimal_comma=True)
    signed = amount if m["mark"] == "C" else -amount
    return signed, m["ccy"], _date(m["date"], where=where)


def _line(
    line_no: int,
    pending: tuple[_Field, re.Match[str], str | None],
    info: str | None,
    currency: str,
) -> BankLineDTO:
    f, m, supplementary = pending
    where = f"line {f.line}"
    customer_ref = m["customer_ref"].strip()
    return BankLineDTO(
        line_no=line_no,
        value_date=_date(m["value_date"], where=where),
        amount=money(m["amount"], where=where, decimal_comma=True),
        currency=currency,
        direction=_MARKS[m["mark"]],
        payer_name=None,  # MT940 has no name field; the name is somewhere in the :86: text
        payer_account=None,
        reference_text=clean_text(
            info,
            None if customer_ref.upper() == "NONREF" else customer_ref,
            supplementary,
        ),
        bank_ref=(m["bank_ref"] or "").strip() or None,
    )
