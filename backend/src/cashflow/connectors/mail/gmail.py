"""The Gmail mailbox connector over the Gmail REST API v1 (phase 3.1b, approved 25 Nov 2026).

    mailbox = GmailMailbox(app, "ar@x.com", refresh_token, "projects/p/topics/gmail")
    sub = await mailbox.subscribe()          # POST users/me/watch  → historyId + expiry
    page = await mailbox.list_new(cursor, 100)   # GET users/me/history (messageAdded +
                                                 #   labelAdded INBOX, i.e. "Not spam")
    raw = await mailbox.fetch(page.refs[0])  # GET users/me/messages/{id}?format=raw
    await mailbox.stop()                     # POST users/me/stop (disconnect)

No Google client library (agreed with the user): two plain HTTP calls with `httpx2`, like
the OIDC client (`auth/oidc.py`). What this module decides:

- **Access tokens.** The connection stores only the *refresh* token (sealed, BLUEPRINT 5.1).
  An access token (about an hour) is asked for at `oauth2.googleapis.com/token` and kept in
  process memory until 60 s before it expires (`TokenCache`, keyed by a hash of the
  refresh token, never the token itself), so a sync of 100 messages costs one token call,
  not 100. `invalid_grant` (the user revoked access, or the 7-day expiry of an app still in
  Google's *Testing* status: support.google.com/cloud/answer/15549945) →
  `MailboxAuthExpired`: only a person can fix it, by reconnecting.
- **A 401 from Gmail** → the cached token is dropped and refreshed once; a second 401 →
  `MailboxAuthExpired` too.
- **Errors**, the connector rule (BLUEPRINT 15): timeouts, 408, 429, 5xx, and a 403 whose
  reason is a rate limit (Gmail reports per-user limits as 403 `userRateLimitExceeded`)
  → `TransientConnectorError`; any other 4xx → `PermanentConnectorError`. A 404 on
  `history.list` means the saved `historyId` is too old (Google: "typically valid for at
  least a week") → `MailboxCursorExpired`. Messages hold the status code and Google's short
  error reason only, **never the response body**: it can quote mail data.
- **What counts as new** (P2-14, the 19 Dec live run): a message *added* with the INBOX label,
  and a message that *gets* the INBOX label later. Gmail records a person's "Not spam" (or
  moving a message back from Spam or the archive) as `labelAdded`, not as a new message
  (developers.google.com/workspace/gmail/api/guides/sync; seen live in 3.10 and 19 Dec,
  when the first dispute e-mail landed in Spam and was never read). Only a label change
  that adds INBOX itself counts (starring an inbox message doesn't). A message listed twice
  (moved out and back) is harmless: its `EmailIngest` id is the message id, so the second
  start is refused and `fetch_email` returns the stored row.
- **Cursor = `historyId`.** `list_new` follows `nextPageToken` until it has `limit` ids or
  no more pages. All pages read → the next cursor is the response's `historyId` (the
  mailbox's current position). Stopped early → the id of the last history record read,
  and `more=True`. No cursor at all → nothing is listed: the first watch sets it (the
  connect tool), so the inbox from before the connection is never backfilled.
- **Sending (6.6 amendment, `users.messages.send`)**: only on a connection whose consent
  included `gmail.send` (else `MailboxSendNotAllowed`, as before: the message stays approved
  and a person gets a task). Once per idempotency key: our `Message-ID` is
  `<{key}@{mailbox domain}>`; before sending, the mailbox is searched for it
  (`rfc822msgid:`), and, because Google may keep a client's Message-ID only as
  `X-Google-Original-Message-ID`, the last 7 days of SENT mail to the same address are checked
  header by header (at most 25 messages). Found = sent before: nothing is sent again (a retry
  after a lost answer). Every guard before this (approval, role limit, maker-checker,
  allowlist, daily caps, send last in the saga) is `mail/outbound.py`'s, unchanged.
- **Size.** A fetch reads at most what a 70 MB message needs in base64 inside JSON, and
  checks `sizeEstimate` before decoding: past `MAX_RAW_EMAIL_BYTES` only the size comes
  back. One `format=raw` call per message, not a `format=minimal` call first: the quota
  budget of `mail/limits.py` (80 fetches a minute x 60 units) has no room for a second call.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import format_datetime
from typing import Any

import httpx2

from cashflow.config import Settings
from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.connectors.mail.base import (
    MailboxAuthExpired,
    MailboxCursorExpired,
    MailboxSendNotAllowed,
    MessagePage,
    MessageRef,
    OutboundEmail,
    RawEmail,
    SentEmail,
    Subscription,
)
from cashflow.mail.limits import MAX_RAW_EMAIL_BYTES

GMAIL_API = "https://gmail.googleapis.com"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a URL, not a password
GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly"
# Send only (Google: "Send email on your behalf", a sensitive scope, not restricted); neither
# read nor modify. With gmail.readonly: read the inbox + send replies, nothing else.
GMAIL_SEND = "https://www.googleapis.com/auth/gmail.send"
SENT_LOOKBACK = "newer_than:7d"  # a retry happens within minutes; a week is ample
SENT_SCAN_MAX = 25
_SEND_KEY = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_SCOPE_REASONS = frozenset({"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"})
TIMEOUT = httpx2.Timeout(30.0, connect=5.0)
TOKEN_EARLY_S = 60  # a cached access token is renewed this long before it expires
HISTORY_MAX_RESULTS = 500  # Gmail's cap for history.list
# base64 makes 3 bytes into 4; the JSON around `raw` is a few hundred bytes.
FETCH_RESPONSE_CAP = MAX_RAW_EMAIL_BYTES * 4 // 3 + 64 * 1024
ERROR_BODY_CAP = 16 * 1024  # enough for Google's error JSON; nothing more is read
_RETRYABLE = frozenset({408, 425, 429, 500, 502, 503, 504})
_RATE_LIMIT_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
_REASON = re.compile(r"^[A-Za-z_]{1,64}$")
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
AUTH_EXPIRED = "gmail authorization expired: reconnect"


def _reason(content: bytes) -> str:
    """Google's short error code (`invalid_grant`, `insufficientPermissions`,
    `FAILED_PRECONDITION`), never its message, which can quote data."""
    try:
        body = json.loads(content)
    except (ValueError, UnicodeDecodeError):
        return ""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    found: object = error  # the token endpoint: {"error": "invalid_grant", ...}
    if isinstance(error, dict):  # the Gmail API: {"error": {"errors": [{"reason": ...}]}}
        errors = error.get("errors")
        first = errors[0] if isinstance(errors, list) and errors else None
        found = first.get("reason") if isinstance(first, dict) else error.get("status")
    return found if isinstance(found, str) and _REASON.match(found) else ""


@dataclass
class TokenCache:
    """Access tokens in process memory only, by a hash of the refresh token that made them
    (a reconnect brings a new refresh token, so a new entry). Lost on restart: harmless."""

    clock: Callable[[], float] = time.monotonic
    _tokens: dict[str, tuple[str, float]] = field(default_factory=dict)

    def get(self, key: str) -> str | None:
        found = self._tokens.get(key)
        if found is None or self.clock() >= found[1]:
            return None
        return found[0]

    def put(self, key: str, token: str, expires_in: int) -> None:
        self._tokens[key] = (token, self.clock() + max(0, expires_in - TOKEN_EARLY_S))

    def drop(self, key: str) -> None:
        self._tokens.pop(key, None)


TOKENS = TokenCache()  # the worker's one cache, shared by every connector it opens


@dataclass(frozen=True)
class GmailApp:
    """Our OAuth client at Google (`GMAIL_OAUTH_CLIENT_ID` / `_SECRET`): the same for every
    tenant. `transport` lets the tests put a fake Google behind it."""

    client_id: str
    client_secret: str = field(repr=False)
    transport: httpx2.AsyncBaseTransport | None = None
    tokens: TokenCache = field(default_factory=lambda: TOKENS, repr=False)

    def http(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(timeout=TIMEOUT, transport=self.transport)

    def cache_key(self, refresh_token: str) -> str:
        return hashlib.sha256(f"{self.client_id}\n{refresh_token}".encode()).hexdigest()


def _transient(what: str, exc: httpx2.TransportError) -> TransientConnectorError:
    if isinstance(exc, httpx2.TimeoutException):
        return TransientConnectorError(f"gmail {what}: timed out")
    return TransientConnectorError(f"gmail {what}: can't connect ({type(exc).__name__})")


def http_error(
    what: str, status: int, content: bytes
) -> TransientConnectorError | PermanentConnectorError:
    """One HTTP failure → our error, with the status and Google's reason only."""
    reason = _reason(content)
    message = f"gmail {what}: HTTP {status} {reason}".rstrip()
    if status in _RETRYABLE or (status == 403 and reason in _RATE_LIMIT_REASONS):
        return TransientConnectorError(message)
    return PermanentConnectorError(message)


async def _read(response: httpx2.Response, cap: int) -> bytes | None:
    """The body, or None as soon as it passes `cap` (the rest is never read)."""
    chunks, size = [], 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > cap:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def refresh_access_token(
    app: GmailApp, http: httpx2.AsyncClient, refresh_token: str
) -> tuple[str, int]:
    """`grant_type=refresh_token` → (access token, seconds it lives)."""
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": app.client_id,
        "client_secret": app.client_secret,
    }
    try:
        response = await http.post(TOKEN_URL, data=form, headers={"Accept": "application/json"})
    except httpx2.TransportError as exc:
        raise _transient("token refresh", exc) from None
    if response.status_code != 200:
        if _reason(response.content) == "invalid_grant":
            raise MailboxAuthExpired(AUTH_EXPIRED)
        raise http_error("token refresh", response.status_code, response.content)
    try:
        body = response.json()
        token, expires_in = body["access_token"], int(body.get("expires_in", 3600))
    except (ValueError, KeyError, TypeError):
        raise PermanentConnectorError("gmail token refresh: an answer without a token") from None
    if not isinstance(token, str) or not token:
        raise PermanentConnectorError("gmail token refresh: an answer without a token")
    return token, expires_in


def _json(content: bytes, what: str) -> dict[str, Any]:
    try:
        body = json.loads(content)
    except (ValueError, UnicodeDecodeError):
        raise PermanentConnectorError(f"gmail {what}: not JSON") from None
    if not isinstance(body, dict):
        raise PermanentConnectorError(f"gmail {what}: not a JSON object")
    return body


def _decimal(value: object) -> str | None:
    text = str(value) if isinstance(value, (str, int)) else ""
    return text if text.isdecimal() else None


class _NotFound(PermanentConnectorError):
    """A 404, for the callers that read it as something more specific."""


class GmailMailbox:
    def __init__(
        self,
        app: GmailApp,
        mailbox: str,
        refresh_token: str,
        topic: str | None,
        *,
        base_url: str = GMAIL_API,
        can_send: bool = False,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self.mailbox = mailbox.lower()
        self.can_send = can_send
        self._clock = clock
        self._app, self._refresh_token, self._topic = app, refresh_token, topic
        self._key = app.cache_key(refresh_token)
        self._base = base_url.rstrip("/") + "/gmail/v1/users/me"
        self._http = app.http()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ---------------------------------------------------------------- tokens + calls
    async def _access_token(self) -> str:
        token = self._app.tokens.get(self._key)
        if token is None:
            token, expires_in = await refresh_access_token(
                self._app, self._http, self._refresh_token
            )
            self._app.tokens.put(self._key, token, expires_in)
        return token

    async def _call(
        self,
        what: str,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | list[str]] | None = None,
        body: dict[str, Any] | None = None,
        cap: int = 1024 * 1024,
    ) -> bytes | None:
        """One API call; the body of a 2xx answer, or None when it is larger than `cap`."""
        for attempt in (1, 2):
            token = await self._access_token()
            try:
                async with self._http.stream(
                    method,
                    self._base + path,
                    params=params,
                    json=body,
                    headers={"Authorization": f"Bearer {token}"},
                ) as response:
                    status = response.status_code
                    if 200 <= status < 300:
                        return await _read(response, cap)
                    content = await _read(response, ERROR_BODY_CAP) or b""
            except httpx2.TransportError as exc:
                raise _transient(what, exc) from None
            if status == 401:
                self._app.tokens.drop(self._key)
                if attempt == 1:
                    continue  # the token was revoked or expired early: one fresh one
                raise MailboxAuthExpired(AUTH_EXPIRED)
            if status == 404:
                raise _NotFound(f"gmail {what}: HTTP 404")
            raise http_error(what, status, content)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _call_json(self, what: str, method: str, path: str, **kw: Any) -> dict[str, Any]:
        content = await self._call(what, method, path, **kw)
        if content is None:
            raise PermanentConnectorError(f"gmail {what}: answer too large")
        return _json(content, what) if content else {}

    # ---------------------------------------------------------------- the watch
    async def subscribe(self) -> Subscription:
        """`users.watch` on INBOX → Pub/Sub. Its `historyId` is the starting cursor."""
        if not self._topic:
            raise PermanentConnectorError("gmail watch: the connection has no pubsub_topic")
        body = {"topicName": self._topic, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"}
        answer = await self._call_json("watch", "POST", "/watch", body=body)
        history_id, expiration = _decimal(answer.get("historyId")), answer.get("expiration")
        if history_id is None or _decimal(expiration) is None:
            raise PermanentConnectorError("gmail watch: no historyId or expiration")
        expires = dt.datetime.fromtimestamp(int(str(expiration)) / 1000, dt.UTC)
        return Subscription(self.mailbox, expires, start_cursor=history_id)

    async def renew(self, sub: Subscription) -> Subscription:
        """A watch is renewed by watching again (Google: at least every 7 days)."""
        return await self.subscribe()

    async def stop(self) -> None:
        await self._call("stop", "POST", "/stop")

    async def email_address(self) -> str:
        """The authorised account (`users.getProfile`), lower-cased."""
        answer = await self._call_json("profile", "GET", "/profile")
        address = answer.get("emailAddress")
        if not isinstance(address, str) or "@" not in address:
            raise PermanentConnectorError("gmail profile: no email address")
        return address.lower()

    # ---------------------------------------------------------------- what's new
    async def list_new(self, cursor: str | None, limit: int) -> MessagePage:
        if limit < 1:
            raise PermanentConnectorError("a page holds at least one message")
        if cursor is None:  # no watch yet: its historyId will be the start
            return MessagePage((), None, False)
        if not cursor.isdecimal():
            raise PermanentConnectorError("a mailbox cursor is a decimal position")
        params: dict[str, str | list[str]] = {
            "startHistoryId": cursor,
            "historyTypes": ["messageAdded", "labelAdded"],
            "labelId": "INBOX",
            "maxResults": str(min(limit, HISTORY_MAX_RESULTS)),
        }
        ids: dict[str, None] = {}  # an ordered set: first seen, first listed
        last_record: str | None = None
        while True:
            try:
                page = await self._call_json("history.list", "GET", "/history", params=params)
            except _NotFound:
                raise MailboxCursorExpired("gmail history.list: position too old") from None
            for record in page.get("history") or []:
                for message_id in _inbox_arrivals(record):
                    ids[message_id] = None
                last_record = _decimal(record.get("id")) or last_record
            refs = tuple(MessageRef(i) for i in ids)
            token = page.get("nextPageToken")
            if not isinstance(token, str) or not token:
                current = _decimal(page.get("historyId")) or cursor
                return MessagePage(refs, max(cursor, current, key=int), False)
            if len(ids) >= limit:
                return MessagePage(refs, last_record or cursor, True)
            params = params | {"pageToken": token}

    # ---------------------------------------------------------------- one message
    async def fetch(self, ref: MessageRef) -> RawEmail:
        if not _MESSAGE_ID.match(ref.message_id):
            raise PermanentConnectorError("not a gmail message id")
        try:
            content = await self._call(
                "messages.get",
                "GET",
                f"/messages/{ref.message_id}",
                params={"format": "raw", "fields": "sizeEstimate,raw"},
                cap=FETCH_RESPONSE_CAP,
            )
        except _NotFound:  # deleted since it was listed
            raise PermanentConnectorError("no such message in the mailbox") from None
        if content is None:  # bigger than any message we accept: the size, a lower bound
            return RawEmail(b"", FETCH_RESPONSE_CAP * 3 // 4)
        answer = _json(content, "messages.get")
        size = answer.get("sizeEstimate")
        if isinstance(size, int) and size > MAX_RAW_EMAIL_BYTES:
            return RawEmail(b"", size)
        raw = answer.get("raw")
        if not isinstance(raw, str):
            raise PermanentConnectorError("gmail messages.get: no raw message")
        try:
            data = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        except (binascii.Error, ValueError):
            raise PermanentConnectorError("gmail messages.get: raw is not base64url") from None
        if len(data) > MAX_RAW_EMAIL_BYTES:
            return RawEmail(b"", len(data))
        return RawEmail(data, len(data))

    # ---------------------------------------------------------------- sending (6.6)
    def message_id_for(self, key: str) -> str:
        return f"<{key}@{self.mailbox.rsplit('@', 1)[-1]}>"

    async def _already_sent(self, email: OutboundEmail, message_id: str) -> str | None:
        """The Gmail id of a message we sent before with this Message-ID, else None."""
        bare = message_id.strip("<>")
        found = await self._call_json(
            "messages.list",
            "GET",
            "/messages",
            params={"q": f"rfc822msgid:{bare}", "includeSpamTrash": "true", "maxResults": "1"},
        )
        for item in found.get("messages") or []:
            if isinstance(item.get("id"), str) and _MESSAGE_ID.match(item["id"]):
                return str(item["id"])
        # Google may rewrite a client's Message-ID and keep ours as X-Google-Original-Message-ID.
        recent = await self._call_json(
            "messages.list",
            "GET",
            "/messages",
            params={
                "q": f"in:sent to:{email.to} {SENT_LOOKBACK}",
                "maxResults": str(SENT_SCAN_MAX),
            },
        )
        for item in recent.get("messages") or []:
            gid = item.get("id")
            if not isinstance(gid, str) or not _MESSAGE_ID.match(gid):
                continue
            meta = await self._call_json(
                "messages.get",
                "GET",
                f"/messages/{gid}",
                params={
                    "format": "metadata",
                    "metadataHeaders": ["Message-ID", "X-Google-Original-Message-ID"],
                    "fields": "id,payload/headers",
                },
            )
            headers = (meta.get("payload") or {}).get("headers") or []
            if any(
                isinstance(h, dict) and str(h.get("value", "")).strip() == message_id
                for h in headers
            ):
                return gid
        return None

    async def send(self, email: OutboundEmail) -> SentEmail:
        """`users.messages.send` from this mailbox, once per `email.idempotency_key`."""
        if not self.can_send:
            raise MailboxSendNotAllowed(
                "this mailbox was connected without the gmail.send scope: connect it again"
                " (Settings -> Mailbox) and allow sending"
            )
        if not _SEND_KEY.match(email.idempotency_key):
            raise PermanentConnectorError("an idempotency key is letters, digits and dashes")
        message_id = self.message_id_for(email.idempotency_key)
        try:
            earlier = await self._already_sent(email, message_id)
            if earlier is not None:
                return SentEmail(earlier, created=False)
            msg = EmailMessage()
            msg["Message-ID"] = message_id
            msg["Date"] = format_datetime(self._clock())
            msg["From"] = self.mailbox
            msg["To"] = email.to
            msg["Subject"] = email.subject
            if email.in_reply_to:
                msg["In-Reply-To"] = email.in_reply_to
                msg["References"] = email.in_reply_to
            msg.set_content(email.body, charset="utf-8")
            raw = base64.urlsafe_b64encode(msg.as_bytes()).decode().rstrip("=")
            answer = await self._call_json(
                "messages.send", "POST", "/messages/send", body={"raw": raw}
            )
        except _NotFound:
            raise PermanentConnectorError("gmail send: the mailbox answered 404") from None
        except PermanentConnectorError as exc:
            if any(reason in str(exc) for reason in _SCOPE_REASONS):
                raise MailboxSendNotAllowed(
                    "Google refused: the mailbox's consent has no gmail.send: connect it again"
                ) from None
            raise
        sent_id = answer.get("id")
        if not isinstance(sent_id, str) or not sent_id:
            raise PermanentConnectorError("gmail messages.send: no message id in the answer")
        return SentEmail(sent_id, created=True)

    async def send_mime(self, msg: EmailMessage) -> str:
        """6.6d (the platform mailer): `users.messages.send` of a message built by the
        caller, with NO duplicate search first. A `gmail.send`-only consent can't search the
        mailbox (`messages.list` needs a read scope), so a retry after a lost answer may send
        twice: acceptable for a reset link or an invitation, never for a customer reply (that
        is `send`, above). Returns Gmail's message id."""
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode().rstrip("=")
        try:
            answer = await self._call_json(
                "messages.send", "POST", "/messages/send", body={"raw": raw}
            )
        except _NotFound:
            raise PermanentConnectorError("gmail send: the mailbox answered 404") from None
        sent_id = answer.get("id")
        if not isinstance(sent_id, str) or not sent_id:
            raise PermanentConnectorError("gmail messages.send: no message id in the answer")
        return sent_id


def gmail_app_from_settings(settings: Settings) -> GmailApp | None:
    """Our Google OAuth client, or None when `GMAIL_OAUTH_CLIENT_ID`/`_SECRET` are unset
    (then a real Gmail connection can't be opened, and says so)."""
    if settings.gmail_oauth_client_id is None or settings.gmail_oauth_client_secret is None:
        return None
    return GmailApp(
        settings.gmail_oauth_client_id, settings.gmail_oauth_client_secret.get_secret_value()
    )


def _inbox_arrivals(record: dict[str, Any]) -> list[str]:
    """The message ids one history record brings into the inbox: added with INBOX, or given
    the INBOX label later ("Not spam", back from the archive). Malformed ids are skipped."""
    found: list[object] = []
    for added in record.get("messagesAdded") or []:
        message = added.get("message") or {}
        labels = message.get("labelIds")
        if isinstance(labels, list) and "INBOX" not in labels:
            continue
        found.append(message.get("id"))
    for change in record.get("labelsAdded") or []:
        added_labels = change.get("labelIds")
        message = change.get("message") or {}
        now = message.get("labelIds")
        if not isinstance(added_labels, list) or "INBOX" not in added_labels:
            continue  # another label (starred, important ...) on a message
        if isinstance(now, list) and ("INBOX" not in now or "SPAM" in now):
            continue  # moved again since: not in the inbox any more
        found.append(message.get("id"))
    return [m for m in found if isinstance(m, str) and _MESSAGE_ID.match(m)]
