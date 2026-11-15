"""camt.053: the ISO 20022 bank-to-customer statement, as XML.

    Document / BkToCstmrStmt / Stmt
        Acct / Id / IBAN                     the account
        Acct / Ccy                           its currency
        Bal (Tp/CdOrPrtry/Cd = OPBD|PRCD)    opening balance (PRCD = previous day's closing)
        Bal (Tp/CdOrPrtry/Cd = CLBD)         closing balance
        Ntry                                 one movement → one bank line
            Amt, CdtDbtInd (CRDT/DBIT), Sts (BOOK = booked), ValDt, BookgDt
            NtryRef / AcctSvcrRef            the bank's reference
            NtryDtls / TxDtls                details (a batch entry has several)
                RmtInf / Ustrd               free text, e.g. "INV-2026-0066 ADHG"
                RmtInf / Strd / CdtrRefInf / Ref   a structured reference
                RltdPties / Dbtr / (Pty /) Nm      who paid (credits)
                RltdPties / DbtrAcct / Id / IBAN   from which account

**Security: always `defusedxml`.** The file comes from outside. The standard-library parser
would follow a DTD's entities: "billion laughs" (an entity that expands into gigabytes) or
XXE (an entity that reads a local file or URL into the document). defusedxml refuses any DTD,
and a statement never needs one (BLUEPRINT section 21; ruff rule S314).

Choices:
- Any version `camt.053.001.xx`: we read the namespace from the root element, and only use
  elements that every version has.
- Only booked entries (`Sts` = BOOK) become lines. Pending (PDNG) and information (INFO)
  entries don't change the booked balance, so they would break the money check.
- `CdtDbtInd` is the direction the money actually moved, also for a reversal (`RvslInd`):
  ISO says a reversed debit is reported as CRDT. So no flipping, unlike MT940's RC/RD.
- A batch entry (one `Ntry`, several `TxDtls`) is **one** bank line with the entry amount:
  that's what hit the account. The texts of all its transactions are joined.
- The payer name and account are only read for credits: for a debit the payer is us.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from xml.etree.ElementTree import Element  # the type only; parsing is done by defusedxml

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

from cashflow.bankfiles.base import (
    BankFileError,
    BankLineDTO,
    StatementDTO,
    clean_text,
    money,
)
from cashflow.db.enums import BankFileFormat, Direction

_NS_PREFIX = "urn:iso:std:iso:20022:tech:xsd:camt.053.001."
_OPENING_CODES = ("OPBD", "PRCD")
_CLOSING_CODE = "CLBD"
_DIRECTIONS = {"CRDT": Direction.CREDIT, "DBIT": Direction.DEBIT}


class _Doc:
    """Find elements with short paths ("Acct/Id/IBAN") instead of {namespace} everywhere."""

    def __init__(self, namespace: str) -> None:
        self.ns = namespace

    def _path(self, path: str) -> str:
        return "/".join(f"{{{self.ns}}}{part}" for part in path.split("/"))

    def find(self, el: Element, path: str) -> Element | None:
        return el.find(self._path(path))

    def findall(self, el: Element, path: str) -> list[Element]:
        return el.findall(self._path(path))

    def text(self, el: Element, path: str) -> str | None:
        found = el.find(self._path(path))
        if found is None or found.text is None or not found.text.strip():
            return None
        return found.text.strip()

    def first_text(self, el: Element, *paths: str) -> str | None:
        for path in paths:
            if (value := self.text(el, path)) is not None:
                return value
        return None


def parse(data: bytes) -> StatementDTO:
    try:
        root = fromstring(data, forbid_dtd=True)
    except DefusedXmlException as exc:
        raise BankFileError("the XML uses a DTD or entities, which are not allowed") from exc
    except ParseError as exc:
        raise BankFileError(f"not well-formed XML (line {exc.position[0]})") from exc

    namespace = root.tag[1:].partition("}")[0] if root.tag.startswith("{") else ""
    if not namespace.startswith(_NS_PREFIX) or root.tag != f"{{{namespace}}}Document":
        raise BankFileError("not a camt.053 document")
    doc = _Doc(namespace)

    statements = doc.findall(root, "BkToCstmrStmt/Stmt")
    if len(statements) != 1:
        raise BankFileError(f"{len(statements)} statements in the file (one file = one statement)")
    stmt = statements[0]

    iban = doc.text(stmt, "Acct/Id/IBAN")
    if iban is None:
        raise BankFileError("Acct/Id/IBAN is missing")
    opening, closing, closing_date, currency = _balances(doc, stmt)
    currency = doc.text(stmt, "Acct/Ccy") or currency

    lines: list[BankLineDTO] = []
    for no, entry in enumerate(doc.findall(stmt, "Ntry"), start=1):
        if _status(doc, entry) != "BOOK":
            continue
        lines.append(_line(doc, entry, len(lines) + 1, where=f"Ntry {no}"))

    return StatementDTO(
        format=BankFileFormat.CAMT053,
        account_iban=iban.replace(" ", "").upper(),
        currency=currency,
        statement_date=closing_date,
        opening_balance=opening,
        closing_balance=closing,
        lines=tuple(lines),
    )


def _amount(doc: _Doc, el: Element, *, where: str) -> tuple[Decimal, str]:
    """`<Amt Ccy="AED">170570.00</Amt>` → (Decimal("170570.00"), "AED")."""
    amt = doc.find(el, "Amt")
    if amt is None or not (amt.text or "").strip():
        raise BankFileError(f"{where}: Amt is missing")
    return money(amt.text or "", where=where), amt.get("Ccy", "")


def _date(doc: _Doc, el: Element, path: str, *, where: str) -> dt.date | None:
    """`<ValDt><Dt>2026-10-28</Dt></ValDt>` or `<ValDt><DtTm>2026-10-28T09:00:00+04:00</DtTm>`."""
    value = doc.first_text(el, f"{path}/Dt", f"{path}/DtTm")
    if value is None:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError as exc:
        raise BankFileError(f"{where}: {path} is not a valid date") from exc


def _balances(doc: _Doc, stmt: Element) -> tuple[Decimal, Decimal, dt.date, str]:
    found: dict[str, tuple[Decimal, str, dt.date | None]] = {}
    for no, bal in enumerate(doc.findall(stmt, "Bal"), start=1):
        where = f"Bal {no}"
        code = doc.text(bal, "Tp/CdOrPrtry/Cd")
        if code not in (*_OPENING_CODES, _CLOSING_CODE):
            continue  # available balances (CLAV, FWAV ...) are not booked money
        amount, ccy = _amount(doc, bal, where=where)
        sign = _direction(doc, bal, where=where)
        signed = amount if sign is Direction.CREDIT else -amount
        found[code] = (signed, ccy, _date(doc, bal, "Dt", where=where))

    opening = next((found[c] for c in _OPENING_CODES if c in found), None)
    closing = found.get(_CLOSING_CODE)
    if opening is None or closing is None:
        raise BankFileError("the opening (OPBD/PRCD) or closing (CLBD) balance is missing")
    if closing[2] is None:
        raise BankFileError("the closing balance has no date")
    if opening[1] != closing[1]:
        raise BankFileError("the opening and closing balances are in different currencies")
    return opening[0], closing[0], closing[2], closing[1]


def _direction(doc: _Doc, el: Element, *, where: str) -> Direction:
    code = doc.text(el, "CdtDbtInd")
    if code not in _DIRECTIONS:
        raise BankFileError(f"{where}: CdtDbtInd must be CRDT or DBIT")
    return _DIRECTIONS[code]


def _status(doc: _Doc, entry: Element) -> str | None:
    """camt.053.001.08+: `<Sts><Cd>BOOK</Cd></Sts>`; older versions: `<Sts>BOOK</Sts>`."""
    return doc.text(entry, "Sts/Cd") or doc.text(entry, "Sts")


def _line(doc: _Doc, entry: Element, line_no: int, *, where: str) -> BankLineDTO:
    amount, currency = _amount(doc, entry, where=where)
    direction = _direction(doc, entry, where=where)
    value_date = _date(doc, entry, "ValDt", where=where) or _date(
        doc, entry, "BookgDt", where=where
    )
    if value_date is None:
        raise BankFileError(f"{where}: no value date or booking date")

    details = doc.findall(entry, "NtryDtls/TxDtls")
    texts: list[str | None] = []
    for tx in details:
        texts.extend(x.text for x in doc.findall(tx, "RmtInf/Ustrd"))
        texts.extend(x.text for x in doc.findall(tx, "RmtInf/Strd/CdtrRefInf/Ref"))
    texts.append(doc.text(entry, "AddtlNtryInf"))

    payer_name = payer_account = None
    if direction is Direction.CREDIT and details:
        tx = details[0]
        # .001.08 puts the name under Dbtr/Pty/Nm; older versions under Dbtr/Nm.
        payer_name = doc.first_text(tx, "RltdPties/Dbtr/Pty/Nm", "RltdPties/Dbtr/Nm")
        payer_account = doc.first_text(
            tx, "RltdPties/DbtrAcct/Id/IBAN", "RltdPties/DbtrAcct/Id/Othr/Id"
        )

    return BankLineDTO(
        line_no=line_no,
        value_date=value_date,
        amount=amount,
        currency=currency,
        direction=direction,
        payer_name=clean_text(payer_name),
        payer_account=payer_account,
        reference_text=clean_text(*texts),
        bank_ref=doc.first_text(entry, "AcctSvcrRef", "NtryRef"),
    )
