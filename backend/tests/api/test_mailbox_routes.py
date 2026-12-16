"""Connect Gmail from the app (6.6): the web OAuth flow's HTTP surface without a database. A
fake Google (tests/fake_google.py) plays the consent; the one database write
(`save_connection`, covered against Postgres in tests/integration/test_gmail.py) and the
Temporal schedules are replaced by recorders here."""

from __future__ import annotations

import base64
import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cashflow.api import mailbox
from cashflow.connectors.mail.gmail import GMAIL_READONLY, GMAIL_SEND
from cashflow.connectors.mail.gmail_connect import Connected
from cashflow.db.enums import Role
from cashflow.main import create_app
from tests.api.test_auth_routes import _NoRedisLimiter
from tests.conftest import make_settings
from tests.fake_google import MAILBOX, TOPIC, FakeGoogle

PUBLIC = "https://d111111abcdef8.cloudfront.net"
CALLBACK = f"{PUBLIC}/api/v1/connections/gmail/callback"
TENANT, USER = uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle(granted_scope=f"{GMAIL_READONLY} {GMAIL_SEND}")


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def save(*args: Any, **kwargs: Any) -> Connected:
        calls.append({"args": args, **kwargs})
        return Connected(uuid.uuid4(), False, "1000")

    async def schedules(*_: Any) -> bool:
        calls.append({"schedules": True})
        return True

    monkeypatch.setattr(mailbox, "save_connection", save)
    monkeypatch.setattr(mailbox, "update_schedules", schedules)
    return calls


def _app(google: FakeGoogle | None, **settings: Any) -> FastAPI:
    values = {
        "sso_flow_key": base64.b64encode(bytes(32)).decode(),
        "public_web_url": PUBLIC,
        "gmail_oauth_client_id": "id",
        "gmail_oauth_client_secret": "secret",
    } | settings
    app = create_app(make_settings(**values))
    app.state.rate_limiter = _NoRedisLimiter()
    app.state.sessionmaker = None  # the recorders above never touch it
    app.state.gmail_app = google.app() if google else None
    return app


@pytest.fixture
def client(google: FakeGoogle) -> Iterator[TestClient]:
    yield TestClient(_app(google), base_url="https://testserver", follow_redirects=False)


def _auth(client: TestClient, role: Role = Role.TENANT_ADMIN) -> dict[str, str]:
    app: FastAPI = client.app  # type: ignore[assignment]
    token = app.state.token_issuer.issue_access_token(
        user_id=USER, tenant_id=TENANT, role=role, now=dt.datetime.now(dt.UTC)
    )
    return {"Authorization": f"Bearer {token}"}


def _start(client: TestClient, **body: Any) -> Any:
    return client.post(
        "/api/v1/connections/gmail/start",
        json={"mailbox": MAILBOX, "topic": TOPIC} | body,
        headers=_auth(client),
    )


def test_start_needs_a_tenant_admin(client: TestClient) -> None:
    r = client.post("/api/v1/connections/gmail/start", json={"mailbox": MAILBOX, "topic": TOPIC})
    assert r.status_code == 401
    for role in (Role.ANALYST, Role.CONTROLLER, Role.VIEWER):
        r = client.post(
            "/api/v1/connections/gmail/start",
            json={"mailbox": MAILBOX, "topic": TOPIC},
            headers=_auth(client, role),
        )
        assert r.status_code == 403, role


def test_start_sends_the_admin_to_google_with_the_web_callback(client: TestClient) -> None:
    r = _start(client)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.json()["authorization_url"]).query).items()}
    assert q["redirect_uri"] == CALLBACK
    assert q["scope"] == f"{GMAIL_READONLY} {GMAIL_SEND}"
    assert (q["access_type"], q["prompt"], q["login_hint"]) == ("offline", "consent", MAILBOX)
    assert q["code_challenge_method"] == "S256"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("__Secure-gmail-flow=")
    for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/api/v1/connections/gmail"):
        assert part.lower() in cookie.lower(), part
    assert q["state"] not in cookie  # sealed: the browser can't read it


def test_start_refuses_a_bad_mailbox_or_topic_and_an_unconfigured_app(google: FakeGoogle) -> None:
    client = TestClient(_app(google), base_url="https://testserver")
    assert _start(client, mailbox="not an address").status_code == 422
    assert _start(client, topic="my-topic").status_code == 422
    assert _start(client, topic=None).status_code == 422  # no default topic configured
    with_default = TestClient(_app(google, gmail_pubsub_topic=TOPIC), base_url="https://testserver")
    assert _start(with_default, topic=None).status_code == 200
    off = TestClient(_app(None, gmail_oauth_client_id=None), base_url="https://testserver")
    assert _start(off).status_code == 409


def _consent(client: TestClient, google: FakeGoogle) -> tuple[str, str]:
    code, state, redirect = google.authorize(_start(client).json()["authorization_url"])
    assert redirect == CALLBACK
    return code, state


def _back(r: Any) -> dict[str, str]:
    assert r.status_code == 303
    target = urlsplit(r.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == f"{PUBLIC}/settings"
    return {k: v[0] for k, v in parse_qs(target.query).items()}


def test_the_callback_connects_the_mailbox_as_the_admin(
    client: TestClient, google: FakeGoogle, saved: list[dict[str, Any]]
) -> None:
    code, state = _consent(client, google)
    r = client.get(mailbox.CALLBACK_PATH, params={"code": code, "state": state})
    assert _back(r) == {"gmail": "connected", "send": "yes", "schedules": "ok"}
    save, schedules = saved
    args = save["args"]
    assert (args[2], args[3], args[4]) == (TENANT, MAILBOX, TOPIC)
    assert args[5] in google.refresh_tokens  # the refresh token, sealed by save_connection
    assert save["scopes"] == frozenset({GMAIL_READONLY, GMAIL_SEND}) and save["actor_id"] == USER
    assert schedules == {"schedules": True}
    assert google.watches and google.watches[0]["topicName"] == TOPIC
    # The flow cookie is cleared, and a replay of the same answer finds no flow.
    again = client.get(mailbox.CALLBACK_PATH, params={"code": code, "state": state})
    assert _back(again)["gmail"] == "expired"


def test_the_callback_refuses_what_isnt_this_sign_in(
    client: TestClient, google: FakeGoogle, saved: list[dict[str, Any]]
) -> None:
    code, _state = _consent(client, google)
    r = client.get(mailbox.CALLBACK_PATH, params={"code": code, "state": "forged"})
    assert _back(r)["gmail"] == "failed"
    assert google.calls["token"] == 0 and saved == []


def test_no_flow_cookie_means_expired(google: FakeGoogle, saved: list[dict[str, Any]]) -> None:
    stranger = TestClient(_app(google), base_url="https://testserver", follow_redirects=False)
    r = stranger.get(mailbox.CALLBACK_PATH, params={"code": "4/x", "state": "y"})
    assert _back(r)["gmail"] == "expired" and saved == []


def test_a_refusal_at_google_is_cancelled(
    client: TestClient, google: FakeGoogle, saved: list[dict[str, Any]]
) -> None:
    _consent(client, google)
    r = client.get(mailbox.CALLBACK_PATH, params={"error": "access_denied", "state": "s"})
    assert _back(r)["gmail"] == "cancelled" and saved == []


def test_the_wrong_google_account_stores_nothing(
    client: TestClient, google: FakeGoogle, saved: list[dict[str, Any]]
) -> None:
    google.account = "someone.else@gmail.com"
    code, state = _consent(client, google)
    r = client.get(mailbox.CALLBACK_PATH, params={"code": code, "state": state})
    assert _back(r) == {"gmail": "refused", "reason": "wrong_account"}
    assert saved == [] and google.watches == []


def test_read_only_consent_connects_without_sending(
    client: TestClient, google: FakeGoogle, saved: list[dict[str, Any]]
) -> None:
    google.granted_scope = GMAIL_READONLY  # the person unticked "send"
    code, state = _consent(client, google)
    r = client.get(mailbox.CALLBACK_PATH, params={"code": code, "state": state})
    assert _back(r)["send"] == "no"
    assert saved[0]["scopes"] == frozenset({GMAIL_READONLY})
