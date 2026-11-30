"""E-invoicing without a database (phase 4.3): the PINT AE reader and checks on every corpus
sample, the negatives (a missing TRN, totals off by one cent, the wrong currency, XXE, an
oversized file), the builder, the MLS reader, the Standard Webhooks signature (valid, wrong
secret, tampered body, the ±5-minute boundary with an injected clock, two secrets during a
rotation) and the status precedence table."""

from __future__ import annotations

import base64
import datetime as dt
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from cashflow.config import REPO_ROOT
from cashflow.db.enums import EInvoiceStatus, EInvoiceVerdict
from cashflow.einvoice import pint_ae, signing
from cashflow.einvoice.mls import MlsRefused, build_mls_xml, parse_mls
from cashflow.einvoice.mock_asp import webhook_body
from cashflow.einvoice.provider import rotated, secrets_blob
from cashflow.einvoice.service import transition

CORPUS = REPO_ROOT / "corpus"
INVOICES = sorted((CORPUS / "einvoices" / "invoices").glob("*.xml"))
MLS = {p.stem.removeprefix("MLS-"): p for p in (CORPUS / "einvoices" / "mls").glob("*.xml")}
MASTER = json.loads((CORPUS / "master_data.json").read_text(encoding="utf-8"))
SELLER_TRN = MASTER["tenant"]["trn"]
ERP = {
    i["invoice_number"]: i
    for i in json.loads((CORPUS / "odoo_seeds" / "invoices.json").read_text(encoding="utf-8"))
}
TRN_BY_CODE = {c["code"]: c["trn"] for c in MASTER["customers"]}
NOW = 1_764_590_400.0  # 1 Dec 2026 12:00 UTC, as the injected clock


def expected_for(number: str) -> pint_ae.Expected:
    inv = ERP[number]
    return pint_ae.Expected(
        number=number,
        issue_date=dt.date.fromisoformat(inv["issued_date"]),
        due_date=dt.date.fromisoformat(inv["due_date"]),
        seller_trn=SELLER_TRN,
        buyer_trn=TRN_BY_CODE[inv["customer_code"]],
        payable=Decimal(str(inv["amount_aed"])).quantize(Decimal("0.01")),
    )


def sample(name: str = "INV-2026-0019") -> bytes:
    return (CORPUS / "einvoices" / "invoices" / f"{name}.xml").read_bytes()


def codes(data: bytes, expected: pint_ae.Expected | None = None) -> set[str]:
    return {p.code for p in pint_ae.validate(pint_ae.read(data), expected)}


# ================================================================== the corpus
def test_the_corpus_has_einvoices_and_an_mls_for_each() -> None:
    assert INVOICES, "corpus/einvoices/invoices is empty"
    assert {p.stem for p in INVOICES} == set(MLS)


@pytest.mark.parametrize("path", INVOICES, ids=[p.stem for p in INVOICES])
def test_every_corpus_invoice_is_read(path: Path) -> None:
    doc = pint_ae.read(path.read_bytes())
    assert doc.kind == "invoice" and doc.number == path.stem
    assert doc.customization_id == pint_ae.CUSTOMIZATION_ID
    assert doc.currency == "AED" and doc.lines
    assert doc.payable == expected_for(path.stem).payable  # exact cents, the ERP's total


def test_our_checks_predict_the_asp_on_every_corpus_sample() -> None:
    """Valid by our checks ⇔ the corpus MLS accepted it (AB/AP); each RE has our reason."""
    for path in INVOICES:
        found = codes(path.read_bytes(), expected_for(path.stem))
        mls = parse_mls(MLS[path.stem].read_bytes())
        assert (not found) == (mls.code != "RE"), (path.stem, found, mls.code)
        if mls.reason_code == "BV":
            assert "buyer_trn_mismatch" in found, path.stem
        if mls.reason_code == "SV":
            assert "due_date_missing" in found, path.stem
    rejected = [p.stem for p in INVOICES if parse_mls(MLS[p.stem].read_bytes()).code == "RE"]
    assert rejected  # the corpus has rejections to predict (derived, not a fixed count)


@pytest.mark.parametrize("name", sorted(MLS), ids=sorted(MLS))
def test_every_corpus_mls_is_read(name: str) -> None:
    mls = parse_mls(MLS[name].read_bytes())
    assert mls.code in {"AB", "AP", "RE"} and mls.document_ref == name
    assert (mls.code == "RE") == (mls.reason_code is not None)
    if mls.code == "RE":
        assert mls.reason_text


# ================================================================== negatives
def _swap(data: bytes, old: str, new: str, count: int = 1) -> bytes:
    text = data.decode()
    assert text.count(old) >= count, old
    return text.replace(old, new, count).encode()


def test_a_missing_seller_trn_is_refused() -> None:
    data = _swap(sample(), f"<cbc:CompanyID>{SELLER_TRN}</cbc:CompanyID>", "")
    assert "seller_trn_missing" in codes(data)


def test_a_buyer_trn_of_another_customer_is_refused() -> None:
    assert "buyer_trn_mismatch" in codes(sample("INV-2026-0016"), expected_for("INV-2026-0016"))


def test_a_malformed_trn_is_refused() -> None:
    data = _swap(sample(), "100000000000002</cbc:CompanyID>", "1000-0002</cbc:CompanyID>")
    assert "buyer_trn_format" in codes(data)


@pytest.mark.parametrize(
    ("element", "code"),
    [
        ("PayableAmount", "totals_payable"),
        ("TaxInclusiveAmount", "totals_gross"),
        ("TaxExclusiveAmount", "totals_net"),
    ],
)
def test_a_total_off_by_one_cent_is_refused(element: str, code: str) -> None:
    doc = pint_ae.read(sample())
    value = getattr(
        doc,
        {"PayableAmount": "payable", "TaxInclusiveAmount": "tax_inclusive"}.get(
            element, "tax_exclusive"
        ),
    )
    off = value + Decimal("0.01")
    data = _swap(
        sample(),
        f'<cbc:{element} currencyID="AED">{value}<',
        f'<cbc:{element} currencyID="AED">{off}<',
    )
    assert code in codes(data)


def test_a_line_off_by_one_cent_is_refused() -> None:
    data = _swap(sample(), ">3866.67<", ">3866.68<")
    assert {"totals_lines", "totals_category"} <= codes(data)


def test_vat_off_by_one_cent_is_refused() -> None:
    data = _swap(sample(), ">1070.71<", ">1070.72<", count=2)
    assert "totals_vat_rate" in codes(data)


def test_a_wrong_currency_is_refused() -> None:
    data = sample().decode().replace("AED", "USD").encode()
    assert "currency_not_aed" in codes(data)


def test_mixed_currencies_are_refused() -> None:
    data = _swap(sample(), 'PayableAmount currencyID="AED"', 'PayableAmount currencyID="USD"')
    assert "currency_mixed" in codes(data)


def test_more_than_two_decimals_are_refused() -> None:
    data = _swap(sample(), ">22485.00<", ">22485.001<")
    assert "amount_malformed" in codes(data)


def test_a_missing_due_date_is_refused_on_an_invoice() -> None:
    assert "due_date_missing" in codes(sample("INV-2026-0078"))


def test_another_document_kind_is_refused() -> None:
    data = _swap(sample(), "urn:peppol:pint:billing-1@ae-1", "urn:cen.eu:en16931:2017")
    assert "not_pint_ae" in codes(data)
    data = _swap(sample(), "<cbc:InvoiceTypeCode>380<", "<cbc:InvoiceTypeCode>480<")
    assert "type_not_handled" in codes(data)


XXE = b"""<?xml version="1.0"?>
<!DOCTYPE Invoice [<!ENTITY x SYSTEM "file:///etc/passwd">]>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2">&x;</Invoice>"""
LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;">]>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2">&lol2;</Invoice>"""


@pytest.mark.parametrize("data", [XXE, LAUGHS], ids=["xxe", "billion-laughs"])
def test_dtds_and_entities_are_refused(data: bytes) -> None:
    with pytest.raises(pint_ae.InvalidEInvoice, match="DTD or entities"):
        pint_ae.read(data)
    with pytest.raises(MlsRefused, match="DTD or entities"):
        parse_mls(data)


def test_an_oversized_file_is_refused_before_parsing() -> None:
    data = sample() + b" " * pint_ae.MAX_INVOICE_BYTES
    with pytest.raises(pint_ae.InvalidEInvoice, match="too large"):
        pint_ae.read(data)


def test_another_root_or_namespace_is_refused() -> None:
    with pytest.raises(pint_ae.InvalidEInvoice, match="not the expected document"):
        pint_ae.read(sample().replace(b"xsd:Invoice-2", b"xsd:Order-2"))
    with pytest.raises(pint_ae.InvalidEInvoice, match="not well-formed"):
        pint_ae.read(b"<Invoice")


def test_check_lists_every_problem() -> None:
    with pytest.raises(pint_ae.InvalidEInvoice) as caught:
        pint_ae.check(sample("INV-2026-0016"), expected_for("INV-2026-0016"))
    assert [p.code for p in caught.value.problems] == ["buyer_trn_mismatch"]


# ================================================================== the builder
def facts(number: str = "INV-2026-0076") -> pint_ae.InvoiceFacts:
    inv = ERP[number]
    return pint_ae.InvoiceFacts(
        number=number,
        issue_date=dt.date.fromisoformat(inv["issued_date"]),
        due_date=dt.date.fromisoformat(inv["due_date"]),
        currency="AED",
        total=Decimal(str(inv["amount_aed"])).quantize(Decimal("0.01")),
        seller_trn=SELLER_TRN,
        seller_name=MASTER["tenant"]["name"],
        buyer_trn=TRN_BY_CODE[inv["customer_code"]],
        buyer_name=inv["customer_name"],
        iban=MASTER["tenant"]["bank_account_iban"],
        lines=tuple(
            pint_ae.LineFacts(
                line["description"],
                Decimal(str(line["quantity"])),
                (Decimal(str(line["quantity"])) * Decimal(str(line["unit_price_aed"]))).quantize(
                    Decimal("0.01")
                ),
            )
            for line in inv["line_items"]
        ),
    )


def test_al_noor_inv_0076_is_built_and_passes_our_checks() -> None:
    doc = pint_ae.check(pint_ae.build_invoice_xml(facts()), expected_for("INV-2026-0076"))
    assert doc.payable == Decimal("24085.00")
    assert doc.tax_exclusive is not None and doc.tax_total is not None
    # No net hits AED 24,085.00 exactly with 5% VAT rounded to the cent, so one cent is the
    # payable rounding amount (IBT-114): 22,938.10 + 1,146.91 - 0.01 = 24,085.00.
    assert (doc.tax_exclusive, doc.tax_total, doc.rounding) == (
        Decimal("22938.10"),
        Decimal("1146.91"),
        Decimal("-0.01"),
    )
    assert doc.tax_total == pint_ae.vat_of(doc.tax_exclusive, Decimal(5))


def test_every_corpus_invoice_builds_exactly() -> None:
    """Net + 5% VAT = the VAT-inclusive total, to the cent, for every ERP invoice."""
    for number in ERP:
        pint_ae.check(pint_ae.build_invoice_xml(facts(number)), expected_for(number))


def test_the_builder_escapes_text() -> None:
    built = pint_ae.build_invoice_xml(replace(facts(), buyer_name="A & B <Trading>"))
    assert pint_ae.read(built).buyer_name == "A & B <Trading>"


def test_lines_that_dont_add_up_are_not_built() -> None:
    f = facts()
    with pytest.raises(pint_ae.InvalidEInvoice, match="don't add up"):
        pint_ae.build_invoice_xml(replace(f, total=f.total + 1))


# ================================================================== MLS
def test_an_mls_round_trips() -> None:
    xml = build_mls_xml(
        mls_id="MLS-1",
        issue_date=dt.date(2026, 12, 1),
        code="RE",
        document_ref="doc_1",
        reason_code="BV",
        reason_text="Buyer TRN does not match",
    )
    mls = parse_mls(xml)
    assert (mls.code, mls.reason_code, mls.reason_text, mls.document_ref) == (
        "RE",
        "BV",
        "Buyer TRN does not match",
        "doc_1",
    )


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        (">AP<", ">PD<", "ResponseCode"),  # an Invoice Response code, not MLS
        ("urn:peppol:edec:mls:1.0<", "urn:other:1.0<", "CustomizationID"),
        (">urn:peppol:edec:mls<", ">urn:other<", "ProfileID"),
    ],
)
def test_an_mls_with_wrong_identifiers_or_codes_is_refused(old: str, new: str, why: str) -> None:
    data = MLS["INV-2026-0003"].read_bytes().decode().replace(old, new).encode()
    with pytest.raises(MlsRefused, match=why):
        parse_mls(data)


def test_an_unknown_reason_code_is_refused() -> None:
    data = MLS["INV-2026-0016"].read_bytes().replace(b">BV<", b">ZZ<")
    with pytest.raises(MlsRefused, match="StatusReasonCode"):
        parse_mls(data)


# ================================================================== signatures
SECRET = "whsec_" + base64.b64encode(bytes(range(32))).decode()
OLD = "whsec_" + base64.b64encode(bytes(range(32, 64))).decode()
BODY = webhook_body("doc_1", b"<x/>", dt.datetime(2026, 12, 1, tzinfo=dt.UTC))


def signed(secrets: list[str], stamp: int = int(NOW), body: bytes = BODY) -> dict[str, str]:
    return signing.headers(secrets, "msg_1", stamp, body)


def test_a_valid_signature_passes() -> None:
    v = signing.verify([SECRET], signed([SECRET]), BODY, now=NOW)
    assert (v.msg_id, v.timestamp, v.secret_index) == ("msg_1", int(NOW), 0)


def test_the_signature_is_the_standard_webhooks_one() -> None:
    """v1 = base64(HMAC-SHA256(key, "id.timestamp.body")), the key = base64-decoded secret."""
    import hashlib
    import hmac

    key = bytes(range(32))
    want = base64.b64encode(
        hmac.new(key, b"msg_1." + str(int(NOW)).encode() + b"." + BODY, hashlib.sha256).digest()
    ).decode()
    assert signing.sign(SECRET, "msg_1", int(NOW), BODY) == f"v1,{want}"


def test_a_wrong_secret_fails() -> None:
    with pytest.raises(signing.SignatureError):
        signing.verify([SECRET], signed([OLD]), BODY, now=NOW)


def test_a_tampered_body_fails() -> None:
    with pytest.raises(signing.SignatureError):
        signing.verify([SECRET], signed([SECRET]), BODY.replace(b"doc_1", b"doc_2"), now=NOW)


@pytest.mark.parametrize("skew", [-300, 300, 0])
def test_five_minutes_either_way_is_accepted(skew: int) -> None:
    stamp = int(NOW) + skew
    signing.verify([SECRET], signed([SECRET], stamp), BODY, now=NOW)


@pytest.mark.parametrize("skew", [-301, 301, -86_400])
def test_beyond_five_minutes_either_way_fails(skew: int) -> None:
    stamp = int(NOW) + skew
    with pytest.raises(signing.SignatureError, match="window"):
        signing.verify([SECRET], signed([SECRET], stamp), BODY, now=NOW)


def test_two_secrets_during_a_rotation() -> None:
    # The receiver holds the new and the old secret: a sender still on the old one passes...
    assert signing.verify([SECRET, OLD], signed([OLD]), BODY, now=NOW).secret_index == 1
    # ...and a sender signing with both (Standard Webhooks' list) passes on the new one.
    assert signing.verify([SECRET], signed([OLD, SECRET]), BODY, now=NOW).secret_index == 0
    # Once the old one is retired, it fails.
    with pytest.raises(signing.SignatureError):
        signing.verify([SECRET], signed([OLD]), BODY, now=NOW)


def test_rotation_keeps_at_most_two() -> None:
    assert rotated([OLD], SECRET) == [SECRET, OLD]
    assert rotated([SECRET, OLD], "whsec_" + base64.b64encode(bytes(24)).decode())[1] == SECRET
    with pytest.raises(ValueError):
        secrets_blob([SECRET, OLD, SECRET])


@pytest.mark.parametrize("drop", ["webhook-id", "webhook-timestamp", "webhook-signature"])
def test_missing_headers_fail(drop: str) -> None:
    h = signed([SECRET])
    del h[drop]
    with pytest.raises(signing.SignatureError):
        signing.verify([SECRET], h, BODY, now=NOW)


def test_other_signature_versions_are_skipped_not_trusted() -> None:
    h = signed([SECRET])
    h["webhook-signature"] = "v1a,abc " + h["webhook-signature"].replace("v1,", "v2a,")
    with pytest.raises(signing.SignatureError):
        signing.verify([SECRET], h, BODY, now=NOW)


@pytest.mark.parametrize(
    "bad", ["secret", "whsec_!!!", "whsec_" + base64.b64encode(b"short").decode()]
)
def test_bad_secrets_are_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        signing.secret_key(bad)


def test_new_secrets_are_valid_and_differ() -> None:
    a, b = signing.new_secret(), signing.new_secret()
    assert a != b and len(signing.secret_key(a)) == 32


# ================================================================== precedence
S, V = EInvoiceStatus, EInvoiceVerdict
TABLE = {
    (S.SUBMITTED, "AB"): (S.RECEIVED, V.APPLIED),
    (S.SUBMITTED, "AP"): (S.ACCEPTED, V.APPLIED),  # AP before AB: fine
    (S.SUBMITTED, "RE"): (S.REJECTED, V.APPLIED),
    (S.RECEIVED, "AB"): (S.RECEIVED, V.STALE),
    (S.RECEIVED, "AP"): (S.ACCEPTED, V.APPLIED),
    (S.RECEIVED, "RE"): (S.REJECTED, V.APPLIED),
    (S.ACCEPTED, "AB"): (S.ACCEPTED, V.STALE),  # the late AB after AP
    (S.ACCEPTED, "AP"): (S.ACCEPTED, V.REPEAT),
    (S.ACCEPTED, "RE"): (S.ACCEPTED, V.CONFLICT),
    (S.REJECTED, "AB"): (S.REJECTED, V.STALE),  # a stale AB after RE
    (S.REJECTED, "AP"): (S.REJECTED, V.CONFLICT),
    (S.REJECTED, "RE"): (S.REJECTED, V.REPEAT),
}


@pytest.mark.parametrize(("start", "code"), list(TABLE), ids=[f"{s}-{c}" for s, c in TABLE])
def test_status_precedence(start: EInvoiceStatus, code: str) -> None:
    assert transition(start, code) == TABLE[(start, code)]


def test_the_table_covers_every_status_and_code() -> None:
    assert {(s, c) for s in EInvoiceStatus for c in ("AB", "AP", "RE")} == set(TABLE)
