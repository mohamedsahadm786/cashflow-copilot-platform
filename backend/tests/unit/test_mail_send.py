"""Sending (phase 3.7): the fake mailbox writes one `.eml` per idempotency key and sends a
key once. Gmail (6.6, `users.messages.send` through a fake Google): only with the gmail.send
consent, once per key even when the answer is lost or Google rewrites our Message-ID."""

from __future__ import annotations

import datetime as dt
import email
from email import policy
from pathlib import Path

import pytest

from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.connectors.mail.base import MailboxSendNotAllowed, OutboundEmail
from cashflow.connectors.mail.fake import FakeMailbox
from cashflow.connectors.mail.gmail import GmailApp, GmailMailbox
from tests.fake_google import MAILBOX, SECRET_IN_BODY, TOPIC, FakeGoogle

KEY = "0193a000-0000-7000-8000-00000000a001"
MAIL = OutboundEmail(KEY, "ap@alnoor.example.com", "Credit note CN-1", "مرحبا\nAED 24,085.00")


async def test_the_fake_sends_one_file_per_key(tmp_path: Path) -> None:
    box = FakeMailbox("ar@rimalcrest.example.com", sent_dir=tmp_path)
    first = await box.send(MAIL)
    again = await box.send(MAIL)  # a retry: nothing new
    assert first.created and not again.created
    assert first.provider_message_id == again.provider_message_id
    [path] = tmp_path.iterdir()
    assert path.name == f"{KEY}.eml"
    msg = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    assert msg["To"] == "ap@alnoor.example.com" and msg["From"] == "ar@rimalcrest.example.com"
    assert "مرحبا" in msg.get_content()


async def test_the_fake_refuses_without_a_folder_or_with_an_odd_key(tmp_path: Path) -> None:
    with pytest.raises(PermanentConnectorError):
        await FakeMailbox("ar@x.example.com").send(MAIL)
    bad = OutboundEmail("../escape", MAIL.to, MAIL.subject, MAIL.body)
    with pytest.raises(PermanentConnectorError):
        await FakeMailbox("ar@x.example.com", sent_dir=tmp_path).send(bad)
    assert list(tmp_path.iterdir()) == []


async def test_gmail_refuses_to_send_until_it_has_the_send_scope() -> None:
    box = GmailMailbox(GmailApp("id", "secret"), "ar@x.example.com", "refresh", None)
    try:
        with pytest.raises(MailboxSendNotAllowed, match=r"without the gmail\.send scope"):
            await box.send(MAIL)
    finally:
        await box.aclose()


# ------------------------------------------------------------------ real sending (6.6)
@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


def _box(google: FakeGoogle, *, can_send: bool = True) -> GmailMailbox:
    return GmailMailbox(
        google.app(),
        MAILBOX,
        google.new_refresh_token(),
        TOPIC,
        can_send=can_send,
        clock=lambda: dt.datetime(2026, 11, 10, 9, 0, tzinfo=dt.UTC),
    )


async def test_gmail_sends_one_message_with_our_message_id(google: FakeGoogle) -> None:
    box = _box(google)
    try:
        sent = await box.send(MAIL)
    finally:
        await box.aclose()
    assert sent.created
    [(gid, raw)] = google.sent.items()
    assert sent.provider_message_id == gid
    msg = email.message_from_bytes(raw, policy=policy.default)
    assert msg["Message-ID"] == f"<{KEY}@rimalcrest-distribution.example.com>"
    assert (msg["From"], msg["To"], msg["Subject"]) == (MAILBOX, MAIL.to, MAIL.subject)
    assert "مرحبا" in msg.get_content() and "AED 24,085.00" in msg.get_content()


@pytest.mark.parametrize("rewritten", [False, True])
async def test_a_retry_never_sends_twice(google: FakeGoogle, rewritten: bool) -> None:
    """The answer to the first send is lost (the activity retries): the retry finds the
    message by our Message-ID, also when Google replaced it (X-Google-Original-Message-ID)."""
    google.rewrite_message_id = rewritten
    box = _box(google)
    try:
        first = await box.send(MAIL)
        again = await box.send(MAIL)
    finally:
        await box.aclose()
    assert first.created and not again.created
    assert again.provider_message_id == first.provider_message_id
    assert len(google.sent) == 1


async def test_another_key_to_the_same_address_is_a_new_message(google: FakeGoogle) -> None:
    box = _box(google)
    try:
        await box.send(MAIL)
        other = await box.send(
            OutboundEmail("0193a000-0000-7000-8000-00000000a002", MAIL.to, "Re", "x")
        )
    finally:
        await box.aclose()
    assert other.created and len(google.sent) == 2


async def test_a_consent_without_send_is_refused_by_google_too(google: FakeGoogle) -> None:
    """Stored scopes said send, Google says no (revoked in the account): not dropped, a task."""
    google.fail("messages", 403)  # the first call (the lookup) is refused for scope
    box = _box(google)
    try:
        with pytest.raises(MailboxSendNotAllowed, match=r"gmail\.send"):
            await box.send(MAIL)
    finally:
        await box.aclose()
    assert google.sent == {}


async def test_google_down_is_transient_and_quotes_no_body(google: FakeGoogle) -> None:
    google.fail("messages", 503)  # the lookup before the send: Google is down
    box = _box(google)
    try:
        with pytest.raises(TransientConnectorError) as caught:
            await box.send(MAIL)
    finally:
        await box.aclose()
    assert SECRET_IN_BODY not in str(caught.value) and google.sent == {}


async def test_an_odd_key_is_refused_before_any_call(google: FakeGoogle) -> None:
    box = _box(google)
    try:
        with pytest.raises(PermanentConnectorError):
            await box.send(OutboundEmail("../x", MAIL.to, MAIL.subject, MAIL.body))
    finally:
        await box.aclose()
    assert google.calls["messages"] == 0
