"""Bank file parsers: MT940, camt.053 and CSV → one `StatementDTO` (docs/BLUEPRINT.md 5.4).

    parse_bank_file(data) -> StatementDTO     detects the format, parses, checks the money

The format is detected from the **content**, not the file name: a bank's SFTP folder doesn't
promise sensible extensions, and a renamed file must not slip past the wrong parser.
"""

from __future__ import annotations

import re

from cashflow.bankfiles import camt053, csv_export, mt940
from cashflow.bankfiles.base import BankFileError, BankLineDTO, StatementDTO, validate
from cashflow.db.enums import BankFileFormat

__all__ = ["BankFileError", "BankLineDTO", "StatementDTO", "detect_format", "parse_bank_file"]

_PARSERS = {
    BankFileFormat.MT940: mt940.parse,
    BankFileFormat.CAMT053: camt053.parse,
    BankFileFormat.CSV: csv_export.parse,
}
_MT940_HINT = re.compile(rb"^:(20|25|60F):", re.MULTILINE)


def detect_format(data: bytes) -> BankFileFormat:
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"<"):
        return BankFileFormat.CAMT053
    if head.startswith(b"{1:") or _MT940_HINT.search(head):
        return BankFileFormat.MT940
    return BankFileFormat.CSV


def parse_bank_file(data: bytes, fmt: BankFileFormat | None = None) -> StatementDTO:
    if not data.strip():
        raise BankFileError("the file is empty")
    return validate(_PARSERS[fmt or detect_format(data)](data))
