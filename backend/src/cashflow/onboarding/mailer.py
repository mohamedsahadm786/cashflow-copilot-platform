"""How a platform e-mail leaves (6.6c, ADR-043; 6.6d): `PLATFORM_MAILER`.

Platform e-mails are the ones WE send, not a tenant: invitations (6.6c), password-reset
links, "sign in with your company's account" notices and "your password was changed"
notices (6.6d).

    none   nothing is sent; an invitation's link is returned and the UI shows it to copy
           (clearly labelled), so onboarding never waits for e-mail
    log    one log line naming the kind and the recipient's DOMAIN only (never the address,
           never the link)
    file   dev / test: the message as a .txt under var/sent_mail/platform/ (refused in prod)
    ses    AWS SES v2 `SendEmail` from SES_SENDER_EMAIL (a verified identity), credentials
           from the pod's EKS Pod Identity (boto3's default chain; no static key). Needs a
           domain of our own to pass DMARC (ADR-043 amendment): kept for later
    gmail  6.6d: Gmail API `users.messages.send` from the platform mailbox a platform admin
           connected in the console (`onboarding/platform_mailbox.py`), within the daily cap

SES sandbox: a new account delivers only TO verified addresses (and at most 200 a day, 1 per
second) until production access is granted (docs/runbooks/aws.md, "SES"). A refused send is
never fatal: `send` returns False; an invitation then shows its link instead, a reset request
still gives the requester the same generic answer (the failure is logged and audited).

Messages are written by us; the only variable parts are stored names (company, inviter) and
the link. Our mailers never pick a recipient: the caller passes the address.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import html
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import format_datetime, formataddr
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.config import REPO_ROOT, PlatformMailerKind, Settings
from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.connectors.mail.base import MailboxAuthExpired
from cashflow.connectors.mail.gmail import GmailApp, GmailMailbox, gmail_app_from_settings
from cashflow.onboarding import platform_mailbox as pm
from cashflow.platform.audit import platform_audit
from cashflow.security.envelope import DecryptionError, Kms, kms_from_settings

log = logging.getLogger(__name__)
PLATFORM_MAIL_ROOT = REPO_ROOT / "var" / "sent_mail" / "platform"
SENDER_NAME = "Cashflow Copilot"
GMAIL_ATTEMPTS = 3  # a transient Google error (429, 5xx, timeout) is tried again, twice
_LINK = re.compile(r"https?://[^\s<>\"]+")


@dataclass(frozen=True, slots=True)
class Mail:
    to: str
    subject: str
    text: str
    # invitation | password_reset | sso_only | password_changed (logs and audit only)
    kind: str = "invitation"

    @property
    def to_domain(self) -> str:
        return self.to.rsplit("@", 1)[-1]


def _anchor(match: re.Match[str]) -> str:
    return f'<a href="{match[0]}">{match[0]}</a>'


def html_of(text: str) -> str:
    """The plain text as simple HTML: escaped, paragraphs, links clickable."""
    paragraphs = []
    for block in text.split("\n\n"):
        lines = [_LINK.sub(_anchor, html.escape(line)) for line in block.split("\n")]
        paragraphs.append("<p>" + "<br>".join(lines) + "</p>")
    return (
        '<!doctype html><html><body style="font-family:Arial,sans-serif;font-size:14px">'
        + "".join(paragraphs)
        + "</body></html>"
    )


class PlatformMailer(Protocol):
    sends: bool  # False: nothing reaches the person (an invitation shows its link instead)

    async def send(self, mail: Mail) -> bool:
        """True when the message was handed over for delivery."""


class NoMailer:
    sends = False

    async def send(self, mail: Mail) -> bool:
        return False


class LogMailer:
    """Counts as "not sent": a log line reaches nobody, so the UI still shows the link."""

    sends = False

    async def send(self, mail: Mail) -> bool:
        log.info(
            "platform mail (log mailer)", extra={"kind": mail.kind, "to_domain": mail.to_domain}
        )
        return False


class FileMailer:
    sends = True

    def __init__(self, root: Path = PLATFORM_MAIL_ROOT) -> None:
        self._root = root

    async def send(self, mail: Mail) -> bool:
        self._root.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
        path = self._root / f"{stamp}-{mail.kind}-{uuid.uuid4().hex[:8]}.txt"
        path.write_text(f"To: {mail.to}\nSubject: {mail.subject}\n\n{mail.text}\n", "utf-8")
        return True


class SesMailer:
    """SES v2 `SendEmail` (boto3 `sesv2.send_email`), simple content, text + HTML."""

    sends = True

    def __init__(self, sender: str, region: str, client: Any | None = None) -> None:
        self._sender, self._region, self._client = sender, region, client

    def _ses(self) -> Any:
        if self._client is None:
            import boto3  # only the ses mailer needs it at runtime

            self._client = boto3.client("sesv2", region_name=self._region)
        return self._client

    def _send_sync(self, mail: Mail) -> None:
        self._ses().send_email(
            FromEmailAddress=self._sender,
            Destination={"ToAddresses": [mail.to]},
            Content={
                "Simple": {
                    "Subject": {"Data": mail.subject, "Charset": "UTF-8"},
                    "Body": {
                        "Text": {"Data": mail.text, "Charset": "UTF-8"},
                        "Html": {"Data": html_of(mail.text), "Charset": "UTF-8"},
                    },
                }
            },
        )

    async def send(self, mail: Mail) -> bool:
        try:
            await asyncio.wait_for(asyncio.to_thread(self._send_sync, mail), timeout=15)
        except Exception as exc:  # any refusal (sandbox, throttling, network): not sent
            log.warning(
                "platform mail not sent by SES",
                extra={"why": type(exc).__name__, "kind": mail.kind, "to_domain": mail.to_domain},
            )
            return False
        return True


def build_mime(mail: Mail, sender: str, now: dt.datetime) -> EmailMessage:
    """RFC 5322: From = the connected address named "Cashflow Copilot", our own
    Message-ID, plain text + the same text as simple HTML (multipart/alternative)."""
    msg = EmailMessage()
    msg["From"] = formataddr((SENDER_NAME, sender))
    msg["To"] = mail.to
    msg["Subject"] = mail.subject
    msg["Date"] = format_datetime(now)
    msg["Message-ID"] = f"<{uuid.uuid4().hex}@{sender.rsplit('@', 1)[-1]}>"
    msg.set_content(mail.text, charset="utf-8")
    msg.add_alternative(html_of(mail.text), subtype="html", charset="utf-8")
    return msg


class GmailPlatformMailer:
    """6.6d: from the platform mailbox (`PLATFORM_MAILER=gmail`). Never raises: a mailbox
    not connected, the day's cap reached, Google refusing, all answer False, are logged with
    the recipient's domain only, and audited in `platform_audit_log`
    (`platform.mail_sent` / `platform.mail_not_sent {kind, to_domain, reason}`)."""

    sends = True

    def __init__(
        self,
        settings: Settings,
        *,
        app: GmailApp | None = None,
        kms: Kms | None = None,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self.app = app if app is not None else gmail_app_from_settings(settings)
        self._kms = kms
        self._clock, self._sleep = clock, sleep
        self._sm: async_sessionmaker[AsyncSession] | None = None

    def bind(self, sm: async_sessionmaker[AsyncSession]) -> None:
        """The database comes with the app's lifespan (as `OAuthService.bind`)."""
        self._sm = sm

    def kms(self) -> Kms:
        if self._kms is None:
            self._kms = kms_from_settings(self._settings)
        return self._kms

    async def _audit(self, action: str, mail: Mail, **details: object) -> None:
        if self._sm is None:
            return
        async with self._sm() as s, s.begin():
            await platform_audit(
                s,
                actor_id=None,
                action=action,
                subject_type="platform_mail",
                details={"kind": mail.kind, "to_domain": mail.to_domain} | details,
            )

    async def _not_sent(self, mail: Mail, reason: str) -> bool:
        log.warning(
            "platform mail not sent",
            extra={"kind": mail.kind, "to_domain": mail.to_domain, "reason": reason},
        )
        await self._audit("platform.mail_not_sent", mail, reason=reason)
        return False

    async def send(self, mail: Mail) -> bool:
        try:
            return await self._send(mail)
        except Exception as exc:  # the database or KMS: still never break the caller's flow
            log.exception("platform mail failed", extra={"why": type(exc).__name__})
            return False

    async def _send(self, mail: Mail) -> bool:
        if self._sm is None or self.app is None:
            return await self._not_sent(mail, "gmail_client_not_configured")
        mailbox = await pm.load_mailbox(self._sm)
        if mailbox is None:
            return await self._not_sent(mail, "mailbox_not_connected")
        now = self._clock()
        cap = self._settings.platform_mail_daily_cap
        count = await pm.reserve_send(self._sm, now.astimezone(dt.UTC).date(), cap)
        if count is None:
            return await self._not_sent(mail, "daily_cap_reached")
        try:
            token = pm.refresh_token_of(self.kms(), mailbox)
        except DecryptionError:
            await pm.record_error(self._sm, "the stored token can't be opened: connect again")
            return await self._not_sent(mail, "token_unreadable")
        gmail = GmailMailbox(self.app, mailbox.address, token, None, can_send=True)
        msg = build_mime(mail, mailbox.address, now)
        try:
            for attempt in range(1, GMAIL_ATTEMPTS + 1):
                try:
                    gid = await gmail.send_mime(msg)
                    break
                except TransientConnectorError as exc:
                    if attempt == GMAIL_ATTEMPTS:
                        return await self._not_sent(mail, f"google_unavailable: {exc}")
                    await self._sleep(float(attempt))  # 1 s, then 2 s
        except MailboxAuthExpired:
            await pm.record_error(self._sm, "Google no longer accepts the token: connect again")
            return await self._not_sent(mail, "authorization_expired")
        except PermanentConnectorError as exc:
            await pm.record_error(self._sm, str(exc))
            return await self._not_sent(mail, f"refused: {exc}")
        finally:
            await gmail.aclose()
        if mailbox.last_error is not None:
            await pm.record_error(self._sm, None)
        await self._audit("platform.mail_sent", mail, gmail_id=gid, sent_today=count, cap=cap)
        return True


def mailer_from_settings(settings: Settings) -> PlatformMailer:
    kind = settings.platform_mailer
    if kind is PlatformMailerKind.GMAIL:
        return GmailPlatformMailer(settings)
    if kind is PlatformMailerKind.SES and settings.ses_sender_email:
        region = settings.ses_region or settings.aws_region or settings.s3_region
        return SesMailer(settings.ses_sender_email, region)
    if kind is PlatformMailerKind.FILE:
        return FileMailer()
    if kind is PlatformMailerKind.LOG:
        return LogMailer()
    return NoMailer()


# ------------------------------------------------------------------ the messages
def _when(at: dt.datetime) -> str:
    return at.astimezone(dt.UTC).strftime("%d %b %Y %H:%M UTC")


def invitation_mail(
    to: str, company: str, role: str, inviter: str, link: str, expires_at: dt.datetime
) -> Mail:
    role_words = role.replace("_", " ")
    return Mail(
        to=to,
        subject=f"You're invited to {company} on Cashflow Copilot",
        text=(
            f"{inviter} invited you to join {company} on Cashflow Copilot as {role_words}.\n\n"
            f"Accept the invitation (the link works once, until {_when(expires_at)}):\n{link}\n\n"
            "If you didn't expect this, ignore this e-mail: nothing happens without you."
        ),
        kind="invitation",
    )


def reset_mail(to: str, where: str, link: str, minutes: int) -> Mail:
    """`where`: the company name, or "the Cashflow Copilot platform console" for staff."""
    return Mail(
        to=to,
        subject="Reset your Cashflow Copilot password",
        text=(
            f"Someone asked to reset the password of this e-mail's account at {where}.\n\n"
            f"Choose a new password here (the link works once, for {minutes} minutes):\n"
            f"{link}\n\n"
            "If it wasn't you, ignore this e-mail: your password stays as it is."
        ),
        kind="password_reset",
    )


def sso_only_mail(to: str, company: str) -> Mail:
    return Mail(
        to=to,
        subject="How to sign in to Cashflow Copilot",
        text=(
            f"Someone asked to reset the password of this e-mail's account at {company}.\n\n"
            "This account has no password to reset: sign in with your company's Microsoft or "
            'Google account ("Sign in with Microsoft" / "Sign in with Google" on the '
            "sign-in page). If you haven't joined yet, use your invitation e-mail or ask your "
            "administrator for a new one.\n\n"
            "If it wasn't you, ignore this e-mail: nothing has changed."
        ),
        kind="sso_only",
    )


def password_changed_mail(to: str, where: str, at: dt.datetime) -> Mail:
    return Mail(
        to=to,
        subject="Your Cashflow Copilot password was changed",
        text=(
            f"The password of this e-mail's account at {where} was changed on {_when(at)} "
            "with a reset link. Every session and connected AI app was signed out.\n\n"
            "If it wasn't you, ask your administrator to deactivate the account now, then "
            "reset the password again."
        ),
        kind="password_changed",
    )
