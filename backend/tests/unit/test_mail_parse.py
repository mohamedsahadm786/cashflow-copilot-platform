"""The RFC 5322 parser (phase 3.1a): what we keep of a raw email, and that a bad one never
breaks the workflow."""

from __future__ import annotations

import datetime as dt
from email.message import EmailMessage

from cashflow.mail.limits import MAX_BODY_TEXT_BYTES
from cashflow.mail.parse import html_to_text, parse_email

NOW = dt.datetime(2026, 11, 25, 9, 0, tzinfo=dt.UTC)


def _now() -> dt.datetime:
    return NOW


def _message(**headers: str) -> EmailMessage:
    msg = EmailMessage()
    defaults = {
        "Message-ID": "<m1@techmart.example.com>",
        "Date": "Mon, 09 Nov 2026 10:15:00 +0400",
        "From": '"Priya Nair" <Priya.Nair@TechMart-UAE.example.com>',
        "To": "ar@rimalcrest-distribution.example.com",
        "Subject": "Payment for INV-2026-0008",
    }
    for name, value in (defaults | headers).items():
        if value:
            msg[name] = value
    return msg


def test_a_plain_message() -> None:
    msg = _message()
    msg.set_content("Dear AR team,\nWe paid INV-2026-0008.\n")
    parsed = parse_email(msg.as_bytes(), now=_now)
    assert parsed.from_email == "priya.nair@techmart-uae.example.com"  # address only, lower
    assert parsed.subject == "Payment for INV-2026-0008"
    assert parsed.received_at == dt.datetime(2026, 11, 9, 6, 15, tzinfo=dt.UTC)  # in UTC
    assert parsed.message_id == "<m1@techmart.example.com>"
    assert parsed.thread_id == "<m1@techmart.example.com>"  # a first message is its thread
    assert parsed.body_text == "Dear AR team,\nWe paid INV-2026-0008."
    assert parsed.attachments == ()
    assert not parsed.body_truncated


def test_arabic_utf8_subject_and_body() -> None:
    msg = _message(Subject="تأكيد دفع - الفاتورة INV-2026-0066")
    msg.set_content("السادة فريق الحسابات المدينة المحترمين،\nتم تحويل مبلغ 170,570.00 درهم.")
    raw = msg.as_bytes()
    assert b"=?utf-8?" in raw  # the subject travels as an RFC 2047 encoded word
    parsed = parse_email(raw, now=_now)
    assert parsed.subject == "تأكيد دفع - الفاتورة INV-2026-0066"
    assert "تم تحويل مبلغ 170,570.00 درهم." in parsed.body_text


def test_an_html_only_message_becomes_text() -> None:
    msg = _message()
    msg.set_content(
        "<html><head><style>p{color:red}</style><title>x</title></head><body>"
        "<p>Dear team,</p><p>Please find   <b>INV-2026-0042</b> attached.</p>"
        "<script>alert('hi')</script><div>Thanks &amp; regards</div></body></html>",
        subtype="html",
    )
    parsed = parse_email(msg.as_bytes(), now=_now)
    assert (
        parsed.body_text == "Dear team,\n\nPlease find INV-2026-0042 attached.\n\nThanks & regards"
    )
    assert "alert" not in parsed.body_text and "color" not in parsed.body_text


def test_plain_text_wins_over_html() -> None:
    msg = _message()
    msg.set_content("the plain version")
    msg.add_alternative("<p>the html version</p>", subtype="html")
    assert parse_email(msg.as_bytes(), now=_now).body_text == "the plain version"


def test_attachments_are_listed_never_opened() -> None:
    msg = _message()
    msg.set_content("Remittance advice attached.")
    msg.add_attachment(
        b"%PDF-1.7 fake", maintype="application", subtype="pdf", filename="remittance.pdf"
    )
    msg.add_attachment(
        b"MZ\x90\x00 not run",
        maintype="application",
        subtype="octet-stream",
        filename="invoice.exe",
    )
    parsed = parse_email(msg.as_bytes(), now=_now)
    assert parsed.body_text == "Remittance advice attached."
    assert [a.as_json() for a in parsed.attachments] == [
        {"filename": "remittance.pdf", "content_type": "application/pdf", "size": 13},
        {"filename": "invoice.exe", "content_type": "application/octet-stream", "size": 12},
    ]


def test_a_missing_or_unreadable_date_means_now() -> None:
    msg = _message(Date="")
    msg.set_content("x")
    assert parse_email(msg.as_bytes(), now=_now).received_at == NOW
    broken = b"From: a@b.com\r\nDate: the day after tomorrow\r\nSubject: s\r\n\r\nbody\r\n"
    assert parse_email(broken, now=_now).received_at == NOW


def test_a_date_without_a_zone_is_utc() -> None:
    raw = b"From: a@b.com\r\nDate: Mon, 09 Nov 2026 10:15:00 -0000\r\n\r\nbody\r\n"
    assert parse_email(raw, now=_now).received_at == dt.datetime(2026, 11, 9, 10, 15, tzinfo=dt.UTC)


def test_a_date_in_the_future_is_never_trusted() -> None:
    """3.10: the sender writes the Date header; a future one is clamped to the read time, so
    a dispute can't open "after today" (and then never resolve)."""
    later = (NOW + dt.timedelta(days=1)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    raw = f"From: a@b.com\r\nDate: {later}\r\n\r\nbody\r\n".encode()
    assert parse_email(raw, now=_now).received_at == NOW
    earlier = (NOW - dt.timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    raw = f"From: a@b.com\r\nDate: {earlier}\r\n\r\nbody\r\n".encode()
    assert parse_email(raw, now=_now).received_at == NOW - dt.timedelta(hours=2)


def test_a_reply_belongs_to_the_first_message_of_its_thread() -> None:
    msg = _message(
        **{
            "Message-ID": "<m3@x.com>",
            "In-Reply-To": "<m2@x.com>",
            "References": "<m1@x.com> <m2@x.com>",
        }
    )
    msg.set_content("re")
    assert parse_email(msg.as_bytes(), now=_now).thread_id == "<m1@x.com>"


def test_the_body_is_cut_at_100_kb_on_a_character_boundary() -> None:
    msg = _message()
    msg.set_content("د" * 60_000)  # 2 bytes each in UTF-8: 120,000 bytes
    parsed = parse_email(msg.as_bytes(), now=_now)
    assert parsed.body_truncated
    assert len(parsed.body_text.encode("utf-8")) == MAX_BODY_TEXT_BYTES
    assert set(parsed.body_text) == {"د"}  # no half character at the end


def test_a_broken_message_never_raises() -> None:
    raw = (
        b"From: not an address\r\nSubject: =?bogus-charset?q?x?=\r\n"
        b"Content-Type: text/plain; charset=x-unknown-charset\r\n\r\nhello\x00 world\r\n"
    )
    parsed = parse_email(raw, now=_now)
    assert parsed.from_email is None
    assert parsed.received_at == NOW
    assert parsed.body_text == "hello world"  # NUL removed (Postgres text can't hold it)
    assert parse_email(b"", now=_now).body_text == ""


def test_html_to_text_keeps_one_empty_line_at_most() -> None:
    assert html_to_text("<p>a</p><p></p><p></p><p>b</p>") == "a\n\nb"
