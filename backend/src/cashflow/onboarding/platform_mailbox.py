"""The platform's own sending mailbox (6.6d, ADR-043 amendment): `PLATFORM_MAILER=gmail`.

Until the product has a domain, platform e-mails (invitations, password-reset links, "your
password was changed") are sent from a Gmail address the owner connects in the platform
console (`/platform` -> E-mail sender -> Connect with Google, platform_admin only). Why not
SES with that Gmail address: DMARC passes only when the From domain is aligned with the SPF
or the DKIM domain (Google's sender guidelines, support.google.com/a/answer/81126); SES signs
with its own domain and sends from amazonses.com, so a From @gmail.com fails DMARC, and the
same page says "Don't impersonate Gmail From: headers ... Gmail will begin using a DMARC
quarantine enforcement policy" (gmail.com's record, 18 Dec 2026: `p=none; sp=quarantine`).
Sending through Google's own API from that account is aligned and passes (ADR-043 amendment).

The consent asks for **`gmail.send` only** (send, never read or modify) plus `openid email`,
which only tell us WHICH account consented: `users.getProfile` needs a read scope, so the
address comes from the ID token in the token response instead. That token arrives directly
from Google's token endpoint over TLS in exchange for our code + client secret, so (OpenID
Connect Core 1.0, section 3.1.3.7, step 6) TLS stands in for its signature; we still check
the issuer, the audience (our client id) and `email_verified`.

State + PKCE as the tenant flow (`api/mailbox.py`); the refresh token is envelope-encrypted
with the KMS key under a PLATFORM context (`platform_mail_context()`: no tenant id in it, so
it can never open, or be opened by, a tenant's secret). One row (`platform_mailbox`): a
reconnect replaces it. On EKS the database is new each session, so the mailbox is connected
again each session (one click; runbook section 11).

**Daily cap:** at most `PLATFORM_MAIL_DAILY_CAP` (400) sends per UTC day, counted by one
atomic UPDATE per send, under Google's limit for a personal account ("more than 500 emails
sent in a day", support.google.com/mail/answer/22839, read 18 Dec 2026).
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import json
import logging
import uuid
from dataclasses import dataclass
from urllib.parse import urlencode

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.auth.oidc import pkce_challenge
from cashflow.connectors.mail.gmail import GMAIL_SEND, GmailApp
from cashflow.connectors.mail.gmail_connect import AUTH_URL, ConnectError, Grant, exchange_code
from cashflow.db.models.platform import PlatformMailbox
from cashflow.platform.audit import platform_audit
from cashflow.security.envelope import Kms, Sealed, open_sealed, seal

log = logging.getLogger(__name__)

REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_EMAIL = "https://www.googleapis.com/auth/userinfo.email"
REQUESTED_SCOPES = ("openid", "email", GMAIL_SEND)
# What Google may answer for that request (it spells `email` out as the userinfo URL).
ACCEPTED_GRANTS = (
    frozenset({"openid", USERINFO_EMAIL, GMAIL_SEND}),
    frozenset({"openid", "email", GMAIL_SEND}),
)
GOOGLE_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})


def platform_mail_context() -> bytes:
    """The KMS encryption context of the platform mailbox's token: no tenant_id key, so no
    tenant's context (`context_for`) can ever equal it."""
    return json.dumps({"kind": "platform_gmail_sender", "scope": "platform"}).encode()


def authorization_url(app: GmailApp, redirect_uri: str, state: str, verifier: str) -> str:
    params = {
        "response_type": "code",
        "client_id": app.client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(REQUESTED_SCOPES),
        "access_type": "offline",  # a refresh token
        "prompt": "consent",  # Google sends a refresh token only on a consent screen
        "state": state,
        "code_challenge": pkce_challenge(verifier),
        "code_challenge_method": "S256",
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def email_from_id_token(id_token: str | None, client_id: str) -> str:
    """The consenting account's address, from the ID token of the token response."""
    if not id_token or id_token.count(".") != 2:
        raise ConnectError("Google sent no ID token: the address can't be known")
    payload = id_token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (binascii.Error, ValueError):
        raise ConnectError("the ID token is not readable") from None
    if not isinstance(claims, dict):
        raise ConnectError("the ID token is not readable")
    if claims.get("iss") not in GOOGLE_ISSUERS or claims.get("aud") != client_id:
        raise ConnectError("the ID token is not Google's for our client")
    address = claims.get("email")
    if not isinstance(address, str) or "@" not in address:
        raise ConnectError("the ID token has no e-mail address")
    if claims.get("email_verified") is not True:
        raise ConnectError("Google says the address is not verified")
    return address.strip().lower()


async def exchange(app: GmailApp, code: str, redirect_uri: str, verifier: str) -> tuple[str, Grant]:
    """The code -> (the sending address, the grant). Only `gmail.send` (+ openid email) is
    accepted; a grant with any read or modify scope is refused and never stored."""
    grant = await exchange_code(
        app,
        code,
        redirect_uri,
        verifier,
        accepted=ACCEPTED_GRANTS,
        wanted="gmail.send (+ openid email) only",
    )
    return email_from_id_token(grant.id_token, app.client_id), grant


@dataclass(frozen=True, slots=True)
class Mailbox:
    address: str
    sealed: Sealed
    scopes: tuple[str, ...]
    sent_on: dt.date | None
    sent_today: int
    last_error: str | None
    connected_at: dt.datetime


async def load_mailbox(sm: async_sessionmaker[AsyncSession]) -> Mailbox | None:
    async with sm() as s, s.begin():
        row = (await s.execute(select(PlatformMailbox))).scalar_one_or_none()
    if row is None:
        return None
    return Mailbox(
        address=row.address,
        sealed=Sealed(row.secret_ciphertext, row.wrapped_data_key, row.kms_key_id),
        scopes=tuple(row.scopes),
        sent_on=row.sent_on,
        sent_today=row.sent_today,
        last_error=row.last_error,
        connected_at=row.updated_at,
    )


def refresh_token_of(kms: Kms, mailbox: Mailbox) -> str:
    return open_sealed(kms, mailbox.sealed, platform_mail_context())


async def save_mailbox(
    sm: async_sessionmaker[AsyncSession],
    kms: Kms,
    *,
    address: str,
    refresh_token: str,
    scopes: frozenset[str],
    actor_id: uuid.UUID,
) -> bool:
    """Store (or replace) the one platform mailbox; audited. True = it replaced one."""
    sealed = seal(kms, refresh_token, platform_mail_context())
    values = {
        "address": address,
        "secret_ciphertext": sealed.ciphertext,
        "wrapped_data_key": sealed.wrapped_data_key,
        "kms_key_id": sealed.kms_key_id,
        "scopes": sorted(scopes),
        "connected_by": actor_id,
        "last_error": None,
    }
    async with sm() as s, s.begin():
        before = await s.scalar(select(PlatformMailbox.address))
        stmt = insert(PlatformMailbox).values(**values)
        # A reconnect keeps the day's counter only for the same address.
        same = before == address
        update = dict(values, updated_at=text("now()"))
        if not same:
            update |= {"sent_on": None, "sent_today": 0}
        await s.execute(stmt.on_conflict_do_update(index_elements=["singleton"], set_=update))
        await platform_audit(
            s,
            actor_id=actor_id,
            action="platform.mailbox_connected",
            subject_type="platform_mailbox",
            details={
                "address": address,  # the platform's own sender, not a tenant's person
                "scope": " ".join(sorted(scopes)),
                "replaced": before is not None,
            },
        )
    return before is not None


async def disconnect_mailbox(
    sm: async_sessionmaker[AsyncSession], kms: Kms, app: GmailApp | None, actor_id: uuid.UUID
) -> str | None:
    """Delete the row (and its sealed token), then ask Google to revoke the token, best
    effort (a token that is already revoked or expired answers 400: fine). Audited."""
    mailbox = await load_mailbox(sm)
    if mailbox is None:
        return None
    revoked = False
    if app is not None:
        try:
            token = refresh_token_of(kms, mailbox)
            async with app.http() as http:
                answer = await http.post(REVOKE_URL, data={"token": token})
            revoked = answer.status_code == 200
        except Exception as exc:  # a failed revoke must not keep the mailbox connected
            log.warning("platform mailbox token not revoked", extra={"why": type(exc).__name__})
    async with sm() as s, s.begin():
        await s.execute(delete(PlatformMailbox))
        await platform_audit(
            s,
            actor_id=actor_id,
            action="platform.mailbox_disconnected",
            subject_type="platform_mailbox",
            details={"address": mailbox.address, "token_revoked": revoked},
        )
    return mailbox.address


async def reserve_send(
    sm: async_sessionmaker[AsyncSession], today: dt.date, cap: int
) -> int | None:
    """Count one send against today's cap, atomically (two pods can't both take the last
    one). The new count, or None when the cap is reached (or nothing is connected)."""
    async with sm() as s, s.begin():
        count = await s.scalar(
            text(
                "UPDATE platform_mailbox SET"
                " sent_today = CASE WHEN sent_on = :today THEN sent_today + 1 ELSE 1 END,"
                " sent_on = :today"
                " WHERE sent_on IS DISTINCT FROM :today OR sent_today < :cap"
                " RETURNING sent_today"
            ),
            {"today": today, "cap": cap},
        )
    return None if count is None else int(count)


async def record_error(sm: async_sessionmaker[AsyncSession], message: str | None) -> None:
    """What the console shows under "E-mail sender" (None clears it)."""
    async with sm() as s, s.begin():
        await s.execute(
            text("UPDATE platform_mailbox SET last_error = :e, updated_at = updated_at"),
            {"e": message[:300] if message else None},
        )
