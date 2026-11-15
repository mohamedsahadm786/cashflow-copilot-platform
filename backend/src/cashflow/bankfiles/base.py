"""What every bank file parser returns (docs/BLUEPRINT.md section 5.4).

Three formats, one result: `parse(data) -> StatementDTO`, with one `BankLineDTO` per booked
movement. The rest of the app (storage, matching) never sees MT940 tags or camt.053 elements.

Rules for every parser:
- **Money is `Decimal`, 2 places.** A line's `amount` is always positive; `direction` says
  which way the money moved (the same convention as `bank_lines`). Balances are signed
  (an overdrawn account has a negative balance).
- **One statement per file.** `bank_statements` has one row per file (`UNIQUE(tenant_id,
  file_sha256)`), so a file holding two statements is refused, not half-loaded.
- **The money must add up.** `validate()` checks opening + credits - debits = closing. A file
  that doesn't balance was cut short or altered; we refuse it rather than load wrong cash.
- **Errors say where, never what.** `BankFileError` names the line or field ("line 7: :61:
  unreadable") but never quotes the content: bank files hold account numbers and names, and
  error messages end up in logs (BLUEPRINT section 18: never log full account numbers).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from cashflow.db.enums import BankFileFormat, Direction

CENT = Decimal("0.01")
# The same pattern as the bank_statements CHECK constraint.
IBAN = re.compile(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}")
CURRENCY = re.compile(r"[A-Z]{3}")


class BankFileError(ValueError):
    """The file can't be loaded as a statement. The message names a position, never data."""


@dataclass(frozen=True, slots=True)
class BankLineDTO:
    line_no: int  # 1, 2, 3 ... in file order
    value_date: dt.date
    amount: Decimal  # > 0, 2 places
    currency: str
    direction: Direction
    payer_name: str | None  # only when the format has a structured field for it
    payer_account: str | None
    reference_text: str | None  # the free text matching reads (invoice numbers, names)
    bank_ref: str | None  # the bank's own id for the movement


@dataclass(frozen=True, slots=True)
class StatementDTO:
    format: BankFileFormat
    account_iban: str
    currency: str
    statement_date: dt.date  # the date of the closing balance
    opening_balance: Decimal
    closing_balance: Decimal
    lines: tuple[BankLineDTO, ...]

    @property
    def total_credits(self) -> Decimal:
        return sum((x.amount for x in self.lines if x.direction is Direction.CREDIT), Decimal(0))

    @property
    def total_debits(self) -> Decimal:
        return sum((x.amount for x in self.lines if x.direction is Direction.DEBIT), Decimal(0))


def money(text: str, *, where: str, decimal_comma: bool = False) -> Decimal:
    """Read "42387,00" (MT940) or "239,950.00" (CSV) or "170570.00" (XML) → Decimal("…").

    More than 2 decimal places is refused: AED has fils (2 places), and silently rounding a
    bank amount would make the statement not balance for a reason nobody can see."""
    cleaned = text.strip()
    cleaned = cleaned.replace(",", ".") if decimal_comma else cleaned.replace(",", "")
    if not re.fullmatch(r"-?[0-9]+(\.[0-9]*)?|-?\.[0-9]+", cleaned):
        raise BankFileError(f"{where}: not an amount")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:  # pragma: no cover - the regex already refuses these
        raise BankFileError(f"{where}: not an amount") from exc
    if value != value.quantize(CENT):
        raise BankFileError(f"{where}: more than 2 decimal places")
    return value.quantize(CENT)


def decode_text(data: bytes) -> str:
    """Bank text files are ASCII in practice (the SWIFT character set). Some banks send
    Windows-1252 for names with accents; Latin-1 decodes any byte, so we never crash on it."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def clean_text(*parts: str | None) -> str | None:
    """Join the non-empty parts with single spaces; None when nothing is left."""
    text = " ".join(" ".join(p.split()) for p in parts if p and p.strip())
    return text or None


def validate(stmt: StatementDTO) -> StatementDTO:
    """The checks every parsed statement must pass before anything is stored."""
    if not IBAN.fullmatch(stmt.account_iban):
        raise BankFileError("account: not an IBAN")
    if not CURRENCY.fullmatch(stmt.currency):
        raise BankFileError("statement: not a currency code")
    for line in stmt.lines:
        where = f"bank line {line.line_no}"
        if line.amount <= 0:
            raise BankFileError(f"{where}: the amount must be more than 0")
        if line.currency != stmt.currency:
            raise BankFileError(f"{where}: currency differs from the account's")
    if [x.line_no for x in stmt.lines] != list(range(1, len(stmt.lines) + 1)):
        raise BankFileError("bank lines are not numbered 1, 2, 3 ...")
    expected = stmt.opening_balance + stmt.total_credits - stmt.total_debits
    if expected != stmt.closing_balance:
        raise BankFileError(
            "the statement doesn't balance: opening + credits - debits ≠ closing "
            f"(off by {stmt.closing_balance - expected})"
        )
    return stmt
