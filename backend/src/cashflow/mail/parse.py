"""Raw email bytes → the few fields we store (phase 3.1a). Standard library only.

    parsed = parse_email(raw_bytes)
    parsed.from_email, parsed.subject, parsed.received_at, parsed.body_text, parsed.attachments

What it does, and why:
- **Thread:** the first id in `References` (else `In-Reply-To`, else its own `Message-ID`).
- **From:** the address only, lower-cased (`Priya.Nair@X.com` and `priya.nair@x.com` are one
  sender; the display name is easy to fake and tells us nothing more).
- **Received at:** the `Date` header in UTC. No `Date`, or one that can't be read → now: the
  sender's clock is a claim, but the only time a raw message carries.
- **Body:** the `text/plain` part if there is one; otherwise the HTML part turned into text
  (tags dropped, `<script>`/`<style>` content dropped, block tags become line breaks).
  Cut to 100 KB of UTF-8 (never in the middle of a character): that is all the extractor
  reads, and it keeps one huge mail from becoming a huge prompt. NUL characters are removed
  (Postgres text can't hold them).
- **Attachments:** name, content type and size only. Nothing is opened, unpacked or run; the
  size is the decoded length of the part's transfer encoding (base64), which is not
  "opening" the file.
- **Never raises on a bad message.** Mail is written by strangers: a broken header or an
  unknown charset gives an empty or best-effort field, not a failed workflow.
"""

from __future__ import annotations

import datetime as dt
import email.policy
import email.utils
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage, Message
from email.parser import BytesParser
from html.parser import HTMLParser

from cashflow.mail.limits import MAX_BODY_TEXT_BYTES

MAX_SUBJECT_CHARS = 1000
MAX_ATTACHMENTS = 100  # listed; a mail with more is odd enough that the first 100 tell the story
MAX_FILENAME_CHARS = 255


@dataclass(frozen=True, slots=True)
class Attachment:
    filename: str | None
    content_type: str
    size: int

    def as_json(self) -> dict[str, object]:
        return {"filename": self.filename, "content_type": self.content_type, "size": self.size}


@dataclass(frozen=True, slots=True)
class ParsedEmail:
    message_id: str | None
    thread_id: str | None  # the first Message-ID of the conversation (References / In-Reply-To)
    from_email: str | None
    subject: str
    received_at: dt.datetime
    body_text: str
    body_truncated: bool
    attachments: tuple[Attachment, ...]


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _clean(text: str) -> str:
    return text.replace("\x00", "")


def _header(msg: Message, name: str) -> str | None:
    try:
        value = msg.get(name)
    except (ValueError, TypeError, IndexError):  # a malformed header the policy can't fold
        return None
    return None if value is None else _clean(str(value)).strip()


def _from_address(msg: Message) -> str | None:
    raw = _header(msg, "From")
    if not raw:
        return None
    _, address = email.utils.parseaddr(raw)
    address = address.strip().lower()
    return address if "@" in address else None


def _thread_id(msg: Message, message_id: str | None) -> str | None:
    """RFC 5322 3.6.4: `References` lists the conversation's ids, oldest first; a reply
    without it has `In-Reply-To`; a first message is its own thread."""
    for name in ("References", "In-Reply-To"):
        ids = (_header(msg, name) or "").split()
        if ids and ids[0].startswith("<"):
            return ids[0][:500]
    return message_id[:500] if message_id else None


def _received_at(msg: Message, now: Callable[[], dt.datetime]) -> dt.datetime:
    raw = _header(msg, "Date")
    if not raw:
        return now()
    try:
        when = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return now()
    if when.tzinfo is None:  # RFC 5322 "-0000": the time is UTC, the zone unknown
        when = when.replace(tzinfo=dt.UTC)
    # The Date header is written by the sender (untrusted). A future date would make a
    # dispute open "after today" and its resolve break `resolved_on >= opened_on` (found by
    # the 3.10 chain test), so it is never later than the moment we read the email.
    return min(when.astimezone(dt.UTC), now().astimezone(dt.UTC))


class _HtmlText(HTMLParser):
    """HTML → plain text: keeps the words and the line breaks, drops everything else."""

    BLOCK = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "table", "hr"})
    HIDDEN = frozenset({"script", "style", "head", "title"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.HIDDEN:
            self._hidden += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.HIDDEN:
            self._hidden = max(0, self._hidden - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _HtmlText()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    text, blank = [], False
    for line in lines:  # at most one empty line in a row
        if line or not blank:
            text.append(line)
        blank = not line
    return "\n".join(text).strip()


def _part_text(part: Message) -> str:
    if isinstance(part, EmailMessage):
        try:
            content = part.get_content()
            if isinstance(content, str):
                return content
        except (LookupError, ValueError, UnicodeError, AssertionError, KeyError):
            pass  # an unknown charset or broken encoding: decode it ourselves below
    payload = part.get_payload(decode=True)
    if isinstance(payload, bytes):
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError:
            return payload.decode("utf-8", errors="replace")
    return ""


def _body(msg: EmailMessage) -> tuple[str, Message | None]:
    for kind in ("plain", "html"):
        try:
            part = msg.get_body(preferencelist=(kind,))
        except (KeyError, ValueError, IndexError):
            part = None
        if part is not None:
            text = _part_text(part)
            return (html_to_text(text) if kind == "html" else text), part
    return "", None


def _truncate(text: str) -> tuple[str, bool]:
    data = text.encode("utf-8")
    if len(data) <= MAX_BODY_TEXT_BYTES:
        return text, False
    # Cut on a byte budget, then drop a character the cut split in two.
    return data[:MAX_BODY_TEXT_BYTES].decode("utf-8", errors="ignore"), True


def _attachments(msg: Message, body: Message | None) -> tuple[Attachment, ...]:
    found: list[Attachment] = []
    for part in msg.walk():
        if part.is_multipart() or part is body:
            continue
        filename = part.get_filename()
        disposition = part.get_content_disposition()
        content_type = part.get_content_type()
        # An attachment: marked as one, named, or not text (an inline image, a PDF...).
        if disposition != "attachment" and not filename and content_type.startswith("text/"):
            continue
        payload = part.get_payload(decode=True)
        found.append(
            Attachment(
                filename=_clean(filename)[:MAX_FILENAME_CHARS] if filename else None,
                content_type=content_type,
                size=len(payload) if isinstance(payload, bytes) else 0,
            )
        )
        if len(found) == MAX_ATTACHMENTS:
            break
    return tuple(found)


def parse_email(data: bytes, *, now: Callable[[], dt.datetime] = _utc_now) -> ParsedEmail:
    # policy.default builds an EmailMessage (the modern API: get_body, get_content).
    msg = BytesParser(policy=email.policy.default).parsebytes(data)
    body, body_part = _body(msg)
    body, truncated = _truncate(_clean(body).strip())
    message_id = _header(msg, "Message-ID") or None
    return ParsedEmail(
        message_id=message_id,
        thread_id=_thread_id(msg, message_id),
        from_email=_from_address(msg),
        subject=(_header(msg, "Subject") or "")[:MAX_SUBJECT_CHARS],
        received_at=_received_at(msg, now),
        body_text=body,
        body_truncated=truncated,
        attachments=_attachments(msg, body_part),
    )
