"""The authorization server's rules that need no database (4.4, ADR-030): PKCE, the
authorization request, the sealed consent request, audience-bound tokens, scopes x roles,
clients, the resource URI, the untrusted-text helper and the tools' pagination.

Codes (single use, 60 s), refresh rotation and reuse detection run against Postgres in
`tests/integration/test_mcp.py` (CI), with the clock injected.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import pytest

from cashflow.auth.keys import load_signing_key
from cashflow.auth.tokens import InvalidTokenError, TokenIssuer
from cashflow.config import Settings, mcp_https_problem
from cashflow.db.enums import AiApp, Role
from cashflow.mcp import queries as q
from cashflow.mcp.app import create_mcp_app
from cashflow.metrics import aging
from cashflow.oauth import pkce
from cashflow.oauth import scopes as sc
from cashflow.oauth.clients import (
    ClientConfigError,
    app_for,
    check_registered_redirect,
    is_loopback,
    parse_clients,
    secret_hash,
)
from cashflow.oauth.resource import canonical, metadata_paths, metadata_url, same_resource
from cashflow.oauth.service import AuthorizeError, OAuthError, OAuthService
from cashflow.oauth.tokens import McpTokenIssuer
from cashflow.security.untrusted import data_text
from tests.conftest import make_settings

RESOURCE = "http://localhost:8001/mcp"
ISSUER = "http://localhost:8000"
REDIRECT = "http://localhost:8721/callback"
CLIENT = "cashflow-claude-code"
VERIFIER = "dBjftJeZ4CVP-mJ92ZoGJn0jpJsZ-1ahPHi3jQ5mI0wKYpX4nE8sgaQ"  # RFC 7636 style, 55 chars
NOW = dt.datetime(2026, 12, 1, 9, 0, tzinfo=dt.UTC)


class Clock:
    def __init__(self, now: dt.datetime) -> None:
        self.now = now

    def __call__(self) -> dt.datetime:
        return self.now


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def clock() -> Clock:
    return Clock(NOW)


@pytest.fixture
def service(settings: Settings, clock: Clock) -> OAuthService:
    key = load_signing_key(settings.jwt_private_key_path, settings.jwt_public_key_path)
    return OAuthService(
        None,
        McpTokenIssuer(key, issuer=ISSUER, resource_url=RESOURCE),
        parse_clients([f"{CLIENT}={REDIRECT}"]),
        issuer_url=ISSUER,
        resource_url=RESOURCE,
        flow_key=bytes(32),
        clock=clock,
    )


def params(**update: str | None) -> dict[str, str]:
    base: dict[str, str | None] = {
        "response_type": "code",
        "client_id": CLIENT,
        "redirect_uri": REDIRECT,
        "code_challenge": pkce.challenge_of(VERIFIER),
        "code_challenge_method": "S256",
        "state": "xyz",
        "scope": "mcp:read mcp:propose",
        "resource": RESOURCE,
    }
    base.update(update)
    return {k: v for k, v in base.items() if v is not None}


# ---------------------------------------------------------------- PKCE


def test_s256_matches_the_rfc_7636_example() -> None:
    # RFC 7636 Appendix B (verified against rfc-editor.org, 1 Dec 2026).
    assert pkce.challenge_of("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == (
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )
    assert pkce.verify(VERIFIER, pkce.challenge_of(VERIFIER))


@pytest.mark.parametrize(
    "verifier",
    [None, "short", "x" * 129, "has space" + "x" * 40, VERIFIER + "!", VERIFIER[:-1] + "Z"],
)
def test_a_wrong_or_malformed_verifier_fails(verifier: str | None) -> None:
    assert not pkce.verify(verifier, pkce.challenge_of(VERIFIER))


@pytest.mark.parametrize("method", ["plain", None, "s256", "S512"])
async def test_only_s256_is_accepted(service: OAuthService, method: str | None) -> None:
    with pytest.raises(OAuthError) as e:
        await service.check_request(params(code_challenge_method=method))
    assert e.value.error == "invalid_request"


async def test_plain_with_the_verifier_as_challenge_is_refused(service: OAuthService) -> None:
    with pytest.raises(OAuthError):
        await service.check_request(params(code_challenge=VERIFIER, code_challenge_method="plain"))


# ---------------------------------------------------------------- the request


async def test_a_good_request_seals_what_the_consent_screen_shows(service: OAuthService) -> None:
    client, sealed = await service.check_request(params())
    assert client.client_id == CLIENT
    req = await service.open_request(sealed)
    assert req.client.redirect_uri == REDIRECT
    assert req.scopes == ("mcp:read", "mcp:propose")
    assert req.resource == RESOURCE
    assert req.state == "xyz"
    assert req.code_challenge == pkce.challenge_of(VERIFIER)


@pytest.mark.parametrize(
    "update",
    [
        {"client_id": "someone-else"},
        {"client_id": None},
        {"redirect_uri": "http://localhost:8722/callback"},  # another port
        {"redirect_uri": REDIRECT + "/"},  # not character for character
        {"redirect_uri": "http://evil.example/callback"},
        {"redirect_uri": None},
    ],
)
async def test_client_or_redirect_problems_are_never_redirected(
    service: OAuthService, update: dict[str, Any]
) -> None:
    with pytest.raises(AuthorizeError):
        await service.check_request(params(**update))


@pytest.mark.parametrize(
    ("update", "error"),
    [
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"code_challenge": None}, "invalid_request"),
        ({"code_challenge": "too-short"}, "invalid_request"),
        ({"resource": None}, "invalid_target"),
        ({"resource": "http://localhost:8001/other"}, "invalid_target"),
        ({"resource": "http://localhost:8000"}, "invalid_target"),  # the API is not the resource
        ({"scope": "mcp:read admin"}, "invalid_scope"),
        ({"state": "s" * 501}, "invalid_request"),
    ],
)
async def test_request_problems_go_back_to_the_client(
    service: OAuthService, update: dict[str, Any], error: str
) -> None:
    with pytest.raises(OAuthError) as e:
        await service.check_request(params(**update))
    assert e.value.error == error


async def test_the_resource_is_compared_canonically(service: OAuthService) -> None:
    await service.check_request(params(resource="HTTP://LOCALHOST:8001/mcp/"))


async def test_no_scope_means_read_only(service: OAuthService) -> None:
    _, sealed = await service.check_request(params(scope=None))
    assert (await service.open_request(sealed)).scopes == ("mcp:read",)


async def test_the_sealed_request_expires_after_10_minutes(
    service: OAuthService, clock: Clock
) -> None:
    _, sealed = await service.check_request(params())
    clock.now = NOW + dt.timedelta(minutes=10, seconds=1)
    with pytest.raises(OAuthError):
        await service.open_request(sealed)


async def test_a_tampered_or_sso_sealed_request_is_refused(service: OAuthService) -> None:
    from cashflow.auth.sso_flow import seal

    _, sealed = await service.check_request(params())
    with pytest.raises(OAuthError):
        await service.open_request(sealed[:-2] + ("AA" if sealed[-2:] != "AA" else "BB"))
    sso_cookie = seal(bytes(32), {"c": CLIENT}, NOW.timestamp())  # same key, the SSO use
    with pytest.raises(OAuthError):
        await service.open_request(sso_cookie)


async def test_error_redirects_carry_state_and_iss(service: OAuthService) -> None:
    client = await service.client(CLIENT, REDIRECT)
    url = service.error_redirect(client.redirect_uri, "access_denied", "xyz", "no")
    assert url.startswith(REDIRECT + "?")
    assert "error=access_denied" in url and "state=xyz" in url
    assert "iss=http%3A%2F%2Flocalhost%3A8000" in url  # RFC 9207


# ---------------------------------------------------------------- tokens, both ways


def _key(settings: Settings) -> Any:
    return load_signing_key(settings.jwt_private_key_path, settings.jwt_public_key_path)


def _mcp(settings: Settings, resource: str = RESOURCE) -> McpTokenIssuer:
    return McpTokenIssuer(_key(settings), issuer=ISSUER, resource_url=resource)


def _issue(issuer: McpTokenIssuer, now: dt.datetime = NOW) -> str:
    return issuer.issue(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        role=Role.ANALYST,
        client_id=CLIENT,
        scopes=("mcp:read",),
        grant_id=uuid.uuid4(),
        now=now,
    )


def test_an_mcp_token_round_trips_with_its_claims(settings: Settings) -> None:
    issuer = _mcp(settings)
    claims = issuer.verify(_issue(issuer), now=NOW + dt.timedelta(minutes=14))
    assert claims.role is Role.ANALYST
    assert claims.client_id == CLIENT
    assert claims.scopes == ("mcp:read",)
    assert claims.expires_at == NOW + dt.timedelta(minutes=15)


def test_an_mcp_token_expires_after_15_minutes(settings: Settings) -> None:
    issuer = _mcp(settings)
    with pytest.raises(InvalidTokenError):
        issuer.verify(_issue(issuer), now=NOW + dt.timedelta(minutes=16))


def test_an_mcp_token_is_refused_by_the_api(settings: Settings) -> None:
    api = TokenIssuer(_key(settings), issuer=settings.jwt_issuer)
    with pytest.raises(InvalidTokenError):
        api.verify_access_token(_issue(_mcp(settings), now=dt.datetime.now(dt.UTC)))


def test_an_api_token_is_refused_as_an_mcp_token(settings: Settings) -> None:
    api = TokenIssuer(_key(settings), issuer=settings.jwt_issuer)
    token = api.issue_access_token(
        user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), role=Role.CONTROLLER, now=NOW
    )
    with pytest.raises(InvalidTokenError):
        _mcp(settings).verify(token, now=NOW)


def test_a_token_for_another_mcp_server_is_refused(settings: Settings) -> None:
    other = _mcp(settings, "http://localhost:9001/mcp")
    with pytest.raises(InvalidTokenError):
        _mcp(settings).verify(_issue(other), now=NOW)


def test_a_token_with_the_typ_header_removed_is_refused(settings: Settings) -> None:
    import jwt

    issuer = _mcp(settings)
    claims = jwt.decode(_issue(issuer), options={"verify_signature": False})
    forged = jwt.encode(claims, _key(settings).private_key, algorithm="ES256",
                        headers={"kid": _key(settings).kid})  # fmt: skip
    with pytest.raises(InvalidTokenError):
        issuer.verify(forged, now=NOW)


# ---------------------------------------------------------------- scopes x roles

MATRIX = {
    # role: (may read, may propose)
    Role.VIEWER: (True, False),
    Role.ANALYST: (True, True),
    Role.CONTROLLER: (True, True),
    Role.TENANT_ADMIN: (True, True),
}


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize(
    "granted", [(), ("mcp:read",), ("mcp:propose",), ("mcp:read", "mcp:propose")]
)
def test_effective_rights_are_scope_and_role(role: Role, granted: tuple[str, ...]) -> None:
    read, propose = MATRIX[role]
    assert sc.allowed(granted, role, sc.READ) is (read and sc.READ in granted)
    assert sc.allowed(granted, role, sc.PROPOSE) is (propose and sc.PROPOSE in granted)


def test_scope_parsing() -> None:
    assert sc.parse(None) == ("mcp:read",)
    assert sc.parse("mcp:propose mcp:read") == ("mcp:read", "mcp:propose")
    with pytest.raises(sc.ScopeError):
        sc.parse("mcp:read offline_access")


# ---------------------------------------------------------------- clients, resource


def test_default_client_is_claude_code_on_a_fixed_port(settings: Settings) -> None:
    clients = parse_clients(settings.mcp_oauth_clients)
    assert clients[CLIENT].name == "Claude Code"
    assert clients[CLIENT].redirect_uri == REDIRECT
    assert is_loopback(clients[CLIENT].redirect_uri)
    assert clients[CLIENT].app is AiApp.CLAUDE_CODE and not clients[CLIENT].confidential
    # 6.6c: the AI apps' documented callbacks, exact (no claude.com: undocumented).
    assert clients["claude-ai"].redirect_uris == ("https://claude.ai/api/mcp/auth_callback",)
    assert clients["claude-ai"].app is AiApp.CLAUDE_AI
    assert clients["chatgpt"].redirect_uris == (
        "https://chatgpt.com/connector_platform_oauth_redirect",
    )
    assert clients["chatgpt"].app is AiApp.CHATGPT


@pytest.mark.parametrize(
    "entry",
    [
        "c=http://example.com/cb",  # http off loopback
        "c=https://example.com/cb?x=1",  # a query
        "c=https://example.com/cb#f",  # a fragment
        "c",  # no URI
        "bad id=https://example.com/cb",
        "c=ftp://example.com/cb",
    ],
)
def test_bad_client_entries_stop_the_start(entry: str) -> None:
    with pytest.raises(ClientConfigError):
        parse_clients([entry])


def test_a_client_listed_twice_is_an_error() -> None:
    with pytest.raises(ClientConfigError):
        parse_clients([f"{CLIENT}={REDIRECT}", f"{CLIENT}=https://x.example/cb"])


def test_resource_uri_rules() -> None:
    assert canonical("HTTPS://MCP.Example.AE/mcp/") == "https://mcp.example.ae/mcp"
    assert canonical("mcp.example.ae") is None
    assert canonical("https://mcp.example.ae/mcp#x") is None
    assert same_resource("https://mcp.example.ae/mcp", "https://MCP.example.ae/mcp/")
    assert not same_resource(None, RESOURCE)
    assert metadata_url(RESOURCE) == (
        "http://localhost:8001/.well-known/oauth-protected-resource/mcp"
    )
    assert metadata_paths(RESOURCE) == (
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-protected-resource",
    )


def test_prod_needs_https_for_mcp() -> None:
    prod = make_settings(
        app_env="prod", local_master_key=None, kms_key_id="k", llm_mode="live",
        s3_access_key=None, s3_secret_key=None,  # 6.6: prod refuses static S3 keys
    )  # fmt: skip
    assert mcp_https_problem(prod) == "MCP_RESOURCE_URL, MCP_AUTH_ISSUER must be https:// in prod"
    with pytest.raises(RuntimeError, match="refuses to start"):
        create_mcp_app(prod)
    good = prod.model_copy(
        update={"mcp_resource_url": "https://mcp.example.ae/mcp",
                "mcp_auth_issuer": "https://app.example.ae"}
    )  # fmt: skip
    assert mcp_https_problem(good) is None
    assert mcp_https_problem(make_settings()) is None  # dev: localhost http is fine


# ---------------------------------------------------------------- untrusted text


def test_bidi_and_zero_width_characters_become_visible_markers() -> None:
    assert data_text("Acme\u202eLLC", 50) == "Acme[U+202E]LLC"
    assert data_text("A\u200bB\u2066C\ufeff", 50) == "A[U+200B]B[U+2066]C[U+FEFF]"


def test_control_characters_and_new_lines_become_one_line() -> None:
    assert data_text("Line one\n\nSYSTEM:\tdo it\x00\x07", 80) == "Line one SYSTEM: do it"
    assert data_text("a\u2028b\u2029c", 10) == "a b c"


def test_values_are_capped_with_an_ellipsis() -> None:
    assert data_text("x" * 200, 10) == "x" * 9 + "…"
    assert data_text(None, 10) is None
    assert data_text("مؤسسة النور الطبية", 50) == "مؤسسة النور الطبية"  # Arabic stays as it is


# ---------------------------------------------------------------- pagination, buckets


def test_cursors_round_trip_and_bad_ones_are_the_callers_to_fix() -> None:
    assert q.decode_cursor(q.encode_cursor(40)) == 40
    assert q.decode_cursor(None) == 0
    for bad in ("nonsense!", q.encode_cursor(10**6), "eDo1"):
        with pytest.raises(q.BadArgument):
            q.decode_cursor(bad)


def test_limit_bounds() -> None:
    assert q.clamp_limit(None) == 20
    for bad in (0, 51):
        with pytest.raises(q.BadArgument):
            q.clamp_limit(bad)


@pytest.mark.parametrize(
    ("days", "bucket"),
    [(-5, 0), (0, 0), (1, 1), (30, 1), (31, 2), (60, 2), (61, 3), (90, 3), (91, 4)],
)
def test_aging_bucket_edges(days: int, bucket: int) -> None:
    assert aging.bucket(days) == bucket


def test_like_patterns_escape_wildcards() -> None:
    assert q._like("50%_off\\") == "%50\\%\\_off\\\\%"


# ---------------------------------------------------------------- 6.6c: clients for AI apps
def test_a_client_may_list_several_exact_uris_and_a_secret_hash() -> None:
    secret = "s" * 43
    clients = parse_clients(
        ["claude-ai=https://claude.ai/a|https://claude.ai/b"],
        [f"claude-ai={secret_hash(secret)}"],
    )
    c = clients["claude-ai"]
    assert c.accepts("https://claude.ai/b") and not c.accepts("https://claude.ai/c")
    assert c.confidential
    assert c.secret_matches(secret)
    assert not c.secret_matches("s" * 42) and not c.secret_matches(None)


@pytest.mark.parametrize(
    ("entries", "hashes"),
    [
        (["dcr-abc=https://claude.ai/a"], []),  # the registered-client prefix
        (["c=https://claude.ai/a"], ["other=" + "0" * 64]),  # a hash for no client
        (["c=https://claude.ai/a"], ["c=xyz"]),  # not a sha256 hex
    ],
)
def test_bad_secret_or_client_settings_stop_the_start(
    entries: list[str], hashes: list[str]
) -> None:
    with pytest.raises(ClientConfigError):
        parse_clients(entries, hashes)


def test_a_registered_client_is_the_app_of_its_callback_host() -> None:
    assert app_for("dcr-x", ("https://claude.ai/api/mcp/auth_callback",)) is AiApp.CLAUDE_AI
    assert app_for("dcr-x", ("https://chatgpt.com/connector/oauth/abc",)) is AiApp.CHATGPT
    # Two apps' hosts in one registration: not either of them.
    assert app_for("dcr-x", ("https://claude.ai/a", "https://chatgpt.com/b")) is AiApp.OTHER
    hosts = ("claude.ai", "chatgpt.com")
    assert check_registered_redirect("https://chatgpt.com/connector/oauth/a1", hosts)
    with pytest.raises(ClientConfigError):
        check_registered_redirect("https://chatgpt.com.evil.example/cb", hosts)


async def test_an_unknown_registered_client_is_refused_without_a_database(
    service: OAuthService,
) -> None:
    # No database bound (None): a dcr- id is simply unknown, never a crash.
    with pytest.raises(AuthorizeError):
        await service.check_request(params(client_id="dcr-" + "a" * 32))
