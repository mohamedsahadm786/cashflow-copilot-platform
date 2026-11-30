"""PINT AE: the UAE's Peppol invoice (UBL 2.1). Read, check and build one (phase 4.3, ADR-029).

Verified on docs.peppol.eu on 1 Dec 2026 (ADR-029 has every URL):
- **PINT AE Billing 1.0.4** (final, 2 Jun 2026). `CustomizationID` (IBT-024) **starts with**
  `urn:peppol:pint:billing-1@ae-1` (rule ALIGNED-IBRP-001-AE), the same for invoices and
  credit notes; `ProfileID` (IBT-023) `urn:peppol:bis:billing` (ALIGNED-IBRP-002-AE).
- Type code (IBT-003): 380 tax invoice, 381 tax credit note (480 / 81: out of scope of tax,
  389 / 261: self-billing; **not handled here**, refused with a reason).
- Payment due date (IBT-009) must be there when the amount due (IBT-115) is above 0
  (IBR-127-AE; credit notes exempt). Seller VAT identifier (IBT-031, the TRN) must be there
  on tax invoices (IBR-134-AE). A VAT identifier is 15 digits (IBR-132-AE). The buyer needs
  a VAT identifier (IBT-048) **or** a buyer identifier (IBT-046) (IBR-135-AE); the buyer's
  TRN itself is optional in PINT AE.

What `validate` checks (the decision of 1 Dec 2026; **not** the full official schematron,
which also has the BTAE fields and code lists; the ASP runs that):
identifiers, number, issue date, type, currency, due date, seller/buyer TRN, and **every
total in exact cents** (Decimal, never float): Σ line net = IBT-106 (BR-CO-10), IBT-109 =
IBT-106 - allowances + charges (BR-CO-13), IBT-110 = Σ category VAT (BR-CO-14), each
category's VAT = its taxable amount x rate rounded to the cent (BR-CO-17), each category's
taxable amount = Σ its lines (BR-S-08), IBT-112 = IBT-109 + IBT-110 (BR-CO-15), IBT-115 =
IBT-112 - prepaid + rounding (BR-CO-16). With `Expected` (what our database says), the
number, dates, TRNs and the amount due must match too: a document we would submit about
the wrong buyer is refused here, before any ASP sees it.

**Our scope:** AED only (every amount's `currencyID` = the document currency = AED).
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from xml.etree.ElementTree import Element
from xml.sax.saxutils import escape

from cashflow.einvoice.xmlsafe import NS, XmlRefused, parse_root, text

PINT_AE_VERSION = "1.0.4"
CUSTOMIZATION_ID = "urn:peppol:pint:billing-1@ae-1"
PROFILE_ID = "urn:peppol:bis:billing"
INVOICE_NS = "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
CREDIT_NOTE_NS = "urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2"
ROOTS = {"invoice": f"{{{INVOICE_NS}}}Invoice", "credit_note": f"{{{CREDIT_NOTE_NS}}}CreditNote"}
TYPE_CODES = {"invoice": frozenset({"380"}), "credit_note": frozenset({"381"})}
OTHER_TYPES = {"480", "81", "389", "261"}  # out of scope of tax / self-billing: not handled
# 2 MiB: our biggest corpus invoice is ~5 KB; an invoice of ~4,000 lines still fits. A
# Peppol network message can be far bigger (AS4); this is our own limit, not Peppol's.
MAX_INVOICE_BYTES = 2 * 1024 * 1024
CURRENCY = "AED"  # our scope (the tenant's invoices are AED)
STANDARD_RATE = Decimal("5")  # the UAE standard VAT rate, percent (category S)
TRN = re.compile(r"^[0-9]{15}$")  # IBR-132-AE: 15 digits
CENT = Decimal("0.01")
TRANSACTION_TYPE = "00000000"  # BTAE-02 (cbc:ProfileExecutionID): a standard invoice


class InvalidEInvoice(ValueError):
    """The document is refused. `problems` lists every reason (code + words)."""

    def __init__(self, problems: Sequence[Problem]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(p.message for p in self.problems) or "invalid")


@dataclass(frozen=True, slots=True)
class Problem:
    code: str  # a stable slug, e.g. "buyer_trn_mismatch", "totals_payable"
    message: str


@dataclass(frozen=True, slots=True)
class PintLine:
    line_id: str | None
    name: str | None
    quantity: Decimal | None
    net: Decimal | None
    category: str | None
    percent: Decimal | None


@dataclass(frozen=True, slots=True)
class TaxSubtotal:
    taxable: Decimal | None
    tax: Decimal | None
    category: str | None
    percent: Decimal | None


@dataclass(slots=True)
class PintAeInvoice:
    """The fields we read. None = absent; malformed values are in `read_problems`."""

    kind: str  # invoice | credit_note
    customization_id: str | None = None
    profile_id: str | None = None
    number: str | None = None
    issue_date: dt.date | None = None
    due_date: dt.date | None = None
    type_code: str | None = None
    currency: str | None = None
    seller_trn: str | None = None
    seller_name: str | None = None
    buyer_trn: str | None = None
    buyer_id: str | None = None
    buyer_name: str | None = None
    line_net_total: Decimal | None = None
    allowance_total: Decimal | None = None
    charge_total: Decimal | None = None
    tax_exclusive: Decimal | None = None
    tax_total: Decimal | None = None
    tax_inclusive: Decimal | None = None
    prepaid: Decimal | None = None
    rounding: Decimal | None = None
    payable: Decimal | None = None
    subtotals: list[TaxSubtotal] = field(default_factory=list)
    lines: list[PintLine] = field(default_factory=list)
    read_problems: list[Problem] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Expected:
    """What our database says about the invoice (any field None = not checked)."""

    number: str | None = None
    issue_date: dt.date | None = None
    due_date: dt.date | None = None
    seller_trn: str | None = None
    buyer_trn: str | None = None
    payable: Decimal | None = None


# ------------------------------------------------------------------ reading
class _Reader:
    def __init__(self, doc: PintAeInvoice) -> None:
        self.doc = doc

    def amount(self, el: Element, path: str) -> Decimal | None:
        """A money amount: a decimal with at most 2 places, in the document's currency."""
        found = el.find(path, NS)
        if found is None or found.text is None or not found.text.strip():
            return None
        raw = found.text.strip()
        try:
            value = Decimal(raw)
        except InvalidOperation:
            self.doc.read_problems.append(Problem("amount_malformed", f"{path}: not a number"))
            return None
        if not value.is_finite() or value != value.quantize(CENT):
            self.doc.read_problems.append(
                Problem("amount_malformed", f"{path}: more than 2 decimals")
            )
            return None
        unit = found.get("currencyID")
        if unit != self.doc.currency:
            self.doc.read_problems.append(
                Problem(
                    "currency_mixed",
                    f"{path}: currencyID {unit!r} is not the document currency"
                    f" {self.doc.currency!r}",
                )
            )
        return value

    def number(self, el: Element, path: str) -> Decimal | None:
        raw = text(el, path)
        if raw is None:
            return None
        try:
            value = Decimal(raw)
        except InvalidOperation:
            self.doc.read_problems.append(Problem("number_malformed", f"{path}: not a number"))
            return None
        return value if value.is_finite() else None

    def date(self, el: Element, path: str) -> dt.date | None:
        raw = text(el, path)
        if raw is None:
            return None
        try:
            return dt.date.fromisoformat(raw)
        except ValueError:
            self.doc.read_problems.append(Problem("date_malformed", f"{path}: not a date"))
            return None


def read(data: bytes) -> PintAeInvoice:
    """Parse a PINT AE invoice or credit note. Raises `InvalidEInvoice` only when the XML
    itself is refused (unsafe, too big, not well formed, not an Invoice / CreditNote);
    missing or wrong fields are found by `validate`."""
    try:
        root, kind = parse_root(data, max_bytes=MAX_INVOICE_BYTES, roots=ROOTS)
    except XmlRefused as exc:
        raise InvalidEInvoice([Problem("xml_refused", str(exc))]) from None
    doc = PintAeInvoice(kind=kind)
    r = _Reader(doc)
    doc.customization_id = text(root, "cbc:CustomizationID")
    doc.profile_id = text(root, "cbc:ProfileID")
    doc.number = text(root, "cbc:ID")
    doc.issue_date = r.date(root, "cbc:IssueDate")
    doc.currency = text(root, "cbc:DocumentCurrencyCode")
    if kind == "invoice":
        doc.type_code = text(root, "cbc:InvoiceTypeCode")
        doc.due_date = r.date(root, "cbc:DueDate")
        line_tag, qty_tag = "cac:InvoiceLine", "cbc:InvoicedQuantity"
    else:
        doc.type_code = text(root, "cbc:CreditNoteTypeCode")
        doc.due_date = r.date(root, "cac:PaymentMeans/cbc:PaymentDueDate") or r.date(
            root, "cbc:DueDate"
        )
        line_tag, qty_tag = "cac:CreditNoteLine", "cbc:CreditedQuantity"
    seller = "cac:AccountingSupplierParty/cac:Party/"
    buyer = "cac:AccountingCustomerParty/cac:Party/"
    doc.seller_trn = text(root, seller + "cac:PartyTaxScheme/cbc:CompanyID")
    doc.seller_name = text(root, seller + "cac:PartyLegalEntity/cbc:RegistrationName")
    doc.buyer_trn = text(root, buyer + "cac:PartyTaxScheme/cbc:CompanyID")
    doc.buyer_id = text(root, buyer + "cac:PartyIdentification/cbc:ID")
    doc.buyer_name = text(root, buyer + "cac:PartyLegalEntity/cbc:RegistrationName")
    totals = "cac:LegalMonetaryTotal/cbc:"
    doc.line_net_total = r.amount(root, totals + "LineExtensionAmount")
    doc.allowance_total = r.amount(root, totals + "AllowanceTotalAmount")
    doc.charge_total = r.amount(root, totals + "ChargeTotalAmount")
    doc.tax_exclusive = r.amount(root, totals + "TaxExclusiveAmount")
    doc.tax_inclusive = r.amount(root, totals + "TaxInclusiveAmount")
    doc.prepaid = r.amount(root, totals + "PrepaidAmount")
    doc.rounding = r.amount(root, totals + "PayableRoundingAmount")
    doc.payable = r.amount(root, totals + "PayableAmount")
    # The VAT total in the document currency: the TaxTotal that has subtotals (a second
    # TaxTotal, without them, would be in the tax currency; AED-only means it isn't needed).
    tax_totals = root.findall("cac:TaxTotal", NS)
    with_subtotals = [t for t in tax_totals if t.find("cac:TaxSubtotal", NS) is not None]
    main = with_subtotals[0] if with_subtotals else (tax_totals[0] if tax_totals else None)
    if len(with_subtotals) > 1:
        doc.read_problems.append(Problem("tax_total_repeated", "more than one VAT breakdown"))
    if main is not None:
        doc.tax_total = r.amount(main, "cbc:TaxAmount")
        for sub in main.findall("cac:TaxSubtotal", NS):
            doc.subtotals.append(
                TaxSubtotal(
                    taxable=r.amount(sub, "cbc:TaxableAmount"),
                    tax=r.amount(sub, "cbc:TaxAmount"),
                    category=text(sub, "cac:TaxCategory/cbc:ID"),
                    percent=r.number(sub, "cac:TaxCategory/cbc:Percent"),
                )
            )
    for line in root.findall(line_tag, NS):
        doc.lines.append(
            PintLine(
                line_id=text(line, "cbc:ID"),
                name=text(line, "cac:Item/cbc:Name"),
                quantity=r.number(line, qty_tag),
                net=r.amount(line, "cbc:LineExtensionAmount"),
                category=text(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:ID"),
                percent=r.number(line, "cac:Item/cac:ClassifiedTaxCategory/cbc:Percent"),
            )
        )
    return doc


# ------------------------------------------------------------------ checking
def vat_of(taxable: Decimal, percent: Decimal) -> Decimal:
    """BR-CO-17: taxable x rate / 100, rounded to the cent (half up)."""
    return (taxable * percent / Decimal(100)).quantize(CENT, rounding=ROUND_HALF_UP)


def _need(problems: list[Problem], value: object, code: str, message: str) -> bool:
    if value is None:
        problems.append(Problem(code, message))
        return False
    return True


def _totals(doc: PintAeInvoice, problems: list[Problem]) -> None:
    def p(code: str, message: str) -> None:
        problems.append(Problem(code, message))

    if not doc.lines:
        p("no_lines", "the document has no lines")
    nets = [line.net for line in doc.lines]
    if any(n is None for n in nets):
        p("line_net_missing", "a line has no net amount (LineExtensionAmount)")
    for name, value in (
        ("LineExtensionAmount (IBT-106)", doc.line_net_total),
        ("TaxExclusiveAmount (IBT-109)", doc.tax_exclusive),
        ("TaxAmount (IBT-110)", doc.tax_total),
        ("TaxInclusiveAmount (IBT-112)", doc.tax_inclusive),
        ("PayableAmount (IBT-115)", doc.payable),
    ):
        _need(problems, value, "total_missing", f"{name} is missing")
    known = [n for n in nets if n is not None]
    if (
        doc.line_net_total is not None
        and len(known) == len(nets)
        and nets
        and sum(known, Decimal(0)) != doc.line_net_total
    ):
        p("totals_lines", "the line net amounts do not add up to IBT-106 (BR-CO-10)")
    zero = Decimal(0)
    if doc.line_net_total is not None and doc.tax_exclusive is not None:
        want = doc.line_net_total - (doc.allowance_total or zero) + (doc.charge_total or zero)
        if doc.tax_exclusive != want:
            p("totals_net", "IBT-109 is not IBT-106 - allowances + charges (BR-CO-13)")
    if not doc.subtotals:
        p("vat_breakdown_missing", "no VAT breakdown (TaxSubtotal)")
    by_category: dict[tuple[str | None, Decimal | None], Decimal] = defaultdict(Decimal)
    for line in doc.lines:
        if line.net is not None:
            by_category[(line.category, line.percent)] += line.net
    for sub in doc.subtotals:
        if sub.taxable is None or sub.tax is None or sub.percent is None:
            p("vat_breakdown_incomplete", "a VAT breakdown lacks its amounts or rate")
            continue
        if sub.tax != vat_of(sub.taxable, sub.percent):
            p("totals_vat_rate", f"category {sub.category} VAT != taxable x rate (BR-CO-17)")
        if by_category.get((sub.category, sub.percent), zero) != sub.taxable:
            p("totals_category", f"category {sub.category} taxable != its lines (BR-S-08)")
    taxes = [s.tax for s in doc.subtotals]
    if (
        doc.tax_total is not None
        and taxes
        and all(t is not None for t in taxes)
        and sum((t for t in taxes if t is not None), zero) != doc.tax_total
    ):
        p("totals_vat", "IBT-110 is not the sum of the VAT breakdown (BR-CO-14)")
    if (
        doc.tax_exclusive is not None
        and doc.tax_total is not None
        and doc.tax_inclusive is not None
        and doc.tax_inclusive != doc.tax_exclusive + doc.tax_total
    ):
        p("totals_gross", "IBT-112 is not IBT-109 + IBT-110 (BR-CO-15)")
    if doc.tax_inclusive is not None and doc.payable is not None:
        want = doc.tax_inclusive - (doc.prepaid or zero) + (doc.rounding or zero)
        if doc.payable != want:
            p("totals_payable", "IBT-115 is not IBT-112 - prepaid + rounding (BR-CO-16)")


def validate(doc: PintAeInvoice, expected: Expected | None = None) -> list[Problem]:
    """Every problem found (empty = valid for what we check)."""
    problems = list(doc.read_problems)
    p = problems.append
    if doc.customization_id is None or not doc.customization_id.startswith(CUSTOMIZATION_ID):
        p(Problem("not_pint_ae", f"CustomizationID does not start with {CUSTOMIZATION_ID}"))
    if doc.profile_id != PROFILE_ID:
        p(Problem("profile", f"ProfileID is not {PROFILE_ID}"))
    _need(problems, doc.number, "number_missing", "the document number (IBT-001) is missing")
    _need(problems, doc.issue_date, "issue_date_missing", "the issue date (IBT-002) is missing")
    if doc.type_code in OTHER_TYPES:
        p(Problem("type_not_handled", f"type code {doc.type_code}: not a tax invoice/credit note"))
    elif doc.type_code not in TYPE_CODES[doc.kind]:
        p(Problem("type_code", f"type code {doc.type_code!r} is not allowed for a {doc.kind}"))
    if doc.currency is None:
        p(Problem("currency_missing", "the currency (IBT-005) is missing"))
    elif doc.currency != CURRENCY:
        p(Problem("currency_not_aed", f"currency {doc.currency}: only AED invoices are handled"))
    if doc.kind == "invoice" and doc.due_date is None and (doc.payable is None or doc.payable > 0):
        p(Problem("due_date_missing", "the payment due date (IBT-009) is missing (IBR-127-AE)"))
    if doc.due_date and doc.issue_date and doc.due_date < doc.issue_date:
        p(Problem("due_before_issue", "the due date is before the issue date"))
    if doc.seller_trn is None:
        p(Problem("seller_trn_missing", "the seller TRN (IBT-031) is missing (IBR-134-AE)"))
    elif not TRN.match(doc.seller_trn):
        p(Problem("seller_trn_format", "the seller TRN is not 15 digits (IBR-132-AE)"))
    if doc.buyer_trn is not None and not TRN.match(doc.buyer_trn):
        p(Problem("buyer_trn_format", "the buyer TRN is not 15 digits (IBR-132-AE)"))
    if doc.buyer_trn is None and doc.buyer_id is None:
        p(Problem("buyer_id_missing", "no buyer TRN (IBT-048) or id (IBT-046) (IBR-135-AE)"))
    _totals(doc, problems)
    if expected is not None:
        _against(doc, expected, problems)
    return problems


def _against(doc: PintAeInvoice, e: Expected, problems: list[Problem]) -> None:
    def differs(want: object, got: object) -> bool:
        return want is not None and want != got

    if differs(e.number, doc.number):
        problems.append(Problem("number_mismatch", "the number is not our invoice's"))
    if differs(e.issue_date, doc.issue_date):
        problems.append(Problem("issue_date_mismatch", "the issue date is not our invoice's"))
    if differs(e.due_date, doc.due_date) and doc.due_date is not None:
        problems.append(Problem("due_date_mismatch", "the due date is not our invoice's"))
    if differs(e.seller_trn, doc.seller_trn):
        problems.append(Problem("seller_trn_mismatch", "the seller TRN is not ours"))
    if e.buyer_trn is not None and doc.buyer_trn != e.buyer_trn:
        problems.append(
            Problem("buyer_trn_mismatch", "the buyer TRN does not match the customer's TRN")
        )
    if differs(e.payable, doc.payable):
        problems.append(Problem("payable_mismatch", "the amount due is not our invoice's total"))


def check(data: bytes, expected: Expected | None = None) -> PintAeInvoice:
    """Read and validate; raise `InvalidEInvoice` with every problem, else the invoice."""
    doc = read(data)
    problems = validate(doc, expected)
    if problems:
        raise InvalidEInvoice(problems)
    return doc


# ------------------------------------------------------------------ building
@dataclass(frozen=True, slots=True)
class LineFacts:
    description: str
    quantity: Decimal
    gross: Decimal  # the line's VAT-inclusive amount (our invoices are VAT-inclusive)


@dataclass(frozen=True, slots=True)
class InvoiceFacts:
    """Our invoice, as the database holds it (amounts VAT-inclusive, AED)."""

    number: str
    issue_date: dt.date
    due_date: dt.date
    currency: str
    total: Decimal  # VAT-inclusive = the amount due
    seller_trn: str
    seller_name: str
    buyer_trn: str | None
    buyer_name: str
    iban: str | None
    lines: tuple[LineFacts, ...]


@dataclass(frozen=True, slots=True)
class Split:
    nets: list[Decimal]  # each line's net amount
    net: Decimal  # IBT-106 = IBT-109
    vat: Decimal  # IBT-110 = net x 5% rounded (BR-CO-17)
    rounding: Decimal  # IBT-114: payable - (net + VAT), at most one cent either way


def split_vat(facts: InvoiceFacts) -> Split:
    """Our VAT-inclusive invoice as net + 5% VAT, every rule exact.

    The net total is the total / 1.05 rounded; the VAT is the net x 5% rounded. Some totals
    have **no** net for which net + VAT hits them exactly (AED 24,085.00: 22,938.10 + 1,146.91
    = 24,085.01; 22,938.09 + 1,146.90 = 24,084.99), so the cent left over is the **payable
    rounding amount** (IBT-114, BR-CO-16): the amount due stays our invoice's total. Each
    line's net is its gross / 1.05 rounded; the biggest line takes the cents that make the
    lines add up to the net total (BR-CO-10)."""
    if not facts.lines:
        raise InvalidEInvoice([Problem("no_lines", f"{facts.number} has no lines")])
    if sum((x.gross for x in facts.lines), Decimal(0)) != facts.total:
        raise InvalidEInvoice(
            [Problem("lines_not_total", f"{facts.number}: the lines don't add up to the total")]
        )
    factor = 1 + STANDARD_RATE / 100
    net = (facts.total / factor).quantize(CENT, rounding=ROUND_HALF_UP)
    vat = vat_of(net, STANDARD_RATE)
    rounding = facts.total - net - vat
    if abs(rounding) > CENT:  # pragma: no cover - impossible with a 5% rate
        raise InvalidEInvoice([Problem("vat_split", f"{facts.number}: no net/VAT split")])
    nets = [(x.gross / factor).quantize(CENT, rounding=ROUND_HALF_UP) for x in facts.lines]
    biggest = max(range(len(nets)), key=lambda i: nets[i])
    nets[biggest] += net - sum(nets, Decimal(0))
    return Split(nets, net, vat, rounding)


def _party(trn: str | None, name: str, *, endpoint: str | None) -> str:
    end = f'<cbc:EndpointID schemeID="0235">{escape(endpoint)}</cbc:EndpointID>' if endpoint else ""
    tax = (
        f"<cac:PartyTaxScheme><cbc:CompanyID>{escape(trn)}</cbc:CompanyID>"
        "<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme>"
        if trn
        else ""
    )
    return (
        f"<cac:Party>{end}<cac:PostalAddress><cac:Country><cbc:IdentificationCode>AE"
        "</cbc:IdentificationCode></cac:Country></cac:PostalAddress>"
        f"{tax}<cac:PartyLegalEntity><cbc:RegistrationName>{escape(name)}"
        "</cbc:RegistrationName></cac:PartyLegalEntity></cac:Party>"
    )


def build_invoice_xml(facts: InvoiceFacts) -> bytes:
    """A PINT AE tax invoice (380) for our invoice. It passes `check(..., expected)`."""
    if facts.currency != CURRENCY:
        raise InvalidEInvoice([Problem("currency_not_aed", f"{facts.number}: not AED")])
    split = split_vat(facts)
    nets, net, vat = split.nets, split.net, split.vat
    c = f'currencyID="{CURRENCY}"'
    tax_category = (
        "<cac:TaxCategory><cbc:ID>S</cbc:ID><cbc:Percent>5</cbc:Percent>"
        "<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:TaxCategory>"
    )
    lines = []
    for no, (line, line_net) in enumerate(zip(facts.lines, nets, strict=True), start=1):
        price = (line_net / line.quantity).quantize(CENT, rounding=ROUND_HALF_UP)
        lines.append(
            f"<cac:InvoiceLine><cbc:ID>{no}</cbc:ID>"
            f'<cbc:InvoicedQuantity unitCode="C62">{line.quantity.normalize():f}'
            "</cbc:InvoicedQuantity>"
            f"<cbc:LineExtensionAmount {c}>{line_net}</cbc:LineExtensionAmount>"
            f"<cac:Item><cbc:Name>{escape(line.description[:200])}</cbc:Name>"
            "<cac:ClassifiedTaxCategory><cbc:ID>S</cbc:ID><cbc:Percent>5</cbc:Percent>"
            "<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:ClassifiedTaxCategory>"
            f"</cac:Item><cac:Price><cbc:PriceAmount {c}>{price}</cbc:PriceAmount></cac:Price>"
            "</cac:InvoiceLine>"
        )
    payment = (
        "<cac:PaymentMeans><cbc:PaymentMeansCode>30</cbc:PaymentMeansCode>"
        f"<cac:PayeeFinancialAccount><cbc:ID>{escape(facts.iban)}</cbc:ID>"
        "</cac:PayeeFinancialAccount></cac:PaymentMeans>"
        if facts.iban
        else ""
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Invoice xmlns="{INVOICE_NS}" xmlns:cac="{NS["cac"]}" xmlns:cbc="{NS["cbc"]}">'
        f"<cbc:CustomizationID>{CUSTOMIZATION_ID}</cbc:CustomizationID>"
        f"<cbc:ProfileID>{PROFILE_ID}</cbc:ProfileID>"
        f"<cbc:ProfileExecutionID>{TRANSACTION_TYPE}</cbc:ProfileExecutionID>"
        f"<cbc:ID>{escape(facts.number)}</cbc:ID>"
        f"<cbc:IssueDate>{facts.issue_date.isoformat()}</cbc:IssueDate>"
        f"<cbc:DueDate>{facts.due_date.isoformat()}</cbc:DueDate>"
        "<cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode>"
        f"<cbc:DocumentCurrencyCode>{CURRENCY}</cbc:DocumentCurrencyCode>"
        "<cac:AccountingSupplierParty>"
        f"{_party(facts.seller_trn, facts.seller_name, endpoint=facts.seller_trn)}"
        "</cac:AccountingSupplierParty><cac:AccountingCustomerParty>"
        f"{_party(facts.buyer_trn, facts.buyer_name, endpoint=facts.buyer_trn)}"
        f"</cac:AccountingCustomerParty>{payment}"
        f"<cac:TaxTotal><cbc:TaxAmount {c}>{vat}</cbc:TaxAmount><cac:TaxSubtotal>"
        f"<cbc:TaxableAmount {c}>{net}</cbc:TaxableAmount><cbc:TaxAmount {c}>{vat}"
        f"</cbc:TaxAmount>{tax_category}</cac:TaxSubtotal></cac:TaxTotal>"
        f"<cac:LegalMonetaryTotal><cbc:LineExtensionAmount {c}>{net}</cbc:LineExtensionAmount>"
        f"<cbc:TaxExclusiveAmount {c}>{net}</cbc:TaxExclusiveAmount>"
        f"<cbc:TaxInclusiveAmount {c}>{net + vat}</cbc:TaxInclusiveAmount>"
        + (
            f"<cbc:PayableRoundingAmount {c}>{split.rounding}</cbc:PayableRoundingAmount>"
            if split.rounding
            else ""
        )
        + f"<cbc:PayableAmount {c}>{facts.total}</cbc:PayableAmount></cac:LegalMonetaryTotal>"
        f"{''.join(lines)}</Invoice>"
    )
    return xml.encode("utf-8")
