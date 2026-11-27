"""An in-memory mailbox built from the demo corpus: the 110 emails of `corpus/emails/` (50 in
`emails.json`, 20 Arabic or bilingual in `emails_ar.json`, and the 40 labelled mails added
for the classifier in 3.2, `emails_extra.json`), as Rimalcrest's AR mailbox receives them.

It behaves like Gmail where it matters, so the sync and its tests run with no Google account:
- the messages arrive in date order, and the **cursor is the mailbox position** (message 1,
  2, ... 110 as a decimal string, like Gmail's `historyId`, which only grows);
- each message is a real RFC 5322 message built with the standard library (`EmailMessage`,
  UTF-8: Arabic subjects become RFC 2047 encoded words), with `Message-ID`, `Date`, `From`,
  `To`, `Subject`, and `In-Reply-To` / `References` pointing at the previous message of the
  same thread, so the parser meets what a real mailbox sends;
- a watch lasts 7 days, like Gmail's.

**Sending (3.7):** `send` writes the message as an RFC 5322 `.eml` file to `sent_dir`
(`var/sent_mail/{tenant}/` from `open_mailbox_connector`), one file per idempotency key:
the same key again finds the file and sends nothing (`created=False`). No `sent_dir` →
refused (a fake mailbox opened without one can't pretend to send).
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any

from cashflow.config import REPO_ROOT
from cashflow.connectors.base import PermanentConnectorError
from cashflow.connectors.mail.base import (
    MessagePage,
    MessageRef,
    OutboundEmail,
    RawEmail,
    SentEmail,
    Subscription,
)

CORPUS = REPO_ROOT / "corpus"
WATCH_LIFETIME = dt.timedelta(days=7)
_SAFE_KEY = re.compile(r"^[A-Za-z0-9-]{1,100}$")  # Gmail: "call watch at least every 7 days"
EMAIL_FILES = ("emails.json", "emails_ar.json", "emails_extra.json")


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


def corpus_emails(corpus: Path = CORPUS) -> list[dict[str, Any]]:
    """Every corpus email, oldest first (date, then id: the order they reached the inbox)."""
    rows: list[dict[str, Any]] = []
    for name in EMAIL_FILES:
        rows += json.loads((corpus / "emails" / name).read_text(encoding="utf-8"))
    return sorted(rows, key=lambda e: (dt.datetime.fromisoformat(e["date"]), int(e["id"])))


def provider_id(email: dict[str, Any]) -> str:
    return f"fake-{int(email['id']):04d}"


def _message_id(email: dict[str, Any]) -> str:
    domain = str(email["from"]).rsplit("@", 1)[-1]
    return f"<corpus-{int(email['id'])}@{domain}>"


def render(email: dict[str, Any], previous_in_thread: dict[str, Any] | None) -> bytes:
    msg = EmailMessage()
    msg["Message-ID"] = _message_id(email)
    msg["Date"] = format_datetime(dt.datetime.fromisoformat(email["date"]))
    msg["From"] = email["from"]
    msg["To"] = email["to"]
    msg["Subject"] = email["subject"]
    if previous_in_thread is not None:
        msg["In-Reply-To"] = _message_id(previous_in_thread)
        msg["References"] = _message_id(previous_in_thread)
    msg.set_content(email["body"], charset="utf-8")
    return msg.as_bytes()


class FakeMailbox:
    def __init__(
        self,
        mailbox: str,
        corpus: Path = CORPUS,
        clock: Callable[[], dt.datetime] = _utc_now,
        sent_dir: Path | None = None,
    ) -> None:
        self.mailbox, self._clock, self.sent_dir = mailbox.lower(), clock, sent_dir
        emails = corpus_emails(corpus)
        self._order = [provider_id(e) for e in emails]
        self._raw: dict[str, bytes] = {}
        last_in_thread: dict[str, dict[str, Any]] = {}
        for e in emails:
            thread = e.get("thread_id")
            self._raw[provider_id(e)] = render(e, last_in_thread.get(thread) if thread else None)
            if thread:
                last_in_thread[thread] = e

    async def subscribe(self) -> Subscription:
        return Subscription(f"fake-watch:{self.mailbox}", self._clock() + WATCH_LIFETIME)

    async def renew(self, sub: Subscription) -> Subscription:
        return Subscription(sub.external_id, self._clock() + WATCH_LIFETIME)

    async def list_new(self, cursor: str | None, limit: int) -> MessagePage:
        if limit < 1:
            raise PermanentConnectorError("a page holds at least one message")
        if cursor is not None and not cursor.isdecimal():
            raise PermanentConnectorError("a mailbox cursor is a decimal position")
        start = int(cursor) if cursor else 0
        ids = self._order[start : start + limit]
        end = start + len(ids)
        return MessagePage(
            refs=tuple(MessageRef(i) for i in ids),
            cursor=str(end) if ids else cursor,
            more=end < len(self._order),
        )

    async def fetch(self, ref: MessageRef) -> RawEmail:
        data = self._raw.get(ref.message_id)
        if data is None:  # Gmail: 404 for a message deleted since it was listed
            raise PermanentConnectorError("no such message in the mailbox")
        return RawEmail(data, len(data))

    async def send(self, email: OutboundEmail) -> SentEmail:
        if self.sent_dir is None:
            raise PermanentConnectorError("this fake mailbox has no sent-mail folder")
        if not _SAFE_KEY.match(email.idempotency_key):
            raise PermanentConnectorError("an idempotency key is letters, digits and dashes")
        provider_id = f"<{email.idempotency_key}@{self.mailbox.rsplit('@', 1)[-1]}>"
        path = self.sent_dir / f"{email.idempotency_key}.eml"
        if path.exists():  # sent before: a retry, nothing new
            return SentEmail(provider_id, created=False)
        msg = EmailMessage()
        msg["Message-ID"] = provider_id
        msg["Date"] = format_datetime(self._clock())
        msg["From"] = self.mailbox
        msg["To"] = email.to
        msg["Subject"] = email.subject
        if email.in_reply_to:
            msg["In-Reply-To"] = email.in_reply_to
            msg["References"] = email.in_reply_to
        msg.set_content(email.body, charset="utf-8")
        self.sent_dir.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        partial.write_bytes(msg.as_bytes())
        partial.replace(path)  # whole or nothing: a crash never leaves half a message
        return SentEmail(provider_id, created=True)

    async def aclose(self) -> None:
        return None
