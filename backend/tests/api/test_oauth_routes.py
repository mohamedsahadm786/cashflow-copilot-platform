"""The authorization server's HTTP surface without a database (4.4, ADR-030): its metadata,
the authorization request's redirects, the token endpoint's OAuth errors, and an MCP token
refused by our API. The code exchange and refresh run against Postgres in
`tests/integration/test_mcp.py` (CI).
"""

from __future__ import annotations

import base64
import datetime as dt
import uuid
from collections.abc import Iterator
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from cashflow.config import Settings
from cashflow.db.enums import Role
from cashflow.main import create_app
from cashflow.oauth import pkce
from tests.api.test_auth_routes import _NoRedisLimiter
from tests.conftest import make_settings

REDIRECT = "http://localhost:8721/callback"
RESOURCE = "http://localhost:8001/mcp"
ISSUER = "http://localhost:8000"
VERIFIER = "v" * 43


@pytest.fixture
def settings() -> Settings:
    return make_settings(sso_flow_key=base64.b64encode(bytes(32)).decode())


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    app.state.rate_limiter = _NoRedisLimiter()
    yield TestClient(app, base_url="http://localhost:8000", follow_redirects=False)


def authorize_query(**update: str) -> dict[str, str]:
    return {
        "response_type": "code",
        "client_id": "cashflow-claude-code",
        "redirect_uri": REDIRECT,
        "code_challenge": pkce.challenge_of(VERIFIER),
        "code_challenge_method": "S256",
        "state": "abc",
        "scope": "mcp:read mcp:propose",
        "resource": RESOURCE,
    } | update


def test_authorization_server_metadata(client: TestClient) -> None:
    r = client.get("/.well-known/oauth-authorization-server")
    assert r.status_code == 200
    doc = r.json()
    assert doc["issuer"] == ISSUER
    assert doc["authorization_endpoint"] == f"{ISSUER}/api/v1/oauth/authorize"
    assert doc["token_endpoint"] == f"{ISSUER}/api/v1/oauth/token"
    assert doc["code_challenge_methods_supported"] == ["S256"]  # plain never offered
    # 6.6c: public clients first ("none": Claude's own client needs it), then confidential.
    assert doc["token_endpoint_auth_methods_supported"] == [
        "none",
        "client_secret_post",
        "client_secret_basic",
    ]
    assert doc["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert doc["authorization_response_iss_parameter_supported"] is True
    # 6.6c: Dynamic Client Registration, for the AI apps' callback hosts (default on).
    assert doc["registration_endpoint"] == f"{ISSUER}/api/v1/oauth/register"
    assert doc["client_id_metadata_document_supported"] is False  # CIMD not built (ADR-043)


def test_without_allowed_hosts_there_is_no_registration() -> None:
    app = create_app(
        make_settings(
            sso_flow_key=base64.b64encode(bytes(32)).decode(), mcp_dcr_allowed_redirect_hosts=""
        )
    )
    app.state.rate_limiter = _NoRedisLimiter()
    client = TestClient(app, base_url="http://localhost:8000")
    doc = client.get("/.well-known/oauth-authorization-server").json()
    assert "registration_endpoint" not in doc
    r = client.post("/api/v1/oauth/register", json={"redirect_uris": ["https://claude.ai/x"]})
    assert r.status_code == 404


def test_a_good_request_goes_to_the_consent_page(client: TestClient) -> None:
    r = client.get("/api/v1/oauth/authorize", params=authorize_query())
    assert r.status_code == 303
    target = urlsplit(r.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == (
        "http://localhost:5173/oauth/consent"
    )
    assert parse_qs(target.query)["request"][0]
    assert r.headers["cache-control"] == "no-store"


def test_plain_pkce_goes_back_to_the_client_with_an_error_and_iss(client: TestClient) -> None:
    r = client.get("/api/v1/oauth/authorize", params=authorize_query(code_challenge_method="plain"))
    assert r.status_code == 303
    target = urlsplit(r.headers["location"])
    assert target.netloc == "localhost:8721"
    query = parse_qs(target.query)
    assert query["error"] == ["invalid_request"]
    assert query["state"] == ["abc"]
    assert query["iss"] == [ISSUER]


@pytest.mark.parametrize(
    "update",
    [{"redirect_uri": "http://evil.example/cb"}, {"client_id": "unknown"}],
)
def test_a_bad_client_or_redirect_is_shown_not_redirected(
    client: TestClient, update: dict[str, str]
) -> None:
    r = client.get("/api/v1/oauth/authorize", params=authorize_query(**update))
    assert r.status_code == 400
    assert "location" not in r.headers
    assert r.headers["content-type"].startswith("application/problem+json")


def test_a_repeated_parameter_is_refused(client: TestClient) -> None:
    url = "/api/v1/oauth/authorize?client_id=a&client_id=b"
    assert client.get(url).status_code == 400


def test_token_endpoint_speaks_oauth_errors(client: TestClient) -> None:
    r = client.post("/api/v1/oauth/token", json={"grant_type": "authorization_code"})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_request"  # JSON body: not a form
    r = client.post(
        "/api/v1/oauth/token",
        content="grant_type=password&username=a&password=b",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 400
    assert r.json()["error"] == "unsupported_grant_type"
    assert r.headers["cache-control"] == "no-store"
    r = client.post(
        "/api/v1/oauth/token",
        content="grant_type=authorization_code&code=x&code=y",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.json()["error"] == "invalid_request"  # a repeated parameter (RFC 6749 §3.2)
    r = client.post(
        "/api/v1/oauth/token",
        content="grant_type=authorization_code&code=x&client_id=nobody",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 401
    assert r.json()["error"] == "invalid_client"


def test_a_big_form_is_refused(client: TestClient) -> None:
    r = client.post(
        "/api/v1/oauth/token",
        content="grant_type=refresh_token&pad=" + "x" * 9000,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 400


def test_an_mcp_token_is_refused_by_the_api(client: TestClient) -> None:
    app = client.app
    token = app.state.oauth._issuer.issue(  # type: ignore[attr-defined]
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        role=Role.CONTROLLER,
        client_id="cashflow-claude-code",
        scopes=("mcp:read",),
        grant_id=uuid.uuid4(),
        now=dt.datetime.now(dt.UTC),
    )
    r = client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_the_consent_endpoints_need_a_signed_in_user(client: TestClient) -> None:
    assert client.get("/api/v1/oauth/consent", params={"request": "x" * 20}).status_code == 401
    r = client.post("/api/v1/oauth/consent", json={"request": "x" * 20, "allow": True})
    assert r.status_code == 401


def test_without_a_sealing_key_the_authorization_server_is_off() -> None:
    app = create_app(make_settings())
    app.state.rate_limiter = _NoRedisLimiter()
    c = TestClient(app, follow_redirects=False)
    assert c.get("/api/v1/oauth/authorize", params=authorize_query()).status_code == 404


# ---------------------------------------------------------------- 6.6c: registration (DCR)
@pytest.mark.parametrize(
    "uris",
    [
        ["https://evil.example/api/mcp/auth_callback"],  # not an AI app's host
        ["http://claude.ai/api/mcp/auth_callback"],  # not https
        ["https://claude.ai:8443/api/mcp/auth_callback"],  # an explicit port
        ["https://user@claude.ai/api/mcp/auth_callback"],  # userinfo
        ["https://claude.ai/cb?x=1"],  # a query
        ["https://claude.ai.evil.example/cb"],  # a look-alike host
        ["http://localhost:8721/callback"],  # loopback: only the pre-registered Claude Code
        [],
        ["https://claude.ai/a"] * 6,
    ],
)
def test_registration_refuses_redirects_outside_the_allowlist(
    client: TestClient, uris: list[str]
) -> None:
    r = client.post("/api/v1/oauth/register", json={"redirect_uris": uris})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_redirect_uri"
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "extra",
    [
        {"token_endpoint_auth_method": "private_key_jwt"},
        {"grant_types": ["client_credentials"]},
        {"response_types": ["token"]},
    ],
)
def test_registration_refuses_unsupported_metadata(
    client: TestClient, extra: dict[str, object]
) -> None:
    body = {"redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]} | extra
    r = client.post("/api/v1/oauth/register", json=body)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_client_metadata"


def test_registration_needs_a_json_object(client: TestClient) -> None:
    for body in (b"not json", b"[1, 2]", b"x" * 9000):
        r = client.post(
            "/api/v1/oauth/register", content=body, headers={"content-type": "application/json"}
        )
        assert r.status_code == 400
        assert r.json()["error"] == "invalid_client_metadata"


def test_basic_client_authentication_is_parsed_strictly(client: TestClient) -> None:
    form = {"grant_type": "refresh_token", "refresh_token": "x" * 43}
    ctype = {"content-type": "application/x-www-form-urlencoded"}
    bad = client.post(
        "/api/v1/oauth/token", data=form, headers=ctype | {"Authorization": "Basic !!notb64"}
    )
    assert bad.status_code == 401 and bad.json()["error"] == "invalid_client"
    both = base64.b64encode(b"claude-ai:s3cret").decode()
    twice = client.post(
        "/api/v1/oauth/token",
        data=form | {"client_id": "claude-ai", "client_secret": "s3cret"},
        headers=ctype | {"Authorization": f"Basic {both}"},
    )
    assert twice.status_code == 400 and twice.json()["error"] == "invalid_request"


def test_the_ai_apps_callbacks_are_pre_registered(client: TestClient) -> None:
    """Claude's (claude.com/docs/connectors/building/authentication) and ChatGPT's stable
    callback (developers.openai.com/apps-sdk/build/auth) go to the consent page."""
    for client_id, uri in (
        ("claude-ai", "https://claude.ai/api/mcp/auth_callback"),
        ("chatgpt", "https://chatgpt.com/connector_platform_oauth_redirect"),
    ):
        r = client.get(
            "/api/v1/oauth/authorize",
            params=authorize_query(client_id=client_id, redirect_uri=uri),
        )
        assert r.status_code == 303, r.text
        assert "/oauth/consent?request=" in r.headers["location"]
    # Another client's callback is refused without a redirect (exact match per client).
    r = client.get(
        "/api/v1/oauth/authorize",
        params=authorize_query(
            client_id="claude-ai",
            redirect_uri="https://chatgpt.com/connector_platform_oauth_redirect",
        ),
    )
    assert r.status_code == 400
