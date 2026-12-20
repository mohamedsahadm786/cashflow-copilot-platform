"""The Gmail connector against a fake Google (phase 3.1b): no network, no credentials."""

from __future__ import annotations

import datetime as dt
from email.message import EmailMessage

import pytest
from pydantic import SecretStr

from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.connectors.mail.base import (
    MailboxAuthExpired,
    MailboxCursorExpired,
    MessageRef,
    Subscription,
)
from cashflow.connectors.mail.gmail import (
    FETCH_RESPONSE_CAP,
    GmailMailbox,
    TokenCache,
    gmail_app_from_settings,
)
from cashflow.mail.limits import MAX_RAW_EMAIL_BYTES
from tests.conftest import make_settings
from tests.fake_google import MAILBOX, SECRET_IN_BODY, TOPIC, FakeGoogle


def _mail(n: int) -> bytes:
    msg = EmailMessage()
    msg["Message-ID"] = f"<gmail-test-{n}@customer.example>"
    msg["From"] = "ap@customer.example"
    msg["To"] = MAILBOX
    msg["Subject"] = f"Remittance {n}"
    msg.set_content(f"Payment advice {n}: AED 24,085.00 for INV-2026-0076")
    return msg.as_bytes()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


def _mailbox(google: FakeGoogle, tokens: TokenCache | None = None) -> GmailMailbox:
    return GmailMailbox(google.app(tokens), MAILBOX, google.new_refresh_token(), TOPIC)


# ================================================================== the watch
async def test_watch_asks_for_inbox_on_the_topic_and_returns_the_start_cursor(
    google: FakeGoogle,
) -> None:
    google.deliver(_mail(1))
    gmail = _mailbox(google)
    sub = await gmail.subscribe()
    await gmail.aclose()
    assert google.watches == [
        {"topicName": TOPIC, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"}
    ]
    assert sub.external_id == MAILBOX and sub.start_cursor == "1001"
    left = sub.expires_at - dt.datetime.now(dt.UTC)
    assert dt.timedelta(days=6, hours=23) < left <= dt.timedelta(days=7)


async def test_renew_watches_again(google: FakeGoogle) -> None:
    gmail = _mailbox(google)
    first = await gmail.subscribe()
    again = await gmail.renew(first)
    await gmail.aclose()
    assert len(google.watches) == 2 and again.expires_at >= first.expires_at


async def test_watch_without_a_topic_is_refused(google: FakeGoogle) -> None:
    gmail = GmailMailbox(google.app(), MAILBOX, google.new_refresh_token(), None)
    with pytest.raises(PermanentConnectorError, match="pubsub_topic"):
        await gmail.subscribe()
    await gmail.aclose()
    assert google.calls["watch"] == 0


# ================================================================== listing
async def test_history_pages_are_followed_and_the_cursor_is_the_mailbox_position(
    google: FakeGoogle,
) -> None:
    ids = [google.deliver(_mail(i)) for i in range(5)]
    google.deliver(_mail(99), labels=("SENT",))  # not inbox mail: never listed
    gmail = _mailbox(google)
    page = await gmail.list_new("1000", limit=100)
    assert [r.message_id for r in page.refs] == ids
    assert page.cursor == str(google.history_id) and page.more is False
    again = await gmail.list_new(page.cursor, limit=100)
    await gmail.aclose()
    assert again.refs == () and again.cursor == page.cursor


async def test_a_message_moved_from_spam_to_the_inbox_is_listed(google: FakeGoogle) -> None:
    """P2-14 (19 Dec live run): "Not spam" is a label change, not a new message."""
    spam = google.deliver(_mail(1), labels=("SPAM", "UNREAD"))
    gmail = _mailbox(google)
    first = await gmail.list_new("1000", limit=100)
    assert first.refs == ()  # in Spam: not ours yet
    google.relabel(spam, added=("INBOX",), now=("INBOX", "UNREAD"))
    second = await gmail.list_new(first.cursor, limit=100)
    await gmail.aclose()
    assert [r.message_id for r in second.refs] == [spam]


async def test_other_label_changes_are_not_new_mail(google: FakeGoogle) -> None:
    mid = google.deliver(_mail(1))
    google.relabel(mid, added=("STARRED",), now=("INBOX", "STARRED"))  # starred inbox mail
    moved = google.deliver(_mail(2), labels=("SPAM",))
    google.relabel(moved, added=("INBOX",), now=("SPAM",))  # back in Spam since
    gmail = _mailbox(google)
    page = await gmail.list_new("1000", limit=100)
    await gmail.aclose()
    assert [r.message_id for r in page.refs] == [mid]  # listed once, for its arrival


async def test_a_full_page_stops_with_more_and_the_last_record_as_cursor(
    google: FakeGoogle,
) -> None:
    ids = [google.deliver(_mail(i)) for i in range(5)]
    gmail = _mailbox(google)
    first = await gmail.list_new("1000", limit=2)  # maxResults=2: one page, a token left
    assert [r.message_id for r in first.refs] == ids[:2]
    assert first.cursor == "1002" and first.more is True
    second = await gmail.list_new(first.cursor, limit=2)
    third = await gmail.list_new(second.cursor, limit=2)
    await gmail.aclose()
    assert [r.message_id for r in second.refs + third.refs] == ids[2:]
    assert third.more is False and third.cursor == "1005"


async def test_max_results_is_capped_at_500(google: FakeGoogle) -> None:
    ids = [google.deliver(_mail(i)) for i in range(3)]
    gmail = _mailbox(google)
    page = await gmail.list_new("1000", limit=600)
    await gmail.aclose()
    assert [r.message_id for r in page.refs] == ids
    assert google.requests[-1].url.params["maxResults"] == "500"


async def test_next_page_token_is_followed_and_repeats_are_dropped(google: FakeGoogle) -> None:
    first = google.deliver(_mail(1))
    google.history_id += 1  # the same message added to INBOX again: a second record
    google.history.append((google.history_id, first, ("INBOX",)))
    second = google.deliver(_mail(2))
    gmail = _mailbox(google)
    # Pages of 2 records: page 1 = [first, first] is one id, under the limit → page 2.
    page = await gmail.list_new("1000", limit=2)
    await gmail.aclose()
    assert [r.message_id for r in page.refs] == [first, second]
    tokens = [r.url.params.get("pageToken") for r in google.requests if "/history" in r.url.path]
    assert tokens == [None, "2"]
    starts = {r.url.params["startHistoryId"] for r in google.requests if "/history" in r.url.path}
    assert starts == {"1000"}  # the same query, only the token changes
    assert page.more is False and page.cursor == str(google.history_id)


async def test_no_cursor_lists_nothing_until_the_watch_sets_one(google: FakeGoogle) -> None:
    google.deliver(_mail(1))
    gmail = _mailbox(google)
    page = await gmail.list_new(None, limit=100)
    await gmail.aclose()
    assert page.refs == () and page.cursor is None and page.more is False
    assert google.calls["history"] == 0


async def test_a_history_position_too_old_is_named(google: FakeGoogle) -> None:
    google.oldest_history = 5000
    gmail = _mailbox(google)
    with pytest.raises(MailboxCursorExpired):
        await gmail.list_new("1000", limit=100)
    with pytest.raises(PermanentConnectorError, match="decimal"):
        await gmail.list_new("abc", limit=100)
    await gmail.aclose()


# ================================================================== fetching
async def test_fetch_decodes_base64url_without_padding(google: FakeGoogle) -> None:
    raw = _mail(1) + "\nArabic: مرحبا\n".encode()  # bytes that need '-' / '_' and padding
    message_id = google.deliver(raw)
    gmail = _mailbox(google)
    got = await gmail.fetch(MessageRef(message_id))
    await gmail.aclose()
    assert got.data == raw and got.size == len(raw)
    assert google.requests[-1].url.params["format"] == "raw"


async def test_a_message_over_the_cap_comes_back_as_its_size_only(google: FakeGoogle) -> None:
    message_id = google.deliver(_mail(1))
    google.size_override[message_id] = MAX_RAW_EMAIL_BYTES + 1
    gmail = _mailbox(google)
    got = await gmail.fetch(MessageRef(message_id))
    await gmail.aclose()
    assert got.data == b"" and got.size == MAX_RAW_EMAIL_BYTES + 1
    assert FETCH_RESPONSE_CAP > MAX_RAW_EMAIL_BYTES * 4 // 3  # room for the base64 of 70 MB


async def test_a_deleted_message_and_a_bad_id_are_permanent(google: FakeGoogle) -> None:
    gmail = _mailbox(google)
    with pytest.raises(PermanentConnectorError, match="no such message"):
        await gmail.fetch(MessageRef("18c0000000000999"))
    with pytest.raises(PermanentConnectorError, match="not a gmail message id"):
        await gmail.fetch(MessageRef("../watch"))
    await gmail.aclose()


# ================================================================== tokens
async def test_the_access_token_is_cached_until_60_s_before_expiry(google: FakeGoogle) -> None:
    clock = Clock()
    tokens = TokenCache(clock=clock)
    refresh = google.new_refresh_token()
    app = google.app(tokens)
    for _ in range(3):
        gmail = GmailMailbox(app, MAILBOX, refresh, TOPIC)  # one per activity, as the worker
        await gmail.list_new("1000", 10)
        await gmail.aclose()
    assert google.calls["token"] == 1
    clock.now += 3599 - 60 - 1  # still inside
    gmail = GmailMailbox(app, MAILBOX, refresh, TOPIC)
    await gmail.list_new("1000", 10)
    assert google.calls["token"] == 1
    clock.now += 2  # 59 s before expiry: renewed
    await gmail.list_new("1000", 10)
    await gmail.aclose()
    assert google.calls["token"] == 2


async def test_a_401_refreshes_once_then_retries(google: FakeGoogle) -> None:
    gmail = _mailbox(google)
    await gmail.list_new("1000", 10)
    google.access_tokens.clear()  # Google expired the token early
    page = await gmail.list_new("1000", 10)
    await gmail.aclose()
    assert page.refs == () and google.calls["token"] == 2


async def test_a_second_401_is_an_expired_authorization(google: FakeGoogle) -> None:
    gmail = _mailbox(google)
    google.fail("history", 401, 401)
    with pytest.raises(MailboxAuthExpired, match="reconnect"):
        await gmail.list_new("1000", 10)
    await gmail.aclose()
    assert google.calls["history"] == 2


async def test_invalid_grant_is_an_expired_authorization(google: FakeGoogle) -> None:
    gmail = _mailbox(google)
    google.revoke_all()  # revoked, or the 7-day Testing-status expiry
    with pytest.raises(MailboxAuthExpired) as caught:
        await gmail.list_new("1000", 10)
    await gmail.aclose()
    assert isinstance(caught.value, PermanentConnectorError)
    assert SECRET_IN_BODY not in str(caught.value)


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_token_endpoint_outages_are_transient(google: FakeGoogle, status: int) -> None:
    gmail = _mailbox(google)
    google.fail("token", status)
    with pytest.raises(TransientConnectorError):
        await gmail.list_new("1000", 10)
    await gmail.aclose()


# ================================================================== errors
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_rate_limits_and_5xx_are_transient(google: FakeGoogle, status: int) -> None:
    gmail = _mailbox(google)
    google.fail("history", status)
    with pytest.raises(TransientConnectorError) as caught:
        await gmail.list_new("1000", 10)
    await gmail.aclose()
    assert str(status) in str(caught.value)
    assert SECRET_IN_BODY not in str(caught.value)


@pytest.mark.parametrize("endpoint", ["history", "watch", "messages"])
async def test_403_is_permanent_and_never_repeats_the_body(
    google: FakeGoogle, endpoint: str
) -> None:
    message_id = google.deliver(_mail(1))
    gmail = _mailbox(google)
    google.fail(endpoint, 403)
    with pytest.raises(PermanentConnectorError) as caught:
        if endpoint == "history":
            await gmail.list_new("1000", 10)
        elif endpoint == "watch":
            await gmail.subscribe()
        else:
            await gmail.fetch(MessageRef(message_id))
    await gmail.aclose()
    assert not isinstance(caught.value, MailboxAuthExpired)
    assert "HTTP 403 insufficientPermissions" in str(caught.value)
    assert SECRET_IN_BODY not in str(caught.value)


async def test_a_403_rate_limit_is_transient(google: FakeGoogle) -> None:
    from tests import fake_google

    gmail = _mailbox(google)
    fake_google.REASONS[403] = "userRateLimitExceeded"
    try:
        google.fail("history", 403)
        with pytest.raises(TransientConnectorError, match="userRateLimitExceeded"):
            await gmail.list_new("1000", 10)
    finally:
        fake_google.REASONS[403] = "insufficientPermissions"
        await gmail.aclose()


async def test_stop_and_profile(google: FakeGoogle) -> None:
    google.account = "AR@Rimalcrest-Distribution.example.com"
    gmail = _mailbox(google)
    assert await gmail.email_address() == MAILBOX
    await gmail.stop()
    await gmail.aclose()
    assert google.calls["stop"] == 1


def test_the_app_comes_from_the_settings() -> None:
    assert gmail_app_from_settings(make_settings()) is None
    app = gmail_app_from_settings(
        make_settings(
            gmail_oauth_client_id="id.apps.googleusercontent.com",
            gmail_oauth_client_secret=SecretStr("s3cret"),
        )
    )
    assert app is not None and app.client_id == "id.apps.googleusercontent.com"
    assert "s3cret" not in repr(app)


def test_subscription_start_cursor_defaults_to_none() -> None:
    sub = Subscription("x", dt.datetime.now(dt.UTC))
    assert sub.start_cursor is None
