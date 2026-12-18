"""6.6d's HTTP surface without a database: "Forgot password?" answers one way for every
e-mail (existing, unknown, deactivated, SSO-only, over its limit, even a crash in the
background), the per-IP limit, the reset page's answers, the admin's "Send reset link", and
the platform mailbox's connect flow against a fake Google (who may, state, PKCE, scope,
address). The service itself runs against Postgres in tests/integration/test_password_reset.py.
"""

from __future__ import annotations

import base64
import datetime as dt
import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cashflow.api import platform_mailbox as mailbox_api
from cashflow.auth.passwords import WeakPasswordError
from cashflow.auth.reset import GENERIC_ANSWER, ResetInvalidError, ResetRefusedError, ResetView
from cashflow.connectors.mail.gmail import GMAIL_READONLY, GMAIL_SEND
from cashflow.db.enums import PlatformRole, Role
from cashflow.main import create_app
from cashflow.onboarding import platform_mailbox as pm
from cashflow.ratelimit import Decision, RateLimitedError, Rule
from tests.api.test_auth_routes import _NoRedisLimiter
from tests.conftest import make_settings
from tests.fake_google import FakeGoogle, google_claims

PUBLIC = "https://d111111abcdef8.cloudfront.net"
TENANT, USER = uuid.uuid4(), uuid.uuid4()
SENDER = "copilot.sender@gmail.example"


class FakeResets:
    """The service, recording what the routes ask; outcomes differ per e-mail on purpose."""

    OUTCOMES: ClassVar[dict[str, str]] = {
        "hana@harbor.example": "sent",
        "nobody@harbor.example": "unknown",
        "gone@harbor.example": "inactive",
        "sso@harbor.example": "sso_only",
        "busy@harbor.example": "rate_limited",
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.admin_outcome = "sent"

    async def request(self, tenant: str, email: str) -> str:
        self.calls.append(("request", tenant, email))
        if email == "crash@harbor.example":
            raise RuntimeError("the database is gone")
        return self.OUTCOMES.get(email, "unknown")

    async def request_platform(self, email: str) -> str:
        self.calls.append(("platform", email))
        return "unknown"

    async def inspect(self, token: str) -> ResetView:
        if token.startswith("bad"):
            raise ResetInvalidError("expired")
        return ResetView("hana@harbor.example", "Harborline")

    async def complete(self, token: str, password: str) -> None:
        if len(password) < 15:
            raise WeakPasswordError("a password needs at least 15 characters")
        if token.startswith("bad"):
            raise ResetInvalidError("used")
        self.calls.append(("complete", token))

    inspect_platform = inspect
    complete_platform = complete

    async def admin_send(self, tenant_id: uuid.UUID, user_id: uuid.UUID, admin: uuid.UUID) -> str:
        self.calls.append(("admin", str(tenant_id), str(user_id), str(admin)))
        if self.admin_outcome == "inactive":
            raise ResetRefusedError("user-inactive", "This person is deactivated")
        if self.admin_outcome == "limited":
            raise RateLimitedError(Decision(False, 3, 0, 1200, 3600))
        return self.admin_outcome


class RefusingLimiter(_NoRedisLimiter):
    """A10 is empty for one key prefix."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    async def enforce(self, key: str, rule: Rule) -> Decision | None:
        if key.startswith(self.prefix):
            raise RateLimitedError(Decision(False, rule.capacity, 0, 180, 3600))
        return None


def _app(**settings: Any) -> FastAPI:
    values = {
        "sso_flow_key": base64.b64encode(bytes(32)).decode(),
        "public_web_url": PUBLIC,
        "gmail_oauth_client_id": "id",
        "gmail_oauth_client_secret": "secret",
    } | settings
    app = create_app(make_settings(**values))
    app.state.rate_limiter = _NoRedisLimiter()
    app.state.sessionmaker = None  # nothing here may touch a database
    app.state.password_resets = FakeResets()
    return app


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield TestClient(_app(), base_url="https://testserver")


def _tenant(app: FastAPI, role: Role = Role.TENANT_ADMIN) -> dict[str, str]:
    token = app.state.token_issuer.issue_access_token(
        user_id=USER, tenant_id=TENANT, role=role, now=dt.datetime.now(dt.UTC)
    )
    return {"Authorization": f"Bearer {token}"}


def _staff(app: FastAPI, role: PlatformRole = PlatformRole.PLATFORM_ADMIN) -> dict[str, str]:
    token = app.state.token_issuer.issue_platform_token(
        platform_user_id=USER, role=role, now=dt.datetime.now(dt.UTC)
    )
    return {"Authorization": f"Bearer {token}"}


# ================================================================== "Forgot password?"
def test_every_email_gets_the_same_answer(client: TestClient) -> None:
    answers = set()
    for email in [*FakeResets.OUTCOMES, "crash@harbor.example"]:
        r = client.post("/api/v1/password-reset/request", json={"tenant": "harbor", "email": email})
        answers.add((r.status_code, r.text, r.headers.get("content-length")))
    assert answers == {(202, '{"message":"' + GENERIC_ANSWER + '"}', str(len(GENERIC_ANSWER) + 14))}
    fake: FakeResets = client.app.state.password_resets  # type: ignore[attr-defined]
    # The work ran, after the answer, for each of them (the crash only reached the log).
    assert [c[2] for c in fake.calls] == [*FakeResets.OUTCOMES, "crash@harbor.example"]


def test_the_platform_form_answers_the_same(client: TestClient) -> None:
    r = client.post("/api/v1/platform/password-reset/request", json={"email": "x@ops.example"})
    assert (r.status_code, r.json()) == (202, {"message": GENERIC_ANSWER})


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/v1/password-reset/request", {"tenant": "harbor", "email": "hana@harbor.example"}),
        ("/api/v1/platform/password-reset/request", {"email": "ops@ops.example"}),
    ],
)
def test_the_ip_limit_answers_429_before_any_work(path: str, body: dict[str, str]) -> None:
    app = _app()
    app.state.rate_limiter = RefusingLimiter("rl:reset-ip:")
    with nullcontext(
        TestClient(app, base_url="https://testserver")
    ) as c:  # no lifespan: no DB, no Redis
        r = c.post(path, json=body)
    assert r.status_code == 429 and r.headers["Retry-After"] == "180"
    assert app.state.password_resets.calls == []


@pytest.mark.parametrize("prefix", ["/api/v1/password-reset", "/api/v1/platform/password-reset"])
def test_the_reset_page_answers(client: TestClient, prefix: str) -> None:
    good, bad = "g" * 43, "bad" + "x" * 40
    r = client.post(f"{prefix}/inspect", json={"token": good})
    assert r.json() == {"email": "hana@harbor.example", "where": "Harborline"}
    r = client.post(f"{prefix}/inspect", json={"token": bad})
    assert (r.status_code, r.json()["type"].rsplit("/", 1)[-1]) == (410, "reset-invalid")
    r = client.post(f"{prefix}/complete", json={"token": good, "password": "short"})
    assert r.status_code == 422 and "15" in r.json()["detail"]
    r = client.post(f"{prefix}/complete", json={"token": bad, "password": "p" * 20})
    assert r.status_code == 410
    r = client.post(f"{prefix}/complete", json={"token": good, "password": "p" * 20})
    assert (r.status_code, r.json()) == (200, {"done": True})
    # Never signed in by a reset: no token, no cookie.
    assert "access_token" not in r.text and "set-cookie" not in r.headers


def test_a_too_short_token_is_refused_before_any_lookup(client: TestClient) -> None:
    assert client.post("/api/v1/password-reset/inspect", json={"token": "x"}).status_code == 422


# ================================================================== the admin's button
@pytest.mark.parametrize("role", [Role.VIEWER, Role.ANALYST, Role.CONTROLLER])
def test_only_a_tenant_admin_sends_a_reset_link(client: TestClient, role: Role) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    r = client.post(f"/api/v1/users/{uuid.uuid4()}/send-reset-link", headers=_tenant(app, role))
    assert r.status_code == 403


@pytest.mark.parametrize(
    ("outcome", "status", "body"),
    [
        ("sent", 200, {"mail_sent": True, "kind": "reset"}),
        ("sso_only", 200, {"mail_sent": True, "kind": "sso_only"}),
        ("not_sent", 200, {"mail_sent": False, "kind": "reset"}),
        ("sso_only_not_sent", 200, {"mail_sent": False, "kind": "sso_only"}),
        ("unknown", 404, None),
        ("inactive", 409, None),
        ("limited", 429, None),
    ],
)
def test_the_admin_button_says_what_happened(
    client: TestClient, outcome: str, status: int, body: dict[str, Any] | None
) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    app.state.password_resets.admin_outcome = outcome
    target = uuid.uuid4()
    r = client.post(f"/api/v1/users/{target}/send-reset-link", headers=_tenant(app))
    assert r.status_code == status, r.text
    if body is not None:
        assert r.json() == body
    assert "token" not in r.text  # the link never reaches the admin
    call = app.state.password_resets.calls[-1]
    assert call == ("admin", str(TENANT), str(target), str(USER))  # tenant from the token


# ================================================================== the platform mailbox
@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle(
        granted_scope=f"openid {pm.USERINFO_EMAIL} {GMAIL_SEND}",
        id_token_claims=google_claims(SENDER),
    )


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def save(*args: Any, **kwargs: Any) -> bool:
        calls.append(kwargs)
        return False

    monkeypatch.setattr(pm, "save_mailbox", save)
    return calls


def _mailbox_app(google: FakeGoogle, **settings: Any) -> FastAPI:
    values = {"gmail_oauth_client_id": "x", "gmail_oauth_client_secret": "y"} | settings
    app = _app(**values)
    app.state.gmail_app = google.app()
    return app


def _start(c: TestClient, app: FastAPI) -> str:
    r = c.post("/api/v1/platform/mailbox/start", headers=_staff(app))
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"]
    assert "__Secure-platform-mailbox-flow=" in cookie and "HttpOnly" in cookie
    assert "Path=/api/v1/platform/mailbox" in cookie and "SameSite=lax" in cookie
    url: str = r.json()["authorization_url"]
    return url


def test_support_staff_cannot_connect_the_sender(google: FakeGoogle) -> None:
    app = _mailbox_app(google)
    with nullcontext(
        TestClient(app, base_url="https://testserver")
    ) as c:  # no lifespan: no DB, no Redis
        r = c.post(
            "/api/v1/platform/mailbox/start", headers=_staff(app, PlatformRole.PLATFORM_SUPPORT)
        )
        assert r.status_code == 403
        assert c.post("/api/v1/platform/mailbox/start", headers=_tenant(app)).status_code == 401
        assert c.delete("/api/v1/platform/mailbox").status_code == 401


def test_the_sender_connects_with_send_only(google: FakeGoogle, saved: list[Any]) -> None:
    app = _mailbox_app(google)
    with nullcontext(
        TestClient(app, base_url="https://testserver", follow_redirects=False)
    ) as c:  # no lifespan: no DB, no Redis
        url = _start(c, app)
        query = parse_qs(urlsplit(url).query)
        assert query["scope"] == [f"openid email {GMAIL_SEND}"]
        assert query["redirect_uri"] == [f"{PUBLIC}/api/v1/platform/mailbox/callback"]
        code, state, _ = google.authorize(url)
        r = c.get("/api/v1/platform/mailbox/callback", params={"code": code, "state": state})
    assert r.status_code == 303
    assert r.headers["location"] == f"{PUBLIC}/platform?mailbox=connected&mailer=off"
    (call,) = saved
    assert call["address"] == SENDER and call["actor_id"] == USER
    assert GMAIL_SEND in call["scopes"] and GMAIL_READONLY not in call["scopes"]
    assert call["refresh_token"] in google.refresh_tokens


def test_a_wrong_state_is_refused_before_any_exchange(google: FakeGoogle, saved: list[Any]) -> None:
    app = _mailbox_app(google)
    with nullcontext(
        TestClient(app, base_url="https://testserver", follow_redirects=False)
    ) as c:  # no lifespan: no DB, no Redis
        code, _, _ = google.authorize(_start(c, app))
        r = c.get("/api/v1/platform/mailbox/callback", params={"code": code, "state": "x" * 20})
    assert r.headers["location"].endswith("/platform?mailbox=failed")
    assert google.calls["token"] == 0 and saved == []


def test_no_cookie_means_expired(google: FakeGoogle, saved: list[Any]) -> None:
    app = _mailbox_app(google)
    with nullcontext(
        TestClient(app, base_url="https://testserver", follow_redirects=False)
    ) as c:  # no lifespan: no DB, no Redis
        r = c.get("/api/v1/platform/mailbox/callback", params={"code": "c", "state": "s"})
    assert r.headers["location"].endswith("/platform?mailbox=expired") and saved == []


def test_a_read_scope_is_refused_and_not_stored(saved: list[Any]) -> None:
    google = FakeGoogle(
        granted_scope=f"openid {pm.USERINFO_EMAIL} {GMAIL_SEND} {GMAIL_READONLY}",
        id_token_claims=google_claims(SENDER),
    )
    app = _mailbox_app(google)
    with nullcontext(
        TestClient(app, base_url="https://testserver", follow_redirects=False)
    ) as c:  # no lifespan: no DB, no Redis
        code, state, _ = google.authorize(_start(c, app))
        r = c.get("/api/v1/platform/mailbox/callback", params={"code": code, "state": state})
    assert r.headers["location"].endswith("mailbox=refused&reason=scope") and saved == []


def test_an_unverified_address_is_refused(saved: list[Any]) -> None:
    google = FakeGoogle(
        granted_scope=f"openid {pm.USERINFO_EMAIL} {GMAIL_SEND}",
        id_token_claims=google_claims(SENDER, email_verified=False),
    )
    app = _mailbox_app(google)
    with nullcontext(
        TestClient(app, base_url="https://testserver", follow_redirects=False)
    ) as c:  # no lifespan: no DB, no Redis
        code, state, _ = google.authorize(_start(c, app))
        r = c.get("/api/v1/platform/mailbox/callback", params={"code": code, "state": state})
    assert r.headers["location"].endswith("reason=no_address") and saved == []


def test_the_gmail_mailer_setting_is_reported(google: FakeGoogle, saved: list[Any]) -> None:
    app = _mailbox_app(google, platform_mailer="gmail")
    with nullcontext(
        TestClient(app, base_url="https://testserver", follow_redirects=False)
    ) as c:  # no lifespan: no DB, no Redis
        code, state, _ = google.authorize(_start(c, app))
        r = c.get("/api/v1/platform/mailbox/callback", params={"code": code, "state": state})
    assert r.headers["location"].endswith("mailbox=connected&mailer=on")


def test_connecting_needs_the_google_client() -> None:
    app = _app(gmail_oauth_client_id=None, gmail_oauth_client_secret=None)
    with nullcontext(
        TestClient(app, base_url="https://testserver")
    ) as c:  # no lifespan: no DB, no Redis
        r = c.post("/api/v1/platform/mailbox/start", headers=_staff(app))
    assert r.status_code == 409


def test_the_redirect_uri_is_the_public_one() -> None:
    assert mailbox_api.redirect_uri(make_settings(public_web_url=PUBLIC + "/")) == (
        f"{PUBLIC}/api/v1/platform/mailbox/callback"
    )
