"""A fake Google for the Gmail tests (phase 3.1b): the token endpoint and the Gmail API v1,
offline, through an `httpx2.MockTransport` (like `tests/fake_idp.py` for SSO).

It keeps what the connector depends on, as Google documents it:
- **OAuth**: `authorization_code` checks the code, the redirect URI and PKCE (SHA256 of the
  verifier = the challenge); `refresh_token` gives a 1-hour access token, or
  `400 invalid_grant` for a revoked one. The granted `scope` is what the test sets.
- **Gmail**: a mailbox whose `historyId` grows with each delivered message; `users.watch`
  answers the current `historyId` and an expiry 7 days out (epoch ms); `history.list`
  returns the records after `startHistoryId` (INBOX only, `maxResults` per page,
  `nextPageToken`), `404` when the start is older than `oldest_history`; `messages.get`
  with `format=raw` (base64url, padding stripped, as Google sends it) and `sizeEstimate`.
- **Sending (6.6)**: `messages.send` (base64url RFC 5322 in `raw`) puts the message in SENT;
  `messages.list` answers `q=rfc822msgid:<id>` and `q=in:sent to:<address> ...`;
  `messages.get` with `format=metadata` returns the asked headers. `rewrite_message_id` plays
  Google replacing a client's Message-ID (ours kept as X-Google-Original-Message-ID).
- **Errors**: queue a status per endpoint (`fail("history", 503)`); each error body holds
  `SECRET_IN_BODY`, so a test can check our messages never repeat a body.
"""

from __future__ import annotations

import base64
import email
import hashlib
import json
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from email import policy
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2

from cashflow.connectors.mail.gmail import GMAIL_READONLY, GmailApp, TokenCache

CLIENT_ID, CLIENT_SECRET = "gmail-client-test.apps.googleusercontent.com", "gmail-secret-for-tests"
MAILBOX = "ar@rimalcrest-distribution.example.com"
TOPIC = "projects/cashflow-demo/topics/gmail-push"
SECRET_IN_BODY = "Invoice INV-2026-0076 overdue, quoted mail text"  # noqa: S105 - mail text, never in our errors

REASONS = {
    400: "badRequest",
    401: "authError",
    403: "insufficientPermissions",
    404: "notFound",
    429: "rateLimitExceeded",
    500: "backendError",
    503: "backendError",
}


def id_token(claims: dict[str, Any]) -> str:
    """An ID token as Google's token endpoint sends it (the signature is not checked by us:
    OIDC Core 3.1.3.7, a token straight from the token endpoint over TLS)."""

    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256', 'kid': 'test'})}.{part(claims)}.c2lnbmF0dXJl"


def google_claims(email: str, **extra: Any) -> dict[str, Any]:
    return {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "1234567890",
        "email": email,
        "email_verified": True,
    } | extra


@dataclass
class _Code:
    challenge: str
    redirect_uri: str
    used: bool = False


@dataclass
class FakeGoogle:
    mailbox: str = MAILBOX
    account: str | None = None  # who signs in (default: the mailbox itself)
    granted_scope: str = GMAIL_READONLY
    history_id: int = 1000
    oldest_history: int = 0  # a startHistoryId below this → 404
    size_override: dict[str, int] = field(default_factory=dict)
    messages: dict[str, bytes] = field(default_factory=dict)
    history: list[tuple[int, str, tuple[str, ...]]] = field(default_factory=list)
    label_records: dict[int, tuple[str, ...]] = field(default_factory=dict)  # labelAdded
    refresh_tokens: set[str] = field(default_factory=set)
    access_tokens: set[str] = field(default_factory=set)
    calls: Counter[str] = field(default_factory=Counter)
    requests: list[httpx2.Request] = field(default_factory=list)
    watches: list[dict[str, Any]] = field(default_factory=list)
    sent: dict[str, bytes] = field(default_factory=dict)  # gmail id -> the stored message
    rewrite_message_id: bool = False
    # 6.6d: when set, the code exchange also answers an (unsigned) ID token with these claims
    id_token_claims: dict[str, Any] | None = None
    revoked: list[str] = field(default_factory=list)  # tokens sent to /revoke
    _errors: dict[str, list[int]] = field(default_factory=dict)
    _codes: dict[str, _Code] = field(default_factory=dict)

    # ---------------------------------------------------------------- test controls
    def app(self, tokens: TokenCache | None = None) -> GmailApp:
        return GmailApp(
            CLIENT_ID,
            CLIENT_SECRET,
            transport=httpx2.MockTransport(self.handler),
            tokens=tokens or TokenCache(),
        )

    def new_refresh_token(self) -> str:
        token = "1//fake-refresh-" + uuid.uuid4().hex
        self.refresh_tokens.add(token)
        return token

    def revoke_all(self) -> None:
        self.refresh_tokens.clear()
        self.access_tokens.clear()

    def deliver(self, raw: bytes, labels: tuple[str, ...] = ("INBOX",)) -> str:
        """A message arrives: the mailbox moves to a new historyId."""
        self.history_id += 1
        message_id = f"{0x18C0000000000000 + self.history_id:016x}"
        self.messages[message_id] = raw
        self.history.append((self.history_id, message_id, labels))
        return message_id

    def relabel(self, message_id: str, added: tuple[str, ...], now: tuple[str, ...]) -> None:
        """A person changes a message's labels ("Not spam": added INBOX, now INBOX): Gmail
        records a `labelAdded` history entry, not a new message."""
        self.history_id += 1
        self.history.append((self.history_id, message_id, now))
        self.label_records[self.history_id] = added

    def fail(self, endpoint: str, *statuses: int) -> None:
        """The next calls to `endpoint` (token, watch, stop, profile, history, messages)
        answer these statuses, one each."""
        self._errors.setdefault(endpoint, []).extend(statuses)

    def authorize(self, authorization_url: str) -> tuple[str, str, str]:
        """The user consents: (code, state, redirect_uri), as Google's redirect carries."""
        query = {k: v[0] for k, v in parse_qs(urlsplit(authorization_url).query).items()}
        assert query["response_type"] == "code" and query["client_id"] == CLIENT_ID
        assert query["code_challenge_method"] == "S256"
        code = "4/fake-code-" + uuid.uuid4().hex
        self._codes[code] = _Code(query["code_challenge"], query["redirect_uri"])
        return code, query["state"], query["redirect_uri"]

    # ---------------------------------------------------------------- the transport
    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        url = request.url
        if url.host == "oauth2.googleapis.com" and url.path == "/token":
            return self._token(request)
        if url.host == "oauth2.googleapis.com" and url.path == "/revoke":
            token = parse_qs(request.content.decode()).get("token", [""])[0]
            self.revoked.append(token)
            self.refresh_tokens.discard(token)
            return httpx2.Response(200)
        prefix = "/gmail/v1/users/me/"
        if url.host != "gmail.googleapis.com" or not url.path.startswith(prefix):
            return httpx2.Response(404)
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] not in self.access_tokens:
            return self._error(401)
        rest = url.path[len(prefix) :]
        endpoint = rest.split("/", 1)[0]
        self.calls[endpoint] += 1
        if queued := self._errors.get(endpoint):
            return self._error(queued.pop(0))
        if request.method == "POST" and rest == "watch":
            body = json.loads(request.content)
            self.watches.append(body)
            expires = int(time.time() * 1000) + 7 * 24 * 3600 * 1000
            return httpx2.Response(
                200, json={"historyId": str(self.history_id), "expiration": str(expires)}
            )
        if request.method == "POST" and rest == "stop":
            return httpx2.Response(204)
        if request.method == "GET" and rest == "profile":
            return httpx2.Response(
                200,
                json={
                    "emailAddress": self.account or self.mailbox,
                    "messagesTotal": len(self.messages),
                    "historyId": str(self.history_id),
                },
            )
        if request.method == "GET" and rest == "history":
            return self._history(request)
        if request.method == "POST" and rest == "messages/send":
            return self._send(request)
        if request.method == "GET" and rest == "messages":
            return self._list(request)
        if request.method == "GET" and endpoint == "messages":
            if request.url.params.get("format") == "metadata":
                return self._metadata(rest.split("/", 1)[1], request)
            return self._message(rest.split("/", 1)[1], request)
        return httpx2.Response(404)

    def _error(self, status: int) -> httpx2.Response:
        reason = REASONS.get(status, "unknown")
        body = {
            "error": {
                "code": status,
                "message": SECRET_IN_BODY,
                "errors": [{"reason": reason, "message": SECRET_IN_BODY}],
            }
        }
        return httpx2.Response(status, json=body)

    def _token(self, request: httpx2.Request) -> httpx2.Response:
        self.calls["token"] += 1
        if queued := self._errors.get("token"):
            status = queued.pop(0)
            return httpx2.Response(status, json={"error": "server_error"})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET:
            return httpx2.Response(401, json={"error": "invalid_client"})
        if form.get("grant_type") == "refresh_token":
            if form.get("refresh_token") not in self.refresh_tokens:
                return httpx2.Response(
                    400,
                    json={"error": "invalid_grant", "error_description": SECRET_IN_BODY},
                )
            return httpx2.Response(200, json=self._access())
        if form.get("grant_type") == "authorization_code":
            pending = self._codes.get(form.get("code", ""))
            verifier = form.get("code_verifier", "")
            digest = hashlib.sha256(verifier.encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if (
                pending is None
                or pending.used
                or pending.redirect_uri != form.get("redirect_uri")
                or pending.challenge != challenge
            ):
                return httpx2.Response(400, json={"error": "invalid_grant"})
            pending.used = True
            answer = self._access() | {"refresh_token": self.new_refresh_token()}
            if self.id_token_claims is not None:
                answer["id_token"] = id_token(self.id_token_claims)
            return httpx2.Response(200, json=answer)
        return httpx2.Response(400, json={"error": "unsupported_grant_type"})

    def _access(self) -> dict[str, Any]:
        token = "ya29.fake-" + uuid.uuid4().hex
        self.access_tokens.add(token)
        return {
            "access_token": token,
            "expires_in": 3599,
            "scope": self.granted_scope,
            "token_type": "Bearer",
        }

    def _history(self, request: httpx2.Request) -> httpx2.Response:
        params = request.url.params
        assert params.get_list("historyTypes") == ["messageAdded", "labelAdded"]
        assert params["labelId"] == "INBOX"
        start = int(params["startHistoryId"])
        if start < self.oldest_history:
            return self._error(404)
        records = [r for r in self.history if r[0] > start and "INBOX" in r[2]]
        offset = int(params.get("pageToken") or 0)
        size = int(params.get("maxResults") or 100)
        chunk = records[offset : offset + size]
        body: dict[str, Any] = {"historyId": str(self.history_id)}
        if chunk:  # Google leaves `history` out when there is none
            body["history"] = [self._record(rid, mid, labels) for rid, mid, labels in chunk]
        if offset + size < len(records):
            body["nextPageToken"] = str(offset + size)
        return httpx2.Response(200, json=body)

    def _record(self, rid: int, mid: str, labels: tuple[str, ...]) -> dict[str, Any]:
        message = {"id": mid, "threadId": mid, "labelIds": list(labels)}
        record: dict[str, Any] = {"id": str(rid), "messages": [{"id": mid, "threadId": mid}]}
        if rid in self.label_records:
            record["labelsAdded"] = [
                {"message": message, "labelIds": list(self.label_records[rid])}
            ]
        else:
            record["messagesAdded"] = [{"message": message}]
        return record

    def _message(self, message_id: str, request: httpx2.Request) -> httpx2.Response:
        assert request.url.params["format"] == "raw"
        raw = self.messages.get(message_id)
        if raw is None:
            return self._error(404)
        encoded = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
        size = self.size_override.get(message_id, len(raw))
        return httpx2.Response(200, json={"id": message_id, "sizeEstimate": size, "raw": encoded})

    # ---------------------------------------------------------------- sending (6.6)
    def _send(self, request: httpx2.Request) -> httpx2.Response:
        raw_b64 = json.loads(request.content)["raw"]
        raw = base64.urlsafe_b64decode(raw_b64 + "=" * (-len(raw_b64) % 4))
        if self.rewrite_message_id:
            msg = email.message_from_bytes(raw, policy=policy.default)
            ours = msg["Message-ID"]
            del msg["Message-ID"]
            msg["Message-ID"] = f"<CAfake{uuid.uuid4().hex}@mail.gmail.com>"
            msg["X-Google-Original-Message-ID"] = ours
            raw = msg.as_bytes()
        gid = f"{0x19C0000000000000 + len(self.sent) + 1:016x}"
        self.sent[gid] = raw
        return httpx2.Response(200, json={"id": gid, "threadId": gid, "labelIds": ["SENT"]})

    def _headers(self, gid: str) -> Any:
        return email.message_from_bytes(self.sent[gid], policy=policy.default)

    def _list(self, request: httpx2.Request) -> httpx2.Response:
        q = request.url.params.get("q", "")
        found: list[str] = []
        if q.startswith("rfc822msgid:"):
            wanted = "<" + q.split(":", 1)[1].strip() + ">"
            found = [g for g in self.sent if str(self._headers(g)["Message-ID"]) == wanted]
        elif q.startswith("in:sent to:"):
            address = q.split()[1].split(":", 1)[1]
            found = [g for g in self.sent if str(self._headers(g)["To"]) == address]
        limit = int(request.url.params.get("maxResults") or 100)
        found = list(reversed(found))[:limit]  # newest first, as Gmail lists
        body: dict[str, Any] = {"resultSizeEstimate": len(found)}
        if found:  # Google leaves `messages` out when there is none
            body["messages"] = [{"id": g, "threadId": g} for g in found]
        return httpx2.Response(200, json=body)

    def _metadata(self, gid: str, request: httpx2.Request) -> httpx2.Response:
        if gid not in self.sent:
            return self._error(404)
        msg = self._headers(gid)
        names = request.url.params.get_list("metadataHeaders")
        headers = [{"name": n, "value": str(msg[n])} for n in names if msg[n] is not None]
        return httpx2.Response(200, json={"id": gid, "payload": {"headers": headers}})
