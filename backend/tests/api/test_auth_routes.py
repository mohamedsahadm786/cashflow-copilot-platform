"""The role check over real HTTP, and the 401s. No database: these routes never reach one."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from cashflow.api.deps import Principal, require
from cashflow.auth.permissions import ROLE_PERMISSIONS, Permission
from cashflow.config import Settings
from cashflow.db.enums import Role
from cashflow.main import create_app
from cashflow.ratelimit import Decision, Rule

TENANT = uuid.uuid4()


class _NoRedisLimiter:
    """Stands in for the Redis limiter: these tests run without Redis (it fails open)."""

    async def hit(self, key: str, rule: Rule) -> Decision | None:
        return None

    async def enforce(self, key: str, rule: Rule) -> Decision | None:
        return None


def _app(settings: Settings) -> FastAPI:
    app = create_app(settings)
    app.state.rate_limiter = _NoRedisLimiter()  # normally created in the lifespan
    probe = APIRouter(prefix="/probe")
    for permission in Permission:

        def make(p: Permission) -> None:
            # The dependency as a default value: string annotations can't see the local `p`.
            dependency = Depends(require(p))

            @probe.get(f"/{p.value}")
            async def route(principal: Principal = dependency) -> dict[str, str]:
                return {"tenant": str(principal.tenant_id), "role": principal.role.value}

        make(permission)
    app.include_router(probe)
    return app


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    # No `with`: the lifespan (database, Redis) is not started; these routes don't need it.
    yield TestClient(_app(settings), base_url="https://testserver")


def _token(client: TestClient, role: Role, *, now: dt.datetime | None = None) -> str:
    app: FastAPI = client.app  # type: ignore[assignment]
    token: str = app.state.token_issuer.issue_access_token(
        user_id=uuid.uuid4(),
        tenant_id=TENANT,
        role=role,
        now=now or dt.datetime.now(dt.UTC),
    )
    return token


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("permission", list(Permission))
def test_every_role_against_every_permission(
    client: TestClient, role: Role, permission: Permission
) -> None:
    r = client.get(
        f"/probe/{permission.value}", headers={"Authorization": f"Bearer {_token(client, role)}"}
    )
    if permission in ROLE_PERMISSIONS[role]:
        assert r.status_code == 200, r.text
        assert r.json() == {"tenant": str(TENANT), "role": role.value}
    else:
        assert r.status_code == 403, r.text
        body = r.json()
        assert body["type"] == "https://cashflow.ae/errors/forbidden"
        assert r.headers["content-type"] == "application/problem+json"


def test_no_token_is_401_with_a_bearer_challenge(client: TestClient) -> None:
    r = client.get("/probe/read_data")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json()["type"] == "https://cashflow.ae/errors/unauthenticated"


@pytest.mark.parametrize(
    "header", ["Bearer not-a-jwt", "Bearer ", "Basic dXNlcjpwYXNz", "Bearer a.b.c"]
)
def test_bad_tokens_are_401(client: TestClient, header: str) -> None:
    r = client.get("/probe/read_data", headers={"Authorization": header})
    assert r.status_code == 401


def test_expired_token_is_401_invalid_token(client: TestClient) -> None:
    old = _token(client, Role.CONTROLLER, now=dt.datetime.now(dt.UTC) - dt.timedelta(hours=1))
    r = client.get("/probe/read_data", headers={"Authorization": f"Bearer {old}"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Bearer error="invalid_token"'


def test_jwks_is_public_and_cacheable(client: TestClient) -> None:
    r = client.get("/.well-known/jwks.json")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "public, max-age=300"
    (key,) = r.json()["keys"]
    assert key["alg"] == "ES256" and "d" not in key


def test_login_validation_error_never_echoes_the_password(client: TestClient) -> None:
    r = client.post(
        "/api/v1/auth/login",
        json={"tenant": "x", "email": "a@b.c", "password": "hunter2-secret-value"},
    )
    assert r.status_code == 422
    assert "hunter2" not in r.text


def test_refresh_without_a_cookie_is_401(client: TestClient) -> None:
    r = client.post("/api/v1/auth/refresh")
    assert r.status_code == 401
    assert r.json()["type"] == "https://cashflow.ae/errors/invalid-refresh"
