"""Onboarding's HTTP surface without a database (6.6c, ADR-043): who may call what, the Odoo
connection test against a stub Odoo (each failure named), and the SSRF guard on the URL.
The database halves (company created, invitations, users, saving a connection) run against
Postgres in tests/integration/test_onboarding.py.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Iterator

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cashflow.db.enums import PlatformRole, Role
from cashflow.main import create_app
from tests.api.test_auth_routes import _NoRedisLimiter
from tests.conftest import make_settings

TENANT, USER = uuid.uuid4(), uuid.uuid4()
GOOD = {"url": "https://erp.harbor.example", "database": "harbor", "api_key": "good-key-123"}


def _odoo(handler: Callable[[httpx2.Request], httpx2.Response]) -> httpx2.MockTransport:
    return httpx2.MockTransport(handler)


def healthy(request: httpx2.Request) -> httpx2.Response:
    path = request.url.path
    if path.endswith("/res.users/context_get"):
        return httpx2.Response(200, json={"uid": 7})
    if path.endswith("/res.users/search_read"):
        return httpx2.Response(200, json=[{"id": 7, "login": "integration"}])
    return httpx2.Response(200, json=1)


async def public_dns(host: str, port: int) -> list[str]:
    return {"erp.harbor.example": ["93.184.215.14"], "meta.example": ["169.254.169.254"]}.get(
        host, ["10.1.2.3"]
    )


def _app(**settings: object) -> FastAPI:
    app = create_app(make_settings(**settings))
    app.state.rate_limiter = _NoRedisLimiter()
    app.state.sessionmaker = None  # nothing here may touch a database
    app.state.egress_resolver = public_dns
    app.state.odoo_transport = _odoo(healthy)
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
        platform_user_id=uuid.uuid4(), role=role, now=dt.datetime.now(dt.UTC)
    )
    return {"Authorization": f"Bearer {token}"}


def test_the_two_token_kinds_never_cross(client: TestClient) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    assert client.get("/api/v1/platform/tenants", headers=_tenant(app)).status_code == 401
    assert client.get("/api/v1/invoices", headers=_staff(app)).status_code == 401
    assert client.get("/api/v1/users", headers=_staff(app)).status_code == 401
    assert client.get("/api/v1/platform/tenants").status_code == 401


def test_support_staff_cannot_create_a_company(client: TestClient) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    body = {"name": "X Co", "slug": "x-co", "admin_name": "X", "admin_email": "x@x.example"}
    r = client.post(
        "/api/v1/platform/tenants", json=body, headers=_staff(app, PlatformRole.PLATFORM_SUPPORT)
    )
    assert r.status_code == 403


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/users"),
        ("POST", "/api/v1/users/invite"),
        ("GET", "/api/v1/connections"),
        ("POST", "/api/v1/connections/odoo/test"),
        ("PUT", "/api/v1/connections/salesforce"),
        ("GET", "/api/v1/connections/sso"),
        ("GET", "/api/v1/settings/ai-apps"),
        ("GET", "/api/v1/onboarding/checklist"),
    ],
)
@pytest.mark.parametrize("role", [Role.VIEWER, Role.ANALYST, Role.CONTROLLER])
def test_only_a_tenant_admin_manages_the_company(
    client: TestClient, method: str, path: str, role: Role
) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    r = client.request(method, path, headers=_tenant(app, role), json={})
    assert r.status_code == 403


def test_a_healthy_odoo_passes_the_test(client: TestClient) -> None:
    app: FastAPI = client.app  # type: ignore[assignment]
    r = client.post("/api/v1/connections/odoo/test", json=GOOD, headers=_tenant(app))
    assert r.json() == {
        "ok": True,
        "code": None,
        "message": "Connected as integration",
        "connected_as": "integration",
    }


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx2.Response(401, json={"name": "odoo.exceptions.AccessDenied"}), "bad_key"),
        (httpx2.Response(403, json={"name": "odoo.exceptions.AccessError"}), "missing_rights"),
        (httpx2.Response(404, json={"name": "werkzeug.exceptions.NotFound"}), "wrong_database"),
        (httpx2.Response(503), "unreachable"),
        (httpx2.Response(400, json={"name": "odoo.exceptions.UserError"}), "refused"),
    ],
)
def test_each_odoo_failure_is_named(answer: httpx2.Response, code: str) -> None:
    app = _app()
    app.state.odoo_transport = _odoo(lambda _: answer)
    with TestClient(app, base_url="https://testserver") as c:
        r = c.post("/api/v1/connections/odoo/test", json=GOOD, headers=_tenant(app))
    body = r.json()
    assert body["ok"] is False and body["code"] == code
    assert "good-key-123" not in r.text  # the key never comes back


def test_an_odoo_that_does_not_answer_is_unreachable() -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    app = _app()
    app.state.odoo_transport = _odoo(down)
    with TestClient(app, base_url="https://testserver") as c:
        r = c.post("/api/v1/connections/odoo/test", json=GOOD, headers=_tenant(app))
    assert r.json()["code"] == "unreachable"


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("https://db.internal.example", "blocked_address"),  # resolves to 10.1.2.3
        ("https://meta.example", "blocked_address"),  # the cloud metadata address
        ("https://127.0.0.1", "blocked_address"),
        ("https://user:pw@erp.harbor.example", "bad_url"),
        ("ftp://erp.harbor.example", "bad_url"),
    ],
)
def test_the_ssrf_guard_refuses_before_any_request(url: str, code: str) -> None:
    seen: list[str] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return healthy(request)

    app = _app()
    app.state.odoo_transport = _odoo(record)
    with TestClient(app, base_url="https://testserver") as c:
        r = c.post("/api/v1/connections/odoo/test", json=GOOD | {"url": url}, headers=_tenant(app))
    assert r.json()["code"] == code
    assert seen == []


def test_plain_http_is_refused_in_prod_unless_the_host_is_listed() -> None:
    prod: dict[str, object] = {
        "app_env": "prod",
        "local_master_key": None,
        "kms_key_id": "alias/x",
        "llm_mode": "live",
        "s3_access_key": None,
        "s3_secret_key": None,
    }
    app = _app(**prod)
    with TestClient(app, base_url="https://testserver") as c:
        r = c.post(
            "/api/v1/connections/odoo/test",
            json=GOOD | {"url": "http://erp.harbor.example"},
            headers=_tenant(app),
        )
    assert r.json()["code"] == "https_required"
    listed = _app(**prod, connector_private_hosts="odoo.odoo.svc.cluster.local")
    with TestClient(listed, base_url="https://testserver") as c:
        r = c.post(
            "/api/v1/connections/odoo/test",
            json=GOOD | {"url": "http://odoo.odoo.svc.cluster.local:8069"},
            headers=_tenant(listed),
        )
    assert r.json()["ok"] is True


def test_the_invitation_endpoints_answer_one_way_for_bad_tokens(client: TestClient) -> None:
    # Too short to be ours: refused by validation before any lookup.
    assert client.post("/api/v1/invites/inspect", json={"token": "x"}).status_code == 422
    assert client.post("/api/v1/platform/setup", json={}).status_code == 422
