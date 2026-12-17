"""How an invitation e-mail leaves (6.6c, ADR-043): `PLATFORM_MAILER`.

    none  nothing is sent; the API answers with the link and the UI shows it to copy
          (clearly labelled), so onboarding never waits for e-mail
    log   one log line naming the recipient's DOMAIN only (never the address, never the link)
    file  dev / test: the message as a .txt under var/sent_mail/platform/ (refused in prod)
    ses   AWS SES v2 `SendEmail` from SES_SENDER_EMAIL (a verified identity), credentials
          from the pod's EKS Pod Identity (boto3's default chain; no static key)

SES sandbox: a new account delivers only TO verified addresses (and at most 200 a day, 1 per
second) until production access is granted (docs/runbooks/aws.md, "SES"). A refused send is
not fatal: `send` returns False and the API shows the link instead.

Messages are plain text, written by us; the only variable parts are the company name and
the inviter's name (both stored values, not request input) and the link. Our mailers never
pick a recipient: the caller passes exactly the address the inviter typed.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from cashflow.config import REPO_ROOT, PlatformMailerKind, Settings

log = logging.getLogger(__name__)
PLATFORM_MAIL_ROOT = REPO_ROOT / "var" / "sent_mail" / "platform"


@dataclass(frozen=True, slots=True)
class Mail:
    to: str
    subject: str
    text: str


class PlatformMailer(Protocol):
    sends: bool  # False: nothing reaches the person (the UI shows the link instead)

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
        log.info("invitation mail (log mailer)", extra={"to_domain": mail.to.rsplit("@", 1)[-1]})
        return False


class FileMailer:
    sends = True

    def __init__(self, root: Path = PLATFORM_MAIL_ROOT) -> None:
        self._root = root

    async def send(self, mail: Mail) -> bool:
        self._root.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
        path = self._root / f"{stamp}-{uuid.uuid4().hex[:8]}.txt"
        path.write_text(f"To: {mail.to}\nSubject: {mail.subject}\n\n{mail.text}\n", "utf-8")
        return True


class SesMailer:
    """SES v2 `SendEmail` (boto3 `sesv2.send_email`), simple content, plain text."""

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
                    "Body": {"Text": {"Data": mail.text, "Charset": "UTF-8"}},
                }
            },
        )

    async def send(self, mail: Mail) -> bool:
        try:
            await asyncio.wait_for(asyncio.to_thread(self._send_sync, mail), timeout=15)
        except Exception as exc:  # any refusal (sandbox, throttling, network): show the link
            log.warning(
                "invitation mail not sent by SES",
                extra={"why": type(exc).__name__, "to_domain": mail.to.rsplit("@", 1)[-1]},
            )
            return False
        return True


def mailer_from_settings(settings: Settings) -> PlatformMailer:
    kind = settings.platform_mailer
    if kind is PlatformMailerKind.SES and settings.ses_sender_email:
        region = settings.ses_region or settings.aws_region or settings.s3_region
        return SesMailer(settings.ses_sender_email, region)
    if kind is PlatformMailerKind.FILE:
        return FileMailer()
    if kind is PlatformMailerKind.LOG:
        return LogMailer()
    return NoMailer()


def invitation_mail(
    to: str, company: str, role: str, inviter: str, link: str, expires_at: dt.datetime
) -> Mail:
    role_words = role.replace("_", " ")
    when = expires_at.astimezone(dt.UTC).strftime("%d %b %Y %H:%M UTC")
    return Mail(
        to=to,
        subject=f"You're invited to {company} on Cashflow Copilot",
        text=(
            f"{inviter} invited you to join {company} on Cashflow Copilot as {role_words}.\n\n"
            f"Accept the invitation (the link works once, until {when}):\n{link}\n\n"
            "If you didn't expect this, ignore this e-mail: nothing happens without you."
        ),
    )
