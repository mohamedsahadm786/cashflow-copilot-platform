"""CSV: a bank's "export to Excel" statement (the layout of the corpus files).

    Account Name,Rimalcrest Distribution LLC            header: "key,value" lines
    Account Number,AE399910000000000000003
    Currency,AED
    Statement Date,26/10/2026
                                                        a blank line
    Transaction Date,Value Date,Description,Reference,Debit,Credit,Balance
    26/10/2026,26/10/2026,OPENING BALANCE,,,,"318,904.20"
    26/10/2026,26/10/2026,OASIS BUILDING REMITTANCE,FT26299A1,,"239,950.00","558,854.20"
    26/10/2026,26/10/2026,SALARY ADVANCE TRF,FT26299A2,"12,750.00",,"546,104.20"

Unlike MT940 and camt.053, CSV has no standard: every bank exports its own columns. This
parser reads columns **by their header name** (any order, any case), so a reordered export
still works; a bank with other names gets its own column map when it becomes a customer.

Choices:
- The opening balance is the `OPENING BALANCE` row; the closing balance is the last row's
  `Balance`. A CSV has no closing record, so we also check **every** running balance
  (previous + credit - debit = this row's balance): a missing row is caught where it is.
- Dates are DD/MM/YYYY (the UAE way). 03/11/2026 is 3 November, never March 11.
- Amounts have thousands separators ("239,950.00"); the csv module handles the quotes.
- One of Debit / Credit must be filled on each row, not both.
- The CSV has no payer field: the description goes to `reference_text`.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from decimal import Decimal

from cashflow.bankfiles.base import (
    BankFileError,
    BankLineDTO,
    StatementDTO,
    clean_text,
    decode_text,
    money,
)
from cashflow.db.enums import BankFileFormat, Direction

_COLUMNS = ("value date", "description", "reference", "debit", "credit", "balance")
_OPENING = "opening balance"


def parse(data: bytes) -> StatementDTO:
    rows = list(csv.reader(io.StringIO(decode_text(data))))
    header: dict[str, str] = {}
    table_start = None
    for i, row in enumerate(rows):
        cells = [c.strip() for c in row]
        if not any(cells):
            continue
        if "balance" in (c.casefold() for c in cells) and len(cells) > 2:
            table_start = i
            break
        if len(cells) >= 2:
            header[cells[0].casefold()] = cells[1]
    if table_start is None:
        raise BankFileError("no transaction table (a row with a Balance column) found")

    iban = header.get("account number") or header.get("iban")
    currency = header.get("currency")
    if not iban or not currency:
        raise BankFileError("the header needs Account Number and Currency")

    names = [c.strip().casefold() for c in rows[table_start]]
    missing = [c for c in _COLUMNS if c not in names]
    if missing:
        raise BankFileError(f"columns missing: {', '.join(missing)}")
    col = {name: names.index(name) for name in _COLUMNS}

    opening: Decimal | None = None
    balance = Decimal(0)
    last_date: dt.date | None = None
    lines: list[BankLineDTO] = []
    for row_no, row in enumerate(rows[table_start + 1 :], start=table_start + 2):
        if not any(c.strip() for c in row):
            continue
        where = f"row {row_no}"
        if len(row) < len(names):
            raise BankFileError(f"{where}: fewer cells than the header")

        def cell(name: str, row: list[str] = row) -> str:
            return row[col[name]].strip()

        row_balance = money(cell("balance"), where=where)
        if cell("description").casefold() == _OPENING:
            if opening is not None or lines:
                raise BankFileError(f"{where}: OPENING BALANCE must be the first row")
            opening = balance = row_balance
            continue
        if opening is None:
            raise BankFileError(f"{where}: a transaction before the OPENING BALANCE row")

        debit, credit = cell("debit"), cell("credit")
        if bool(debit) == bool(credit):
            raise BankFileError(f"{where}: exactly one of Debit / Credit must be filled")
        direction = Direction.CREDIT if credit else Direction.DEBIT
        amount = money(credit or debit, where=where)
        balance += amount if direction is Direction.CREDIT else -amount
        if balance != row_balance:
            raise BankFileError(f"{where}: the running balance doesn't add up")

        last_date = _date(cell("value date"), where=where)
        lines.append(
            BankLineDTO(
                line_no=len(lines) + 1,
                value_date=last_date,
                amount=amount,
                currency=currency.upper(),
                direction=direction,
                payer_name=None,
                payer_account=None,
                reference_text=clean_text(cell("description")),
                bank_ref=cell("reference") or None,
            )
        )

    if opening is None:
        raise BankFileError("no OPENING BALANCE row")
    stated = header.get("statement date")
    statement_date = _date(stated, where="Statement Date") if stated else last_date
    if statement_date is None:
        raise BankFileError("no Statement Date and no transactions to date the statement")
    return StatementDTO(
        format=BankFileFormat.CSV,
        account_iban=iban.replace(" ", "").upper(),
        currency=currency.upper(),
        statement_date=statement_date,
        opening_balance=opening,
        closing_balance=balance,
        lines=tuple(lines),
    )


def _date(text: str, *, where: str) -> dt.date:
    try:
        return dt.datetime.strptime(text.strip(), "%d/%m/%Y").date()  # noqa: DTZ007 - a date
    except ValueError as exc:
        raise BankFileError(f"{where}: not a DD/MM/YYYY date") from exc
