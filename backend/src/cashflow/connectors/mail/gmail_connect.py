"""Connect (or disconnect) a tenant's Gmail mailbox: an operator tool (phase 3.1b), until the
tenant settings screen (3.7b) runs the same steps behind a button.

    make gmail-connect TENANT=rimalcrest MAILBOX=ar@x.com TOPIC=projects/<id>/topics/<name>
    make gmail-disconnect TENANT=rimalcrest [MAILBOX=ar@x.com]

Connect, step by step (docs/runbooks/gmail.md has the Google Cloud side):
1. **Consent in the browser, RFC 8252 loopback flow** (Google's flow for a "Desktop app"
   client): a one-shot listener on `127.0.0.1` at a random free port is the redirect URI.
   The URL asks for `gmail.readonly` + (6.6) `gmail.send` **only**, `access_type=offline`
   (a refresh token),
   `prompt=consent` (Google sends a refresh token only on a consent screen), `login_hint` =
   the mailbox, PKCE S256 (`auth/oidc.py`'s helpers) and a random `state`. The listener
   takes exactly one callback, and waits at most 5 minutes.
2. `state` must match (else: refused, no code exchange), the code is exchanged with the
   PKCE verifier, and the granted scopes must be gmail.readonly, optionally with gmail.send
   (Google lets the person untick send: then the mailbox reads but never sends, and says so
   at the first approved reply). Anything else (modify, full access, no read) is refused,
   not stored. The scopes granted are kept in the connection's config.
3. The authorised account must **be** the mailbox (`users.getProfile`): consenting with the
   wrong Google account in the browser is the easy mistake.
4. A first watch (`users.watch` on INBOX → the Pub/Sub topic). Its `historyId` becomes the
   sync cursor, so mail already in the inbox is never read: only what arrives from now on.
5. One transaction: the connection (created, or updated on a reconnect) with the refresh
   token **envelope-encrypted** like the Odoo key, status `active`, the watch row, the
   cursor, any open "reconnect" task closed, and an audit row `connection.connected` (no
   token in it). A reconnect of the same Gmail mailbox keeps its cursor (mail that arrived
   while it was broken is still read); one that was the demo's fake mailbox starts fresh.

The cloud has no loopback: the same steps 2-5 run behind the app's own callback
(`cashflow.api.mailbox`, Settings -> Mailbox, 6.6) with a "Web application" OAuth client.

Tokens are never printed or logged; Google's answers only by status code and error code.
Disconnect: `users.stop`, status `disabled`, the sealed token deleted, the watch row
deleted, audit `connection.disconnected`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import secrets
import sys
import uuid
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.audit import log as audit
from cashflow.auth.oidc import pkce_challenge, random_value
from cashflow.config import load_settings
from cashflow.connectors.base import ConnectorError
from cashflow.connectors.mail.base import Subscription
from cashflow.connectors.mail.gmail import (
    GMAIL_API,
    GMAIL_READONLY,
    GMAIL_SEND,
    TOKEN_URL,
    GmailApp,
    GmailMailbox,
    gmail_app_from_settings,
    http_error,
)
from cashflow.db.enums import ActorType, ArTaskKind, ArTaskStatus, ConnectionKind, ConnectionStatus
from cashflow.db.models.customers import ArTask
from cashflow.db.models.integrations import Connection, WebhookSubscription
from cashflow.security.envelope import Kms, context_for, kms_from_settings, seal
from cashflow.sync.connections import create_connection, open_mailbox_connector
from cashflow.sync.connections import record_subscription as _record_subscription
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
CALLBACK_TIMEOUT_S = 300.0
REAUTH_REASON = "mailbox_reauth_required"  # the task `mark_reauth_required` opens
_TOPIC = re.compile(r"^projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/topics/[A-Za-z][\w.~%+-]{2,254}$")
_MAILBOX = re.compile(r"^[^@\s]{1,64}@[a-z0-9.-]{1,253}\.[a-z]{2,63}$")
_SAFE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_PAGE = (
    "<!doctype html><meta charset=utf-8><title>Cashflow Copilot</title>"
    "<p>{}</p><p>You can close this tab.</p>"
)


class ConnectError(Exception):
    """The connection was not made. The message is for the operator: no token in it."""


# What we ask for, and the only sets we accept back (the person may untick sending).
REQUESTED_SCOPES = (GMAIL_READONLY, GMAIL_SEND)
ACCEPTED_GRANTS = (frozenset({GMAIL_READONLY}), frozenset({GMAIL_READONLY, GMAIL_SEND}))


@dataclass(frozen=True, slots=True)
class Grant:
    refresh_token: str
    access_token: str
    expires_in: int
    scopes: frozenset[str] = frozenset({GMAIL_READONLY})
    id_token: str | None = None  # 6.6d: only when `openid` was asked (the platform mailbox)

    @property
    def can_send(self) -> bool:
        return GMAIL_SEND in self.scopes


@dataclass(frozen=True, slots=True)
class Connected:
    connection_id: uuid.UUID
    reconnected: bool
    history_id: str  # where the sync starts (or the cursor it kept, on a reconnect)


def clean_mailbox(mailbox: str) -> str:
    cleaned = mailbox.strip().lower()
    if not _MAILBOX.match(cleaned):
        raise ConnectError(f"not a mailbox address: {mailbox!r}")
    return cleaned


def clean_topic(topic: str) -> str:
    cleaned = topic.strip()
    if not _TOPIC.match(cleaned):
        raise ConnectError("TOPIC must look like projects/<project-id>/topics/<name>")
    return cleaned


# ---------------------------------------------------------------- 1. the loopback listener
class _Listener:
    """Answers the browser's one redirect; anything else (a favicon) gets a 404."""

    def __init__(self) -> None:
        self.result: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            for _ in range(100):  # the headers: read and ignore
                header = await asyncio.wait_for(reader.readline(), 10)
                if header in (b"\r\n", b"\n", b""):
                    break
            parts = line.decode("latin-1").split()
            target = urlsplit(parts[1]) if len(parts) >= 2 and parts[0] == "GET" else None
            if target is None or target.path not in ("", "/"):
                await _respond(writer, 404, "Not found.")
                return
            if self.result.done():
                await _respond(writer, 410, "This sign-in was already handled.")
                return
            self.result.set_result({k: v[0] for k, v in parse_qs(target.query).items()})
            await _respond(writer, 200, "Cashflow Copilot received Google's answer.")
        except (TimeoutError, ConnectionError, UnicodeDecodeError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()


async def _respond(writer: asyncio.StreamWriter, status: int, text: str) -> None:
    body = _PAGE.format(text).encode()
    head = (
        f"HTTP/1.1 {status} {'OK' if status == 200 else 'Error'}\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    )
    writer.write(head.encode() + body)
    await writer.drain()


def authorization_url(
    app: GmailApp, mailbox: str, redirect_uri: str, state: str, verifier: str
) -> str:
    params = {
        "response_type": "code",
        "client_id": app.client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(REQUESTED_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "login_hint": mailbox,
        "state": state,
        "code_challenge": pkce_challenge(verifier),
        "code_challenge_method": "S256",
    }
    return f"{AUTH_URL}?{urlencode(params)}"


async def authorize(
    app: GmailApp,
    mailbox: str,
    *,
    open_browser: Callable[[str], object],
    timeout_s: float = CALLBACK_TIMEOUT_S,
) -> Grant:
    """Steps 1-2: the consent in the browser → a refresh token for read (+ send)."""
    state, verifier = random_value(), random_value()
    listener = _Listener()
    server = await asyncio.start_server(listener.handle, "127.0.0.1", 0)
    try:
        port = server.sockets[0].getsockname()[1]
        redirect_uri = f"http://127.0.0.1:{port}"
        open_browser(authorization_url(app, mailbox, redirect_uri, state, verifier))
        try:
            answer = await asyncio.wait_for(listener.result, timeout_s)
        except TimeoutError:
            raise ConnectError(f"no answer from the browser in {timeout_s:.0f} s") from None
    finally:
        server.close()
        await server.wait_closed()
    if "error" in answer:
        error = answer["error"] if _SAFE.match(answer["error"]) else "an error"
        raise ConnectError(f"Google refused the consent: {error}")
    if not secrets.compare_digest(answer.get("state", ""), state):
        raise ConnectError("the callback's state does not match: refused (not this sign-in)")
    code = answer.get("code")
    if not code:
        raise ConnectError("the callback has no code")
    return await exchange_code(app, code, redirect_uri, verifier)


async def exchange_code(
    app: GmailApp,
    code: str,
    redirect_uri: str,
    verifier: str,
    *,
    accepted: tuple[frozenset[str], ...] = ACCEPTED_GRANTS,
    wanted: str = "gmail.readonly (+ gmail.send)",
) -> Grant:
    """The code + PKCE verifier -> a Grant. `accepted`: the only scope sets stored (6.6d: the
    platform mailbox passes its send-only sets); anything else is refused, never stored."""
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": app.client_id,
        "client_secret": app.client_secret,
        "code_verifier": verifier,
    }
    async with app.http() as http:
        try:
            response = await http.post(TOKEN_URL, data=form, headers={"Accept": "application/json"})
        except httpx2.TransportError as exc:  # by name only
            raise ConnectError(f"the token endpoint failed: {type(exc).__name__}") from None
    if response.status_code != 200:
        raise ConnectError(str(http_error("code exchange", response.status_code, response.content)))
    try:
        body = response.json()
    except ValueError:
        raise ConnectError("the token endpoint answered something other than JSON") from None
    granted = frozenset(str(body.get("scope", "")).split())
    if granted not in accepted:
        # More than asked (or less): never stored. Google lists what it granted.
        raise ConnectError(f"the granted scopes are not {wanted}: refused")
    refresh, access = body.get("refresh_token"), body.get("access_token")
    if not isinstance(refresh, str) or not refresh:
        raise ConnectError(
            "Google sent no refresh token: remove the app's access at "
            "https://myaccount.google.com/permissions and connect again"
        )
    if not isinstance(access, str) or not access:
        raise ConnectError("Google sent no access token")
    id_token = body.get("id_token")
    return Grant(
        refresh,
        access,
        int(body.get("expires_in", 3600)),
        granted,
        id_token if isinstance(id_token, str) else None,
    )


# ---------------------------------------------------------------- 3-4. the account + watch
async def verify_and_watch(app: GmailApp, mailbox: str, topic: str, grant: Grant) -> Subscription:
    gmail = GmailMailbox(app, mailbox, grant.refresh_token, topic)
    app.tokens.put(app.cache_key(grant.refresh_token), grant.access_token, grant.expires_in)
    try:
        account = await gmail.email_address()
        if account != mailbox:
            raise ConnectError(
                f"you signed in as {account}, not {mailbox}: nothing stored. "
                "Connect again and pick the mailbox's own Google account"
            )
        return await gmail.subscribe()
    except ConnectorError as exc:
        raise ConnectError(str(exc)) from None
    finally:
        await gmail.aclose()


# ---------------------------------------------------------------- 5. the one transaction
async def save_connection(
    sm: async_sessionmaker[AsyncSession],
    kms: Kms,
    tenant_id: uuid.UUID,
    mailbox: str,
    topic: str,
    refresh_token: str,
    sub: Subscription,
    *,
    scopes: frozenset[str] = frozenset({GMAIL_READONLY}),
    actor_id: uuid.UUID | None = None,
) -> Connected:
    """`actor_id`: the tenant admin who connected it from the app (None: the operator tool)."""
    config: dict[str, object] = {
        "url": GMAIL_API,
        "mailbox": mailbox,
        "pubsub_topic": topic,
        "scopes": sorted(scopes),
    }
    async with tenant_transaction(sm, tenant_id) as s:
        existing = (
            await s.execute(
                select(Connection)
                .where(
                    Connection.kind == ConnectionKind.GMAIL,
                    Connection.config["mailbox"].astext == mailbox,
                )
                .order_by(Connection.created_at)
                .limit(1)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if existing is None:
            connection = await create_connection(
                s,
                kms,
                tenant_id=tenant_id,
                kind=ConnectionKind.GMAIL,
                display_name=f"Gmail {mailbox}"[:100],
                config=config,
                secret=refresh_token,
            )
        else:
            connection = existing
            if str(connection.config.get("url", "")).rstrip("/") != GMAIL_API:
                # The demo's fake mailbox becoming the real one: its positions mean nothing
                # to Gmail. Start fresh (from the watch below).
                connection.cursor = {}
            sealed = seal(kms, refresh_token, context_for(tenant_id, ConnectionKind.GMAIL.value))
            connection.config = config
            connection.secret_ciphertext = sealed.ciphertext
            connection.wrapped_data_key = sealed.wrapped_data_key
            connection.kms_key_id = sealed.kms_key_id
            connection.status = ConnectionStatus.ACTIVE
            connection.last_error = connection.last_error_at = None
            await s.flush()
        cursor_set = await _record_subscription(
            s, tenant_id, connection.id, ConnectionKind.GMAIL, sub
        )
        await s.execute(
            update(ArTask)
            .where(
                ArTask.kind == ArTaskKind.MANUAL_ACTION,
                ArTask.status == ArTaskStatus.OPEN,
                ArTask.details["reason"].astext == REAUTH_REASON,
                ArTask.details["connection_id"].astext == str(connection.id),
            )
            .values(status=ArTaskStatus.DONE)
        )
        await s.refresh(connection, ["cursor"])
        history_id = str(connection.cursor.get("history_id", sub.start_cursor))
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.USER if actor_id else ActorType.SYSTEM,
            actor_id=actor_id,
            action="connection.connected",
            subject_type="connection",
            subject_id=connection.id,
            details={
                "provider": "gmail",
                "mailbox": mailbox,
                "scope": " ".join(sorted(scopes)),
                "can_send": GMAIL_SEND in scopes,
                "reconnected": existing is not None,
                "cursor_started": cursor_set,
                "history_id": history_id,
                "watch_expires_at": sub.expires_at.isoformat(),
            },
        )
    return Connected(connection.id, existing is not None, history_id)


async def connect_mailbox(
    sm: async_sessionmaker[AsyncSession],
    kms: Kms,
    app: GmailApp,
    tenant_id: uuid.UUID,
    mailbox: str,
    topic: str,
    *,
    open_browser: Callable[[str], object],
    timeout_s: float = CALLBACK_TIMEOUT_S,
) -> Connected:
    """The whole connect: consent → checks → first watch → one transaction."""
    mailbox, topic = clean_mailbox(mailbox), clean_topic(topic)
    grant = await authorize(app, mailbox, open_browser=open_browser, timeout_s=timeout_s)
    sub = await verify_and_watch(app, mailbox, topic, grant)
    return await save_connection(
        sm, kms, tenant_id, mailbox, topic, grant.refresh_token, sub, scopes=grant.scopes
    )


async def disconnect_mailboxes(
    sm: async_sessionmaker[AsyncSession],
    kms: Kms,
    app: GmailApp,
    tenant_id: uuid.UUID,
    mailbox: str | None = None,
) -> list[tuple[str, bool]]:
    """Stop the watch (best effort: a revoked token can't stop it, and it lapses in 7 days
    anyway), then disable the connection and delete its sealed token. (mailbox, stopped)."""
    async with tenant_transaction(sm, tenant_id) as s:
        query = select(Connection.id, Connection.config).where(
            Connection.kind == ConnectionKind.GMAIL,
            Connection.status != ConnectionStatus.DISABLED,
            Connection.config["url"].astext == GMAIL_API,
        )
        if mailbox is not None:
            query = query.where(Connection.config["mailbox"].astext == clean_mailbox(mailbox))
        rows = (await s.execute(query)).all()
    done: list[tuple[str, bool]] = []
    for connection_id, config in rows:
        stopped = True
        try:
            async with tenant_transaction(sm, tenant_id) as s:
                gmail = await open_mailbox_connector(s, connection_id, kms=kms, gmail=app)
            try:
                if isinstance(gmail, GmailMailbox):
                    await gmail.stop()
            finally:
                await gmail.aclose()
        except ConnectorError:
            stopped = False
        async with tenant_transaction(sm, tenant_id) as s:
            await s.execute(
                update(Connection)
                .where(Connection.id == connection_id)
                .values(
                    status=ConnectionStatus.DISABLED,
                    last_error=None,
                    last_error_at=None,
                    secret_ciphertext=None,
                    wrapped_data_key=None,
                    kms_key_id=None,
                )
            )
            await s.execute(
                delete(WebhookSubscription).where(
                    WebhookSubscription.connection_id == connection_id
                )
            )
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="connection.disconnected",
                subject_type="connection",
                subject_id=connection_id,
                details={
                    "provider": "gmail",
                    "mailbox": config["mailbox"],
                    "watch_stopped": stopped,
                },
            )
        done.append((str(config["mailbox"]), stopped))
    return done


# ---------------------------------------------------------------- the command line
def _open_browser(url: str) -> None:
    print("Opening the browser for Google's consent screen. If it doesn't open, visit:")
    print(url)
    webbrowser.open(url)


async def _main(args: argparse.Namespace) -> int:
    settings = load_settings()
    app = gmail_app_from_settings(settings)
    if app is None:
        print("GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET must be set in .env")
        print("(a Google OAuth client of type Desktop app: docs/runbooks/gmail.md)")
        return 1
    kms = kms_from_settings(settings)
    engine = create_async_engine(settings.database_url.get_secret_value())
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tenants = {t.slug: t.tenant_id for t in await list_active_tenants(sm)}
        tenant_id = tenants.get(args.tenant.strip().lower())
        if tenant_id is None:
            print(f"no active tenant {args.tenant!r}")
            return 1
        if args.command == "connect":
            done = await connect_mailbox(
                sm, kms, app, tenant_id, args.mailbox, args.topic, open_browser=_open_browser
            )
            what = "reconnected" if done.reconnected else "connected"
            print(f"{what}; watching from historyId {done.history_id}; next: make schedules")
        else:
            stopped = await disconnect_mailboxes(sm, kms, app, tenant_id, args.mailbox)
            if not stopped:
                print("no connected Gmail mailbox to disconnect")
            for address, watch_stopped in stopped:
                note = "" if watch_stopped else " (watch not stopped: it lapses within 7 days)"
                print(f"disconnected {address}{note}")
    except ConnectError as exc:
        print(f"not connected: {exc}")
        return 1
    finally:
        await engine.dispose()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    connect = sub.add_parser("connect", help="consent in the browser, then watch the inbox")
    connect.add_argument("--tenant", required=True)
    connect.add_argument("--mailbox", required=True)
    connect.add_argument("--topic", required=True, help="projects/<id>/topics/<name>")
    disconnect = sub.add_parser("disconnect", help="stop the watch and disable the mailbox")
    disconnect.add_argument("--tenant", required=True)
    disconnect.add_argument("--mailbox")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
