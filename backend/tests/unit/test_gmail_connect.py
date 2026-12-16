"""`make gmail-connect` up to the database (phase 3.1b): the real loopback listener on
127.0.0.1, a fake browser, a fake Google. The database step is in
tests/integration/test_gmail.py."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
import pytest

from cashflow.connectors.mail.gmail import GMAIL_READONLY, GMAIL_SEND
from cashflow.connectors.mail.gmail_connect import (
    AUTH_URL,
    ConnectError,
    authorize,
    clean_mailbox,
    clean_topic,
    verify_and_watch,
)
from tests.fake_google import MAILBOX, TOPIC, FakeGoogle

Answer = Callable[[str, str], dict[str, str]]  # (code, state) → the callback's query


class Browser:
    """Plays the person: opens the URL, consents at the fake Google, follows the redirect
    to our listener (as a real browser would, over a real socket)."""

    def __init__(self, google: FakeGoogle, answer: Answer | None = None) -> None:
        self.google, self.answer = google, answer
        self.urls: list[str] = []
        self.pages: list[int] = []
        self._tasks: set[asyncio.Task[None]] = set()

    def __call__(self, url: str) -> None:
        self.urls.append(url)
        task = asyncio.get_running_loop().create_task(self._go(url))
        self._tasks.add(task)

    async def _go(self, url: str) -> None:
        code, state, redirect = self.google.authorize(url)
        query = self.answer(code, state) if self.answer else {"code": code, "state": state}
        async with httpx2.AsyncClient() as http:
            favicon = await http.get(f"{redirect}/favicon.ico")  # not the callback: ignored
            self.pages.append(favicon.status_code)
            response = await http.get(f"{redirect}/?{urlencode(query)}")
            self.pages.append(response.status_code)

    async def done(self) -> None:
        await asyncio.gather(*self._tasks)


async def test_the_consent_url_asks_for_read_and_send_offline_access(google: FakeGoogle) -> None:
    browser = Browser(google)
    grant = await authorize(google.app(), MAILBOX, open_browser=browser, timeout_s=10)
    (url,) = browser.urls
    assert url.startswith(AUTH_URL + "?")
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    # 6.6: read + send, nothing more (send is what approved replies need; no modify / full).
    assert q["scope"] == f"{GMAIL_READONLY} {GMAIL_SEND}"
    assert (q["access_type"], q["prompt"], q["login_hint"]) == ("offline", "consent", MAILBOX)
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
    assert len(q["state"]) == 43 and q["response_type"] == "code"
    redirect = urlsplit(q["redirect_uri"])
    assert (redirect.scheme, redirect.hostname) == ("http", "127.0.0.1") and redirect.port
    assert grant.refresh_token in google.refresh_tokens
    await browser.done()
    assert browser.pages == [404, 200]
    with pytest.raises(httpx2.TransportError):  # one callback only: the listener is closed
        async with httpx2.AsyncClient() as http:
            await http.get(q["redirect_uri"] + "/?code=again", timeout=2)


async def test_a_state_mismatch_is_refused_before_any_exchange(google: FakeGoogle) -> None:
    browser = Browser(google, lambda code, _state: {"code": code, "state": "forged"})
    with pytest.raises(ConnectError, match="state"):
        await authorize(google.app(), MAILBOX, open_browser=browser, timeout_s=10)
    await browser.done()
    assert google.calls["token"] == 0


async def test_a_refused_consent_is_reported(google: FakeGoogle) -> None:
    browser = Browser(google, lambda _c, state: {"error": "access_denied", "state": state})
    with pytest.raises(ConnectError, match="access_denied"):
        await authorize(google.app(), MAILBOX, open_browser=browser, timeout_s=10)


@pytest.mark.parametrize(
    "extra",
    [
        "https://www.googleapis.com/auth/gmail.modify",
        "https://mail.google.com/",
        "https://www.googleapis.com/auth/gmail.compose",
    ],
)
async def test_more_than_read_and_send_is_refused(google: FakeGoogle, extra: str) -> None:
    google.granted_scope = f"{GMAIL_READONLY} {GMAIL_SEND} {extra}"
    with pytest.raises(ConnectError, match=r"not gmail\.readonly \(\+ gmail\.send\)"):
        await authorize(google.app(), MAILBOX, open_browser=Browser(google), timeout_s=10)


@pytest.mark.parametrize("granted", ["openid email", GMAIL_SEND])
async def test_no_read_scope_is_refused(google: FakeGoogle, granted: str) -> None:
    google.granted_scope = granted  # send alone can't read the inbox: refused too
    with pytest.raises(ConnectError, match=r"not gmail\.readonly \(\+ gmail\.send\)"):
        await authorize(google.app(), MAILBOX, open_browser=Browser(google), timeout_s=10)


@pytest.mark.parametrize(
    ("granted", "can_send"),
    [(f"{GMAIL_READONLY} {GMAIL_SEND}", True), (GMAIL_READONLY, False)],
)
async def test_read_with_or_without_send_is_kept_as_granted(
    google: FakeGoogle, granted: str, can_send: bool
) -> None:
    google.granted_scope = granted  # the person may untick "send" on Google's screen
    grant = await authorize(google.app(), MAILBOX, open_browser=Browser(google), timeout_s=10)
    assert grant.scopes == frozenset(granted.split()) and grant.can_send is can_send


async def test_no_callback_times_out(google: FakeGoogle) -> None:
    with pytest.raises(ConnectError, match="no answer"):
        await authorize(google.app(), MAILBOX, open_browser=lambda _url: None, timeout_s=0.2)


async def test_the_wrong_account_is_refused_and_nothing_is_watched(google: FakeGoogle) -> None:
    google.account = "someone.else@gmail.com"
    app = google.app()
    grant = await authorize(app, MAILBOX, open_browser=Browser(google), timeout_s=10)
    with pytest.raises(ConnectError, match=r"signed in as someone.else@gmail.com") as caught:
        await verify_and_watch(app, MAILBOX, TOPIC, grant)
    assert grant.refresh_token not in str(caught.value)
    assert google.calls["watch"] == 0


async def test_the_right_account_is_watched_with_the_granted_token(google: FakeGoogle) -> None:
    google.deliver(b"Subject: old\r\n\r\nalready in the inbox")
    app = google.app()
    grant = await authorize(app, MAILBOX, open_browser=Browser(google), timeout_s=10)
    sub = await verify_and_watch(app, MAILBOX, TOPIC, grant)
    assert sub.start_cursor == str(google.history_id)  # after the old message
    assert google.calls["token"] == 1  # the access token from the exchange was reused


def test_inputs_are_checked() -> None:
    assert clean_mailbox("  AR@Rimalcrest.Example ") == "ar@rimalcrest.example"
    assert clean_topic(TOPIC) == TOPIC
    with pytest.raises(ConnectError):
        clean_mailbox("not-a-mailbox")
    with pytest.raises(ConnectError, match="projects/"):
        clean_topic("gmail-push")


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()
