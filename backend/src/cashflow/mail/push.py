"""The Gmail push, checked (phase 3.1a): who sent it, and what it says.

Gmail doesn't call us itself. It publishes "mailbox X changed" to a Pub/Sub topic, and a
push subscription POSTs that to `/webhooks/gmail` with an OIDC token from Google in
`Authorization: Bearer` (docs.cloud.google.com/pubsub/docs/authenticate-push-subscriptions).
Anyone on the internet can POST to the URL, so the token is checked like an SSO ID token
(`cashflow.auth.oidc`, same constants):
- **RS256 only**, chosen here, never by the token's header (`alg: none`, HMAC tricks);
- the key is one of **Google's** (`https://www.googleapis.com/oauth2/v3/certs`), cached up
  to 24 h, refetched for an unknown `kid` at most every 5 minutes;
- `iss` is `accounts.google.com` or `https://accounts.google.com`;
- `aud` is our push audience (`GMAIL_PUSH_AUDIENCE`, set on the subscription);
- `email` is our push service account (`GMAIL_PUSH_SERVICE_ACCOUNT`) and `email_verified`
  is true: any Google account can get a Google-signed token, only ours has this email;
- `exp` / `iat` with 30 s of leeway.

The body is `{"message": {"data": base64(JSON {"emailAddress", "historyId"}), "messageId",
"publishTime"}, "subscription"}`. Only the address and the position are used; Pub/Sub's
`messageId` names the delivery (a retry of the same push has the same one).
"""

from __future__ import annotations

import base64
import binascii
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx2
import jwt
from pydantic import BaseModel, Field, ValidationError

from cashflow.auth.oidc import (
    ALGORITHMS,
    CLOCK_LEEWAY,
    HTTP_TIMEOUT_S,
    KID_REFRESH_MIN_S,
    METADATA_TTL_S,
    rsa_signing_keys,
)

GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
MAX_PUSH_BODY_BYTES = 64 * 1024  # a Gmail push is ~400 bytes; anything this big is not one


class PushAuthError(Exception):
    """The push can't be trusted. The message names the failed check, for logs only."""


class PushFormatError(Exception):
    """The body is not a Gmail push notification."""


@dataclass(frozen=True, slots=True)
class GmailPush:
    email_address: str  # lower-cased
    history_id: str  # decimal
    notification_id: str  # Pub/Sub messageId


@dataclass
class PushVerifier:
    http: httpx2.AsyncClient
    audience: str
    service_account: str
    certs_url: str = GOOGLE_CERTS_URL
    clock: Callable[[], float] = time.monotonic
    _keys: dict[str, jwt.PyJWK] = field(default_factory=dict)
    _fetched_at: float | None = None

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _fetch_keys(self) -> None:
        try:
            response = await self.http.get(self.certs_url, timeout=HTTP_TIMEOUT_S)
            response.raise_for_status()
            doc: dict[str, Any] = response.json()
        except (httpx2.HTTPError, json.JSONDecodeError, ValueError) as exc:
            raise PushAuthError(f"Google keys unavailable: {type(exc).__name__}") from None
        self._keys, self._fetched_at = rsa_signing_keys(doc), self.clock()

    async def _key_for(self, kid: str) -> jwt.PyJWK:
        age = None if self._fetched_at is None else self.clock() - self._fetched_at
        if (
            age is None
            or age >= METADATA_TTL_S
            or (kid not in self._keys and age >= KID_REFRESH_MIN_S)
        ):
            await self._fetch_keys()
        key = self._keys.get(kid)
        if key is None:
            raise PushAuthError(f"unknown signing key {kid!r}")
        return key

    async def verify(self, token: str) -> dict[str, Any]:
        """The token's claims, or `PushAuthError` naming the check that failed."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise PushAuthError("not a JWT") from None
        if header.get("alg") not in ALGORITHMS:
            raise PushAuthError(f"algorithm {header.get('alg')!r} refused")
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise PushAuthError("no kid")
        key = await self._key_for(kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key,
                algorithms=ALGORITHMS,  # ours, never the header's
                audience=self.audience,
                leeway=CLOCK_LEEWAY,
                options={"require": ["iss", "aud", "exp", "iat", "email"]},
            )
        except jwt.PyJWTError as exc:
            raise PushAuthError(f"token refused: {type(exc).__name__}") from None
        if claims["iss"] not in GOOGLE_ISSUERS:
            raise PushAuthError(f"issuer {claims['iss']!r} is not Google")
        if claims["email"] != self.service_account:
            raise PushAuthError("signed for another service account")
        if claims.get("email_verified") is not True:
            raise PushAuthError("email not verified")
        return claims


class _Message(BaseModel):
    data: str = Field(min_length=1, max_length=4096)
    message_id: str = Field(alias="messageId", min_length=1, max_length=200)


class _Envelope(BaseModel):
    message: _Message
    subscription: str | None = Field(default=None, max_length=500)


class _Data(BaseModel):
    email_address: str = Field(alias="emailAddress", min_length=3, max_length=320)
    history_id: int | str = Field(alias="historyId")


def parse_push(body: bytes) -> GmailPush:
    """The push's body → mailbox, position and delivery id, or `PushFormatError`."""
    try:
        envelope = _Envelope.model_validate_json(body)
        data = _Data.model_validate_json(base64.b64decode(envelope.message.data, validate=True))
    except (ValidationError, binascii.Error, ValueError):
        raise PushFormatError("not a Gmail push notification") from None
    history_id = str(data.history_id)
    if not history_id.isdecimal() or "@" not in data.email_address:
        raise PushFormatError("not a Gmail push notification")
    return GmailPush(data.email_address.strip().lower(), history_id, envelope.message.message_id)
