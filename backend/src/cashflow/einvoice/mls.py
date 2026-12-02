"""Peppol Message Level Status (MLS 1.0.0, 22 May 2025; ADR-029): what the ASP tells us about
an e-invoice we sent. A UBL 2.1 `ApplicationResponse`:

    CustomizationID   urn:peppol:edec:mls:1.0          ProfileID  urn:peppol:edec:mls
    ID, IssueDate
    DocumentResponse / Response / ResponseCode         AB | AP | RE
    DocumentResponse / Response / Description          free text (optional)
    DocumentResponse / DocumentReference / ID          the document it is about
    DocumentResponse / LineResponse / Response / Status / StatusReasonCode   BV | BW | FD | SV
    (the corpus also puts the reason on DocumentResponse / Response / Status: both are read)

Codes (docs.peppol.eu/edelivery/specs/mls/v1.0.0): **AP** delivered to the buyer (C4) with
confirmation; **AB** delivered without confirmation; **RE** rejected (not conformant, or the
delivery failed), the only negative code. Reasons: BV business rule violation (fatal), BW
business rule violation (warning), FD failure of delivery, SV syntax violation.

**MLS is technical, never payment** (the 0.3 finding): AP means "the buyer's side has the
file", not "the buyer will pay" and never "paid".
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from xml.sax.saxutils import escape

from cashflow.einvoice.xmlsafe import NS, XmlRefused, parse_root, text

MLS_VERSION = "1.0.0"
CUSTOMIZATION_ID = "urn:peppol:edec:mls:1.0"
PROFILE_ID = "urn:peppol:edec:mls"
APPLICATION_RESPONSE_NS = "urn:oasis:names:specification:ubl:schema:xsd:ApplicationResponse-2"
ROOTS = {"mls": f"{{{APPLICATION_RESPONSE_NS}}}ApplicationResponse"}
CODES = frozenset({"AB", "AP", "RE"})
REASONS = {
    "BV": "Business rule violation, fatal",
    "BW": "Business rule violation, warning",
    "FD": "Failure of delivery",
    "SV": "Syntax violation",
}
MAX_MLS_BYTES = 256 * 1024  # an MLS is ~1 KB; many line responses still fit
MAX_TEXT = 500  # we keep at most this much of the ASP's description


class MlsRefused(ValueError):
    """Not a usable MLS (unsafe XML, wrong identifiers, an unknown code)."""


@dataclass(frozen=True, slots=True)
class MlsStatus:
    mls_id: str
    issue_date: dt.date | None
    code: str  # AB | AP | RE
    document_ref: str
    reason_code: str | None  # the first reason code (BV/BW/FD/SV), RE only
    reason_text: str | None  # the ASP's words, at most MAX_TEXT characters


def parse_mls(data: bytes) -> MlsStatus:
    try:
        root, _ = parse_root(data, max_bytes=MAX_MLS_BYTES, roots=ROOTS)
    except XmlRefused as exc:
        raise MlsRefused(str(exc)) from None
    if text(root, "cbc:CustomizationID") != CUSTOMIZATION_ID:
        raise MlsRefused(f"CustomizationID is not {CUSTOMIZATION_ID}")
    if text(root, "cbc:ProfileID") != PROFILE_ID:
        raise MlsRefused(f"ProfileID is not {PROFILE_ID}")
    mls_id = text(root, "cbc:ID")
    if mls_id is None:
        raise MlsRefused("the MLS has no ID")
    issued = text(root, "cbc:IssueDate")
    try:
        issue_date = dt.date.fromisoformat(issued) if issued else None
    except ValueError:
        raise MlsRefused("IssueDate is not a date") from None
    responses = root.findall("cac:DocumentResponse", NS)
    if len(responses) != 1:
        raise MlsRefused(f"{len(responses)} DocumentResponse elements (exactly one expected)")
    doc = responses[0]
    code = text(doc, "cac:Response/cbc:ResponseCode")
    if code not in CODES:
        raise MlsRefused(f"ResponseCode {code!r} is not AB, AP or RE")
    ref = text(doc, "cac:DocumentReference/cbc:ID")
    if ref is None:
        raise MlsRefused("the MLS names no document (DocumentReference/ID)")
    reasons = [
        t.strip()
        for el in (
            doc.findall("cac:Response/cac:Status/cbc:StatusReasonCode", NS)
            + doc.findall("cac:LineResponse/cac:Response/cac:Status/cbc:StatusReasonCode", NS)
        )
        if (t := el.text) and t.strip()
    ]
    unknown = [r for r in reasons if r not in REASONS]
    if unknown:
        raise MlsRefused(f"unknown StatusReasonCode {unknown[0]!r}")
    texts = [
        t.strip()
        for el in (
            doc.findall("cac:Response/cbc:Description", NS)
            + doc.findall("cac:LineResponse/cac:Response/cbc:Description", NS)
        )
        if (t := el.text) and t.strip()
    ]
    if code != "RE":
        # A positive status carries no reason (a BW warning may ride along: not ours to act on).
        return MlsStatus(mls_id, issue_date, code, ref, None, None)
    reason_text = "; ".join(texts)[:MAX_TEXT] or None
    return MlsStatus(mls_id, issue_date, code, ref, reasons[0] if reasons else None, reason_text)


def build_mls_xml(
    *,
    mls_id: str,
    issue_date: dt.date,
    code: str,
    document_ref: str,
    reason_code: str | None = None,
    reason_text: str | None = None,
) -> bytes:
    """An MLS as an ASP sends it (the mock ASP and the tests)."""
    if code not in CODES:
        raise ValueError(f"not an MLS code: {code!r}")
    if reason_code is not None and reason_code not in REASONS:
        raise ValueError(f"not an MLS reason code: {reason_code!r}")
    line = ""
    if code == "RE":
        line = (
            "<cac:LineResponse><cac:LineReference><cbc:LineID>NA</cbc:LineID>"
            "</cac:LineReference><cac:Response>"
            f"<cbc:Description>{escape(reason_text or '')}</cbc:Description>"
            f"<cac:Status><cbc:StatusReasonCode>{reason_code or 'BV'}</cbc:StatusReasonCode>"
            "</cac:Status></cac:Response></cac:LineResponse>"
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<ApplicationResponse xmlns="{APPLICATION_RESPONSE_NS}" xmlns:cac="{NS["cac"]}"'
        f' xmlns:cbc="{NS["cbc"]}">'
        f"<cbc:CustomizationID>{CUSTOMIZATION_ID}</cbc:CustomizationID>"
        f"<cbc:ProfileID>{PROFILE_ID}</cbc:ProfileID>"
        f"<cbc:ID>{escape(mls_id)}</cbc:ID><cbc:IssueDate>{issue_date.isoformat()}</cbc:IssueDate>"
        "<cac:SenderParty><cac:PartyIdentification><cbc:ID>C3-BUYER-ASP</cbc:ID>"
        "</cac:PartyIdentification></cac:SenderParty><cac:ReceiverParty>"
        "<cac:PartyIdentification><cbc:ID>C2-SUPPLIER-ASP</cbc:ID></cac:PartyIdentification>"
        "</cac:ReceiverParty><cac:DocumentResponse>"
        f"<cac:Response><cbc:ResponseCode>{code}</cbc:ResponseCode></cac:Response>"
        f"<cac:DocumentReference><cbc:ID>{escape(document_ref)}</cbc:ID></cac:DocumentReference>"
        f"{line}</cac:DocumentResponse></ApplicationResponse>"
    )
    return xml.encode("utf-8")
