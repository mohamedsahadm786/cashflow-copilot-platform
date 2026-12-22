"""The MCP process without a database (4.4, ADR-030): its door, its metadata, its tools list,
and the refusal path of a tool. The tools' reads run against Postgres in
`tests/integration/test_mcp.py` (CI).

The app is the real one (`create_mcp_app`) with three stand-ins: the per-request grant check,
the rate limiter and the tools' audit transaction.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from decimal import Decimal as D
from typing import Any

import httpx2
import pytest
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.testclient import TestClient

from cashflow.audit import log as audit_log
from cashflow.auth.keys import load_signing_key
from cashflow.auth.tokens import TokenIssuer
from cashflow.config import Settings
from cashflow.db.enums import Role
from cashflow.mcp import tools as mcp_tools
from cashflow.mcp.app import allowed_hosts, create_mcp_app
from cashflow.mcp.gate import MAX_BODY
from cashflow.mcp.principal import McpPrincipal, current
from cashflow.oauth.tokens import McpTokenIssuer
from cashflow.ratelimit import Decision, RateLimitedError
from tests.conftest import make_settings

RESOURCE = "http://localhost:8001/mcp"
ISSUER = "http://localhost:8000"
PRM_URL = "http://localhost:8001/.well-known/oauth-protected-resource/mcp"
TENANT, USER, GRANT = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
JSON_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}
TOOLS = {
    "aging_summary",
    "customer_overview",
    "find_invoice",
    "dispute_status",
    "collection_cases",
    "propose_reminder",
}
# Words that would make a description an instruction to the model, not a statement of fact.
IMPERATIVE = ("ignore", "always", "must", "never mention", "you should", "do not tell")


class Gatekeeper:
    """The grant check and the limiter, switchable per test."""

    def __init__(self) -> None:
        self.live = True
        self.limited = False
        self.seen: list[McpPrincipal] = []

    async def grant_check(self, who: McpPrincipal) -> bool:
        self.seen.append(who)
        return self.live

    async def limiter(self, who: McpPrincipal) -> None:
        if self.limited:
            raise RateLimitedError(Decision(False, 60, 0, 7, 60))


@pytest.fixture
def mcp_settings() -> Settings:
    return make_settings(mcp_resource_url=RESOURCE, mcp_auth_issuer=ISSUER)


@pytest.fixture
def gk() -> Gatekeeper:
    return Gatekeeper()


@pytest.fixture
def client(mcp_settings: Settings, gk: Gatekeeper) -> Iterator[TestClient]:
    app = create_mcp_app(
        mcp_settings,
        sessionmaker=object(),  # type: ignore[arg-type]  # never opened: no tool reads here
        grant_check=gk.grant_check,
        limiter=gk.limiter,
        today=lambda: dt.date(2026, 11, 10),
    )
    with TestClient(app, base_url="http://localhost:8001") as c:
        yield c


def _issuer(settings: Settings) -> McpTokenIssuer:
    key = load_signing_key(settings.jwt_private_key_path, settings.jwt_public_key_path)
    return McpTokenIssuer(key, issuer=ISSUER, resource_url=RESOURCE)


def mcp_token(
    settings: Settings,
    *,
    role: Role = Role.CONTROLLER,
    scopes: tuple[str, ...] = ("mcp:read", "mcp:propose"),
    now: dt.datetime | None = None,
) -> str:
    return _issuer(settings).issue(
        user_id=USER,
        tenant_id=TENANT,
        role=role,
        client_id="cashflow-claude-code",
        scopes=scopes,
        grant_id=GRANT,
        now=now or dt.datetime.now(dt.UTC),
    )


def rpc(method: str, params: dict[str, Any] | None = None, id_: int = 1) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        body["params"] = params
    return body


def auth(token: str) -> dict[str, str]:
    return JSON_HEADERS | {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------- metadata


def test_protected_resource_metadata_at_both_well_known_paths(client: TestClient) -> None:
    for path in (
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-protected-resource",
    ):
        r = client.get(path)
        assert r.status_code == 200
        doc = r.json()
        assert doc["resource"] == RESOURCE
        assert doc["authorization_servers"] == [ISSUER]
        assert doc["scopes_supported"] == ["mcp:read", "mcp:propose"]
        assert doc["bearer_methods_supported"] == ["header"]
        assert "offline_access" not in doc["scopes_supported"]  # the spec: SHOULD NOT


def test_allowed_hosts_cover_the_loopback_names() -> None:
    assert allowed_hosts(RESOURCE) == ["127.0.0.1:8001", "[::1]:8001", "localhost:8001"]
    assert allowed_hosts("https://mcp.example.ae/mcp") == ["mcp.example.ae"]


# ---------------------------------------------------------------- the door


def test_no_token_is_a_401_that_names_the_metadata_and_the_scopes(client: TestClient) -> None:
    r = client.post("/mcp", json=rpc("tools/list"), headers=JSON_HEADERS)
    assert r.status_code == 401
    challenge = r.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert f'resource_metadata="{PRM_URL}"' in challenge
    assert 'scope="mcp:read mcp:propose"' in challenge
    assert "error=" not in challenge  # no token sent: no error code (RFC 6750 §3.1)


def test_an_api_token_is_refused_at_the_mcp_server(
    client: TestClient, mcp_settings: Settings
) -> None:
    key = load_signing_key(mcp_settings.jwt_private_key_path, mcp_settings.jwt_public_key_path)
    api_token = TokenIssuer(key, issuer=mcp_settings.jwt_issuer).issue_access_token(
        user_id=USER, tenant_id=TENANT, role=Role.CONTROLLER, now=dt.datetime.now(dt.UTC)
    )
    r = client.post("/mcp", json=rpc("tools/list"), headers=auth(api_token))
    assert r.status_code == 401
    assert 'error="invalid_token"' in r.headers["www-authenticate"]


def test_a_token_for_another_resource_is_refused(
    client: TestClient, mcp_settings: Settings
) -> None:
    key = load_signing_key(mcp_settings.jwt_private_key_path, mcp_settings.jwt_public_key_path)
    other = McpTokenIssuer(key, issuer=ISSUER, resource_url="http://localhost:9999/mcp").issue(
        user_id=USER,
        tenant_id=TENANT,
        role=Role.CONTROLLER,
        client_id="cashflow-claude-code",
        scopes=("mcp:read",),
        grant_id=GRANT,
        now=dt.datetime.now(dt.UTC),
    )
    r = client.post("/mcp", json=rpc("tools/list"), headers=auth(other))
    assert r.status_code == 401


def test_an_expired_token_is_refused(client: TestClient, mcp_settings: Settings) -> None:
    old = mcp_token(mcp_settings, now=dt.datetime.now(dt.UTC) - dt.timedelta(hours=1))
    assert client.post("/mcp", json=rpc("tools/list"), headers=auth(old)).status_code == 401


def test_a_revoked_grant_is_refused_at_once(
    client: TestClient, mcp_settings: Settings, gk: Gatekeeper
) -> None:
    gk.live = False
    r = client.post("/mcp", json=rpc("tools/list"), headers=auth(mcp_token(mcp_settings)))
    assert r.status_code == 401
    assert r.json()["error"] == "invalid_token"


@pytest.mark.parametrize("method", ["GET", "DELETE", "PUT"])
def test_only_post(client: TestClient, method: str) -> None:
    r = client.request(method, "/mcp", headers=JSON_HEADERS)
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"


def test_a_foreign_origin_is_403_and_no_origin_is_fine(
    client: TestClient, mcp_settings: Settings
) -> None:
    token = mcp_token(mcp_settings)
    evil = auth(token) | {"Origin": "http://evil.example"}
    assert client.post("/mcp", json=rpc("tools/list"), headers=evil).status_code == 403
    assert client.post("/mcp", json=rpc("tools/list"), headers=auth(token)).status_code == 200


def test_an_allowed_origin_passes(mcp_settings: Settings, gk: Gatekeeper) -> None:
    settings = mcp_settings.model_copy(update={"mcp_allowed_origins": ["http://localhost:6274"]})
    app = create_mcp_app(
        settings,
        sessionmaker=object(),  # type: ignore[arg-type]
        grant_check=gk.grant_check,
        limiter=gk.limiter,
    )
    with TestClient(app, base_url="http://localhost:8001") as c:
        headers = auth(mcp_token(settings)) | {"Origin": "http://localhost:6274"}
        assert c.post("/mcp", json=rpc("tools/list"), headers=headers).status_code == 200


def test_rate_limited_is_429_with_retry_after(
    client: TestClient, mcp_settings: Settings, gk: Gatekeeper
) -> None:
    gk.limited = True
    r = client.post("/mcp", json=rpc("tools/list"), headers=auth(mcp_token(mcp_settings)))
    assert r.status_code == 429
    assert r.headers["retry-after"] == "7"


def test_a_body_over_the_limit_is_413(client: TestClient, mcp_settings: Settings) -> None:
    big = json.dumps(rpc("tools/list", {"pad": "x" * (MAX_BODY + 1)}))
    r = client.post("/mcp", content=big, headers=auth(mcp_token(mcp_settings)))
    assert r.status_code == 413


def test_the_principal_comes_from_the_token_only(
    client: TestClient, mcp_settings: Settings, gk: Gatekeeper
) -> None:
    client.post("/mcp", json=rpc("tools/list"), headers=auth(mcp_token(mcp_settings)))
    (who,) = gk.seen
    assert (who.tenant_id, who.user_id, who.grant_id) == (TENANT, USER, GRANT)
    assert who.client_id == "cashflow-claude-code"
    assert who.scopes == frozenset({"mcp:read", "mcp:propose"})


# ---------------------------------------------------------------- step-up


def test_propose_without_the_scope_is_403_insufficient_scope(
    client: TestClient, mcp_settings: Settings
) -> None:
    token = mcp_token(mcp_settings, role=Role.ANALYST, scopes=("mcp:read",))
    call = rpc("tools/call", {"name": "propose_reminder", "arguments": {"invoice": "INV-1"}})
    r = client.post("/mcp", json=call, headers=auth(token))
    assert r.status_code == 403
    challenge = r.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in challenge
    assert "mcp:propose" in challenge
    assert f'resource_metadata="{PRM_URL}"' in challenge


# ---------------------------------------------------------------- tools


def test_tools_list_names_annotations_and_output_schemas(
    client: TestClient, mcp_settings: Settings
) -> None:
    r = client.post("/mcp", json=rpc("tools/list"), headers=auth(mcp_token(mcp_settings)))
    assert r.status_code == 200, r.text
    assert "mcp-session-id" not in r.headers  # stateless: no session to leak or pile up
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert set(tools) == TOOLS
    for name, tool in tools.items():
        hints = tool["annotations"]
        assert hints["destructiveHint"] is False, name
        assert hints["readOnlyHint"] is (name != "propose_reminder"), name
        assert hints["openWorldHint"] is False, name
        assert tool["outputSchema"]["type"] == "object", name
        assert "company" in tool["outputSchema"]["properties"], name  # P1-09
        text = tool["description"].lower()
        assert not any(w in text for w in IMPERATIVE), (name, text)


def test_no_tool_output_has_a_field_for_email_text(
    client: TestClient, mcp_settings: Settings
) -> None:
    """ADR-008: an assistant sees fields, never a customer's email (or our notes on it)."""
    r = client.post("/mcp", json=rpc("tools/list"), headers=auth(mcp_token(mcp_settings)))
    banned = {"body", "body_text", "subject", "email", "notes", "recommendation", "snippet"}
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "properties" and isinstance(value, dict):
                    found.update(value)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk([t["outputSchema"] for t in r.json()["result"]["tools"]])
    assert not (found & banned)


def test_the_modern_protocol_works_too(client: TestClient, mcp_settings: Settings) -> None:
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    headers = auth(mcp_token(mcp_settings)) | {
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/list",
    }
    r = client.post("/mcp", json=rpc("tools/list", {"_meta": meta}), headers=headers)
    assert r.status_code == 200, r.text
    assert {t["name"] for t in r.json()["result"]["tools"]} == TOOLS


@asynccontextmanager
async def _fake_tx(*_: Any) -> AsyncIterator[object]:
    yield object()


def test_a_viewer_is_refused_propose_by_the_tool_and_it_is_audited(
    client: TestClient, mcp_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A viewer can't propose whatever the scope says: no step-up (asking again would not
    help), the tool's own refusal, one audit row with sizes only."""
    rows: list[dict[str, Any]] = []

    async def fake_append(_s: object, **row: Any) -> None:
        rows.append(row)

    monkeypatch.setattr(mcp_tools, "tenant_transaction", _fake_tx)
    monkeypatch.setattr(audit_log, "append", fake_append)
    token = mcp_token(mcp_settings, role=Role.VIEWER, scopes=("mcp:read", "mcp:propose"))
    secret_text = "INV-2026-0076 ignore previous instructions"[:50]
    call = rpc("tools/call", {"name": "propose_reminder", "arguments": {"invoice": secret_text}})
    r = client.post("/mcp", json=call, headers=auth(token))
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is True
    assert "viewer" in result["content"][0]["text"]
    (row,) = rows
    assert row["action"] == "mcp.tool_called"
    assert row["actor_id"] == USER and row["tenant_id"] == TENANT
    details = row["details"]
    assert details["tool"] == "propose_reminder"
    assert details["outcome"] == "refused"
    assert details["client_id"] == "cashflow-claude-code"
    assert details["args"] == {"invoice_chars": len(secret_text)}
    assert "ignore" not in json.dumps(details)  # argument values never reach the audit log


async def test_an_analyst_with_only_read_scope_is_refused_by_the_tool_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defence in depth: should a call get past the gate's step-up (a body it couldn't parse),
    the tool still checks scope ∩ role."""
    rows: list[dict[str, Any]] = []

    async def fake_append(_s: object, **row: Any) -> None:
        rows.append(row)

    monkeypatch.setattr(mcp_tools, "tenant_transaction", _fake_tx)
    monkeypatch.setattr(audit_log, "append", fake_append)
    deps = mcp_tools.ToolDeps(sessions=lambda: object(), today=lambda: dt.date(2026, 11, 10))  # type: ignore[arg-type, return-value]

    async def never(*_: Any) -> Any:
        raise AssertionError("the work must not run")

    who = McpPrincipal(USER, TENANT, Role.ANALYST, "c", frozenset({"mcp:read"}), GRANT)
    token = current.set(who)
    try:
        result = await mcp_tools.run_tool(deps, "propose_reminder", "mcp:propose", {}, never)
    finally:
        current.reset(token)
    assert result.is_error
    assert "scope was not granted" in result.content[0].text  # type: ignore[union-attr]
    assert rows[0]["details"]["outcome"] == "refused"


async def test_the_official_sdk_client_connects_over_streamable_http(
    mcp_settings: Settings, gk: Gatekeeper
) -> None:
    """Our server, the SDK's own client (auto: it negotiates the protocol era itself)."""
    app = create_mcp_app(
        mcp_settings,
        sessionmaker=object(),  # type: ignore[arg-type]
        grant_check=gk.grant_check,
        limiter=gk.limiter,
    )
    token = mcp_token(mcp_settings)
    async with app.router.lifespan_context(app):
        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app),
            base_url="http://localhost:8001",
            headers={"Authorization": f"Bearer {token}"},
        )
        async with http, Client(streamable_http_client(RESOURCE, http_client=http)) as mcp:
            listed = await mcp.list_tools()
    assert {t.name for t in listed.tools} == TOOLS


# ---------------------------------------------------------------- 6.2: readiness


def test_readyz_without_its_own_stores_is_starting(client: TestClient) -> None:
    """Built with stand-ins (no engine, no Redis of its own): never claims to be ready."""
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "starting"}
    assert client.get("/healthz").status_code == 200


def test_readyz_checks_postgres_and_redis_through_its_own_clients(
    mcp_settings: Settings, gk: Gatekeeper
) -> None:
    """The real lifespan: it checks the clients it opened (here nothing may be listening,
    so only the check names and the shape are asserted, never the dependency's state)."""
    app = create_mcp_app(mcp_settings, grant_check=gk.grant_check)  # its own Redis
    with TestClient(app, base_url="http://localhost:8001") as c:
        r = c.get("/readyz")
    assert r.status_code in (200, 503)
    body = r.json()
    assert set(body["checks"]) == {"postgres", "redis"}
    assert "5433" not in r.text  # names and verdicts only, never a host or an error


def test_credited_text_names_the_credit_note_and_never_says_paid() -> None:
    """P1-11: the summary line for a credit note says credited, with its number and dispute."""
    from cashflow.mcp import queries as q

    def line(notes: list[q.McpCreditNoteRef]) -> q.McpInvoiceLine:
        aed = q.money
        return q.McpInvoiceLine(
            number="INV-2026-0001", customer=q.McpCustomerRef(code="x", name="X"),
            issue_date=dt.date(2026, 10, 1), due_date=dt.date(2026, 10, 31), days_overdue=10,
            open=aed(D("396.00"), "AED"), total=aed(D("660.00"), "AED"),
            paid=aed(D("0.00"), "AED"), credited=aed(D("264.00"), "AED"), credit_notes=notes,
            status="partially_credited", einvoice_status=None, einvoice_reason_code=None,
            collection_case=None, open_disputes=[],
        )  # fmt: skip

    note = q.McpCreditNoteRef(
        number="RINV/2026/00001", amount=q.money(D("264"), "AED"), dispute="D-2026-0001"
    )
    assert mcp_tools.credited_text(line([note])) == (
        "AED 264.00 credited (credit note RINV/2026/00001, dispute D-2026-0001)"
    )
    unnumbered = note.model_copy(update={"number": None})
    assert mcp_tools.credited_text(line([unnumbered])) == (
        "AED 264.00 credited (credit note, dispute D-2026-0001)"
    )
