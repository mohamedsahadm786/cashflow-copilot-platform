"""The ASP connection and the `EInvoiceProvider` interface (phase 4.3, ADR-029).

An ASP connection (`connections.kind = 'asp'`) holds:
- **config** (not secret): `{"url": "mock://asp" | <the ASP's API>, "seller_trn": "<15 digits>",
  "seller_name": "<legal name>"}`: the seller's identity as registered with the ASP;
- **secret** (sealed, `cashflow.security.envelope`): `{"webhook_secrets": ["whsec_…", …]}`,
  newest first, at most 2 (rotation: both verify until the old one is retired).

`EInvoiceProvider.submit` hands one PINT AE document to the ASP and returns the ASP's id
for it; the status comes back later, by the signed webhook. Only the mock ASP exists
(`mock://asp`, dev and test only); a real ASP is a new adapter behind the same interface.
"""

from __future__ import annotations

import json
import re
from typing import Protocol

from cashflow.connectors.base import PermanentConnectorError
from cashflow.db.enums import ConnectionKind
from cashflow.db.models.integrations import Connection
from cashflow.einvoice.signing import MAX_SECRETS, new_secret, secret_key
from cashflow.security.envelope import Kms
from cashflow.sync.connections import read_secret

MOCK_URL = "mock://asp"
TRN = re.compile(r"^[0-9]{15}$")


class ProviderRefused(Exception):
    """The ASP refused the document at once (it said why); nothing was submitted."""


class EInvoiceProvider(Protocol):
    async def submit(self, xml: bytes, *, document_number: str) -> str:
        """Hand the document to the ASP; return the ASP's document id."""
        ...


def asp_config(seller_trn: str, seller_name: str, url: str = MOCK_URL) -> dict[str, str]:
    if not TRN.match(seller_trn):
        raise ValueError("the seller TRN is 15 digits")
    if not 1 <= len(seller_name) <= 200:
        raise ValueError("the seller name is 1-200 characters")
    return {"url": url, "seller_trn": seller_trn, "seller_name": seller_name}


def secrets_blob(secrets: list[str]) -> str:
    """The sealed secret's plaintext (checked: 1-2 valid `whsec_` secrets)."""
    if not 1 <= len(secrets) <= MAX_SECRETS:
        raise ValueError(f"1 to {MAX_SECRETS} webhook secrets")
    for s in secrets:
        secret_key(s)
    return json.dumps({"webhook_secrets": secrets})


def new_secrets_blob() -> str:
    return secrets_blob([new_secret()])


def webhook_secrets(kms: Kms, connection: Connection) -> list[str]:
    """The connection's active webhook secrets, newest first (opened in memory only)."""
    if connection.kind is not ConnectionKind.ASP:
        raise PermanentConnectorError(f"connection {connection.id} is not an ASP")
    try:
        data = json.loads(read_secret(kms, connection))
        secrets = [str(s) for s in data["webhook_secrets"]]
        secrets_blob(secrets)  # validates
    except (KeyError, TypeError, ValueError):
        raise PermanentConnectorError(f"connection {connection.id}: bad webhook secrets") from None
    return secrets


def rotated(current: list[str], fresh: str) -> list[str]:
    """Rotation: the new secret first, the newest old one kept (both verify) until retired."""
    return [fresh, current[0]]
