"""Sending (phase 3.7): the fake mailbox writes one `.eml` per idempotency key and sends a
key once; a Gmail connection refuses with a clear "needs gmail.send (M4)" error."""

from __future__ import annotations

import email
from email import policy
from pathlib import Path

import pytest

from cashflow.connectors.base import PermanentConnectorError
from cashflow.connectors.mail.base import MailboxSendNotAllowed, OutboundEmail
from cashflow.connectors.mail.fake import FakeMailbox
from cashflow.connectors.mail.gmail import GmailApp, GmailMailbox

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
        with pytest.raises(MailboxSendNotAllowed, match=r"gmail\.send scope \(M4\)"):
            await box.send(MAIL)
    finally:
        await box.aclose()
