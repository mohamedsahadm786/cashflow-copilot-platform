"""What every mailbox connector promises (docs/BLUEPRINT.md section 15; phase 3.1a).

    connector = FakeMailbox("ar@rimalcrest-distribution.example.com")   # GmailMailbox: 3.1b
    sub = await connector.subscribe()                  # start push notifications
    page = await connector.list_new(cursor, limit=100) # what arrived after the cursor
    raw = await connector.fetch(page.refs[0])          # the message's RFC 5322 bytes

Rules (the same as the ERP connectors, `connectors/base.py`):
- Errors are only `TransientConnectorError` (retry: timeouts, 5xx, 429) or
  `PermanentConnectorError` (don't: no access, a mailbox that's gone, a bad cursor).
- **The cursor is the provider's mailbox position**, a decimal string that only grows
  (Gmail's `historyId`; the fake's message number). `list_new(cursor)` returns what arrived
  after it, oldest first, and the position to save next. Seeing a message twice is fine (the
  fetch is idempotent); missing one is not.
- `fetch` never returns more than `MAX_RAW_EMAIL_BYTES` of data: past it, the size only
  (`RawEmail.data` empty), so a huge message is never loaded into memory.
- No provider field names past `connectors/mail/`: the rest of the app sees these DTOs.

Different from BLUEPRINT's sketch, on purpose: `subscribe()` takes no arguments (a Gmail watch
needs the Pub/Sub topic, a Graph subscription the notification URL and client state: each
connector reads its own from the connection's config), and `send()` is not here yet: it
joins with its first caller, the approved outbound message (M4).

Two permanent errors are named (3.1b), because the sync answers them differently from a plain
"no": `MailboxAuthExpired` (the mailbox owner's consent is gone: the connection goes to
`error` and the tenant admin gets one reconnect task) and `MailboxCursorExpired` (the saved
position is too old for the provider: the sync starts again from now and says so in a task).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Protocol

from cashflow.connectors.base import PermanentConnectorError


class MailboxAuthExpired(PermanentConnectorError):
    """The mailbox's authorization is revoked or expired (Gmail: `invalid_grant`). Only a
    person can fix it, by connecting the mailbox again."""


class MailboxCursorExpired(PermanentConnectorError):
    """The saved position is older than the provider keeps (Gmail: `history.list` answers
    404 for a `startHistoryId` that is too old, typically after about a week)."""


@dataclass(frozen=True, slots=True)
class Subscription:
    external_id: str  # Gmail: the mailbox (a watch has no id); Graph: the subscriptionId
    expires_at: dt.datetime
    client_state_hash: str | None = None  # Graph only: SHA-256 of the echoed secret
    # The mailbox position when the watch started (Gmail: the watch's `historyId`). The
    # first one becomes the sync cursor, so mail from before the connection is never read.
    # None: the provider has no position (the fake: the demo reads the whole corpus).
    start_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class MessageRef:
    message_id: str  # the provider's id (Gmail: the 16-hex message id)


@dataclass(frozen=True, slots=True)
class MessagePage:
    refs: tuple[MessageRef, ...]
    cursor: str | None  # the position to save after handling these (None: nothing seen yet)
    more: bool  # True: more arrived after this page; ask again with the new cursor


@dataclass(frozen=True, slots=True)
class RawEmail:
    data: bytes  # empty when `size` is over the limit
    size: int


class MailboxConnector(Protocol):
    """Fake (3.1a); Gmail (3.1b); Microsoft 365 designed, then built."""

    async def subscribe(self) -> Subscription: ...

    async def renew(self, sub: Subscription) -> Subscription: ...

    async def list_new(self, cursor: str | None, limit: int) -> MessagePage: ...

    async def fetch(self, ref: MessageRef) -> RawEmail: ...

    async def aclose(self) -> None:
        """Close the network client (the fake holds nothing)."""
