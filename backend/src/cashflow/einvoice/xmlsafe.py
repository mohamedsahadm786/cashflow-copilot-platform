"""Parsing XML that comes from outside (BLUEPRINT 19; the 1.7 camt.053 rules, BUILD_LOG #016).

Always `defusedxml` with `forbid_dtd=True`: a DTD, an entity declaration or an external
reference is refused before anything is expanded (XXE, "billion laughs"). The size is
checked **before** parsing, and the root element's namespace and name must be exactly the
ones expected: a document of another kind is refused, never half-read.
"""

from __future__ import annotations

from xml.etree.ElementTree import Element  # the type only; parsing is done by defusedxml

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

CBC = "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
CAC = "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
NS = {"cbc": CBC, "cac": CAC}


class XmlRefused(ValueError):
    """The XML can't be read safely or is not the expected document. The message is a
    short reason in our words (never the document's content)."""


def parse_root(data: bytes, *, max_bytes: int, roots: dict[str, str]) -> tuple[Element, str]:
    """The root element and which of `roots` ({namespace: local name} → our kind) it is.

    `roots` maps a kind (e.g. "invoice") to "{namespace}LocalName"."""
    if not isinstance(data, bytes):
        raise XmlRefused("not bytes")
    if len(data) > max_bytes:
        raise XmlRefused(f"too large ({len(data)} bytes, limit {max_bytes})")
    if not data.strip():
        raise XmlRefused("empty document")
    try:
        root = fromstring(data, forbid_dtd=True)
    except DefusedXmlException as exc:
        raise XmlRefused("the XML uses a DTD or entities, which are not allowed") from exc
    except ParseError as exc:
        raise XmlRefused(f"not well-formed XML (line {exc.position[0]})") from exc
    for kind, tag in roots.items():
        if root.tag == tag:
            return root, kind
    raise XmlRefused("not the expected document (root element or namespace)")


def text(el: Element, path: str) -> str | None:
    """The stripped text at `path` (cbc:/cac: prefixes), None when absent or blank."""
    found = el.find(path, NS)
    if found is None or found.text is None or not found.text.strip():
        return None
    return found.text.strip()
