"""Staff MFA's HTTP surface without a database (P3-22a, ADR-045): the MFA pending token opens
nothing but the MFA steps, a session token is not a pending token, and each service answer
maps to one problem (wrong code 401, lock 429 + Retry-After, wrong state 409). The service
itself runs against Postgres in tests/integration/test_staff_mfa.py."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cashflow.db.enums import PlatformRole
from cashflow.main import create_app
from cashflow.platform.mfa import Enrolment, MfaLockedError, MfaStateError, WrongCodeError
from cashflow.platform.service import PlatformTokens
from tests.api.test_auth_routes import _NoRedisLimiter
from tests.conftest import make_settings

STAFF = uuid.uuid4()


class _FakeMfa:
    """Answers by the code sent: "111111" passes, "999999" locks, "000000" is a state
    error, anything else is wrong."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, uuid.UUID]] = []

    async def _answer(self, what: str, user_id: uuid.UUID, code: str) -> PlatformTokens:
        self.calls.append((what, user_id))
        if code == "999999":
            raise MfaLockedError(900)
        if code == "000000":
            raise MfaStateError("mfa-state", "Sign in again")
        if code != "111111":
            raise WrongCodeError
        return PlatformTokens("access", "refresh", 900)

    async def start_enrolment(self, user_id: uuid.UUID) -> Enrolment:
        self.calls.append(("start", user_id))
        return Enrolment("A" * 32, "otpauth://totp/x", ["ABCDE-FGHJK"] * 10)

    async def confirm_enrolment(self, user_id: uuid.UUID, code: str, ip: str | None) -> object:
        return await self._answer("confirm", user_id, code)

    async def verify(self, user_id: uuid.UUID, code: str, ip: str | None) -> object:
        return await self._answer("verify", user_id, code)

    async def recover(self, user_id: uuid.UUID, code: str, ip: str | None) -> object:
        return await self._answer("recover", user_id, code)


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(make_settings())
    app.state.rate_limiter = _NoRedisLimiter()
    app.state.sessionmaker = None  # nothing here may touch a database
    app.state.platform_mfa = _FakeMfa()
    yield TestClient(app, base_url="https://testserver")


def _pending(app: FastAPI, user_id: uuid.UUID = STAFF) -> str:
    token: str = app.state.token_issuer.issue_mfa_token(
        platform_user_id=user_id, now=dt.datetime.now(dt.UTC)
    )
    return token


def test_the_pending_token_opens_no_endpoint(client: TestClient) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    headers = {"Authorization": f"Bearer {_pending(app)}"}
    for path in (
        "/api/v1/platform/me",
        "/api/v1/platform/tenants",
        "/api/v1/platform/staff",
        "/api/v1/platform/mailbox",
        "/api/v1/me",
        "/api/v1/invoices",
    ):
        assert client.get(path, headers=headers).status_code == 401, path
    reset = client.post(f"/api/v1/platform/staff/{uuid.uuid4()}/mfa-reset", headers=headers)
    assert reset.status_code == 401


def test_a_session_token_is_not_a_pending_token(client: TestClient) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    session = app.state.token_issuer.issue_platform_token(
        platform_user_id=STAFF, role=PlatformRole.PLATFORM_ADMIN, now=dt.datetime.now(dt.UTC)
    )
    for path in ("verify", "recover", "enrol/confirm"):
        r = client.post(
            f"/api/v1/platform/auth/mfa/{path}", json={"mfa_token": session, "code": "111111"}
        )
        assert r.status_code == 401 and r.json()["type"].endswith("/mfa-expired"), path
    r = client.post("/api/v1/platform/auth/mfa/enrol/start", json={"mfa_token": session})
    assert r.status_code == 401
    assert app.state.platform_mfa.calls == []  # the service was never reached


def test_each_answer_maps_to_one_problem(client: TestClient) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    pending = _pending(app)

    def post(code: str) -> Any:
        return client.post(
            "/api/v1/platform/auth/mfa/verify", json={"mfa_token": pending, "code": code}
        )

    ok = post("111111")
    assert ok.status_code == 200 and ok.json()["access_token"] == "access"  # noqa: S105  (a fake)
    assert "__Secure-platform-refresh=refresh" in ok.headers["set-cookie"]
    wrong = post("123456")
    assert wrong.status_code == 401 and wrong.json()["type"].endswith("/invalid-code")
    locked = post("999999")
    assert locked.status_code == 429 and locked.headers["retry-after"] == "900"
    state = post("000000")
    assert state.status_code == 409
    assert {c[1] for c in app.state.platform_mfa.calls} == {STAFF}


def test_enrolment_start_shows_the_secret_once_and_is_not_cached(client: TestClient) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    r = client.post("/api/v1/platform/auth/mfa/enrol/start", json={"mfa_token": _pending(app)})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert set(body) == {"secret", "otpauth_uri", "recovery_codes"}
    assert len(body["recovery_codes"]) == 10
