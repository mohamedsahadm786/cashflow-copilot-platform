"""Who an identity provider says the user is, and whether that's enough (section 12.2, 2.7).

Agreed with the user 23 Nov 2026, from Microsoft's and Google's own guidance:

| | identified by | the token must also show |
|---|---|---|
| Entra | `iss` (one directory) + `oid` | `tid` = the customer's registered directory |
| Google | `iss` + `sub` | `hd` (Workspace domain) allowed, `email_verified` true |

**Never the email** to identify someone: Entra may carry an email nobody verified, and both
let an address be renamed or reassigned (the "nOAuth" takeover class, Microsoft: "migrate off
email claims"; Google: "use `sub`, not email"). The email is used once, at the first login, to
find the user a tenant admin invited, and only after the directory or domain check passed.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from cashflow.db.enums import SsoProvider

GOOGLE_ISSUER = "https://accounts.google.com"
GOOGLE_DISCOVERY = f"{GOOGLE_ISSUER}/.well-known/openid-configuration"
DISCOVERY_PATH = "/.well-known/openid-configuration"


class SsoRefusedError(Exception):
    """The provider's answer is valid but doesn't let this person in. `reason` is for the
    audit log and logs (a short code), never shown to the user."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class SsoConfig:
    tenant_id: uuid.UUID
    provider: SsoProvider
    issuer: str
    allowed_email_domains: tuple[str, ...]

    @property
    def discovery_url(self) -> str:
        if self.provider is SsoProvider.ENTRA:
            return self.issuer + DISCOVERY_PATH  # the customer's own directory, not /common
        return GOOGLE_DISCOVERY

    @property
    def issuers(self) -> frozenset[str]:
        if self.provider is SsoProvider.GOOGLE:
            # Google documents both forms of its issuer.
            return frozenset({GOOGLE_ISSUER, "accounts.google.com"})
        return frozenset({self.issuer})

    @property
    def directory_id(self) -> str:
        """Entra: the GUID in `https://login.microsoftonline.com/{GUID}/v2.0`."""
        return self.issuer.removeprefix("https://login.microsoftonline.com/").split("/")[0]

    def authorization_extras(self) -> dict[str, str]:
        if self.provider is SsoProvider.GOOGLE and len(self.allowed_email_domains) == 1:
            return {"hd": self.allowed_email_domains[0]}  # a hint for Google's account picker
        return {}


@dataclass(frozen=True, slots=True)
class Identity:
    provider: SsoProvider
    issuer: str
    subject: str
    email: str | None  # only for the first login (the invitation); lower case


def _email(value: Any) -> str | None:
    return value.strip().lower() if isinstance(value, str) and "@" in value else None


def identity_from(config: SsoConfig, claims: dict[str, Any]) -> Identity:
    """The person behind a verified ID token, or SsoRefusedError."""
    if config.provider is SsoProvider.ENTRA:
        if str(claims.get("tid", "")).lower() != config.directory_id.lower():
            raise SsoRefusedError("entra_other_directory")
        oid = claims.get("oid")
        if not isinstance(oid, str) or not oid:
            raise SsoRefusedError("entra_no_oid")
        # Inside the customer's own directory its admin controls these names.
        email = _email(claims.get("email")) or _email(claims.get("preferred_username"))
        return Identity(config.provider, config.issuer, oid, email)

    hd = str(claims.get("hd", "")).lower()
    if hd not in config.allowed_email_domains:
        raise SsoRefusedError("google_not_workspace_domain")  # a personal Gmail has no hd
    if claims.get("email_verified") is not True:
        raise SsoRefusedError("google_email_not_verified")
    return Identity(config.provider, GOOGLE_ISSUER, str(claims["sub"]), _email(claims.get("email")))


def domain_allowed(config: SsoConfig, email: str | None) -> bool:
    return email is not None and email.rsplit("@", 1)[1] in config.allowed_email_domains
