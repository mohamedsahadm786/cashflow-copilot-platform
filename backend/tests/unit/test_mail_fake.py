"""The corpus fake mailbox (phase 3.1a): date order, the cursor, paging, real RFC 5322
messages, and only the two connector errors."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from cashflow.connectors.base import PermanentConnectorError
from cashflow.connectors.mail.base import MessageRef
from cashflow.connectors.mail.fake import FakeMailbox, corpus_emails
from cashflow.mail.parse import parse_email

MAILBOX = "AR@rimalcrest-distribution.example.com"
NOW = dt.datetime(2026, 11, 25, 9, 0, tzinfo=dt.UTC)


def _box(corpus: Path | None = None) -> FakeMailbox:
    if corpus is None:
        return FakeMailbox(MAILBOX, clock=lambda: NOW)
    return FakeMailbox(MAILBOX, corpus=corpus, clock=lambda: NOW)


async def test_all_110_corpus_emails_oldest_first() -> None:
    box = _box()
    page = await box.list_new(None, 200)
    assert len(page.refs) == 110 and page.cursor == "110" and not page.more
    dates = []
    for ref in page.refs:
        parsed = parse_email((await box.fetch(ref)).data)
        assert parsed.from_email and parsed.subject and parsed.body_text
        dates.append(parsed.received_at)
    assert dates == sorted(dates)
    arabic = sum(any("؀" <= ch <= "ۿ" for ch in d["subject"]) for d in corpus_emails())
    assert arabic >= 15  # the Arabic / bilingual mails are in there
    files = {int(e["id"]) // 100 for e in corpus_emails()}
    assert files == {0, 1, 2}  # emails.json (1-50), emails_ar.json (101-), emails_extra (201-)


async def test_pages_follow_the_cursor() -> None:
    box = _box()
    first = await box.list_new(None, 50)
    second = await box.list_new(first.cursor, 50)
    third = await box.list_new(second.cursor, 50)
    assert (first.cursor, first.more) == ("50", True)
    assert (second.cursor, second.more) == ("100", True)
    assert (third.cursor, third.more, len(third.refs)) == ("110", False, 10)
    ids = [r.message_id for p in (first, second, third) for r in p.refs]
    assert len(set(ids)) == 110
    empty = await box.list_new("110", 30)  # nothing new: the cursor stays
    assert (empty.refs, empty.cursor, empty.more) == ((), "110", False)


async def test_a_bad_cursor_or_message_is_a_permanent_error() -> None:
    box = _box()
    with pytest.raises(PermanentConnectorError):
        await box.list_new("abc", 10)
    with pytest.raises(PermanentConnectorError):
        await box.list_new(None, 0)
    with pytest.raises(PermanentConnectorError):
        await box.fetch(MessageRef("fake-9999"))


async def test_a_watch_lasts_7_days() -> None:
    box = _box()
    sub = await box.subscribe()
    assert sub.external_id == "fake-watch:ar@rimalcrest-distribution.example.com"
    assert sub.expires_at == NOW + dt.timedelta(days=7)
    assert (await box.renew(sub)).expires_at == NOW + dt.timedelta(days=7)


async def test_a_reply_points_at_the_previous_message_of_its_thread(tmp_path: Path) -> None:
    (tmp_path / "emails").mkdir()
    base = {"to": "ar@x.com", "body": "b", "customer_code": "c", "category": "query"}
    emails = [
        base
        | {
            "id": 2,
            "from": "b@y.com",
            "subject": "Re: q",
            "thread_id": "t1",
            "date": "2026-11-02T09:00:00+04:00",
        },
        base
        | {
            "id": 1,
            "from": "a@y.com",
            "subject": "q",
            "thread_id": "t1",
            "date": "2026-11-01T09:00:00+04:00",
        },
    ]
    (tmp_path / "emails" / "emails.json").write_text(json.dumps(emails), encoding="utf-8")
    for name in ("emails_ar.json", "emails_extra.json"):
        (tmp_path / "emails" / name).write_text("[]", encoding="utf-8")
    box = _box(tmp_path)
    page = await box.list_new(None, 10)
    assert [r.message_id for r in page.refs] == ["fake-0001", "fake-0002"]  # by date
    raw = (await box.fetch(page.refs[1])).data
    assert b"In-Reply-To: <corpus-1@y.com>" in raw
    assert parse_email(raw).thread_id == "<corpus-1@y.com>"
