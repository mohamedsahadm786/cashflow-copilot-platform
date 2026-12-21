"""Shared pieces for integration tests that run the real app against Postgres + Redis."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import httpx2
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url

from cashflow.auth import totp
from cashflow.bankfiles.accounts import register_bank_account
from cashflow.config import REPO_ROOT, MigratorSettings, Settings, load_settings
from cashflow.db.enums import Role
from cashflow.main import create_app
from cashflow.tenancy.context import tenant_transaction

BACKEND = Path(__file__).resolve().parents[2]
REDIS_TEST_URL = "redis://localhost:6379/15"  # emptied before and after each test


def _migrator_test_url() -> str:
    url = make_url(MigratorSettings().database_migrator_url.get_secret_value())  # type: ignore[call-arg]
    return url.set(database=f"{url.database}_test").render_as_string(hide_password=False)


def migrate_test_db() -> None:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.attributes["database_url"] = _migrator_test_url()
    cfg.attributes["skip_logging"] = True
    command.upgrade(cfg, "head")


def settings_for_tests(**update: object) -> Settings:
    """The laptop/CI settings, pointed at `cashflow_test` and Redis database 15."""
    base = load_settings()
    url = make_url(base.database_url.get_secret_value())
    url = url.set(database=f"{url.database}_test")
    values = {
        "database_url": SecretStr(url.render_as_string(hide_password=False)),
        "redis_url": SecretStr(REDIS_TEST_URL),
        # The laptop .env holds real provider keys; tests never call a real model.
        "anthropic_api_key": None,
        "openai_api_key": None,
        "openrouter_api_key": None,  # ADR-031: the laptop .env holds an OpenRouter key too
        # ...nor export spans: the laptop .env points at Jaeger, which a test run doesn't start.
        "otel_exporter_otlp_endpoint": None,
        # ...nor reach a real Salesforce org (4.0): the laptop .env may hold its app's keys.
        "sf_client_id": None,
        "sf_client_secret": None,
        "sf_seed_client_id": None,
        "sf_seed_client_secret": None,
    } | update
    return base.model_copy(update=values)


@asynccontextmanager
async def running_app(**settings: object) -> AsyncIterator[FastAPI]:
    app = create_app(settings_for_tests(**settings))
    async with app.router.lifespan_context(app):
        yield app


def client(app: FastAPI, ip: str = "203.0.113.10") -> httpx2.AsyncClient:
    # https: the refresh cookie is Secure, so the client only sends it over https.
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app, client=(ip, 50000)), base_url="https://testserver"
    )


def bearer(app: FastAPI, user_id: uuid.UUID, tenant_id: uuid.UUID, role: Role) -> dict[str, str]:
    """An Authorization header for a user, signed by the app's own key (no login needed)."""
    token = app.state.token_issuer.issue_access_token(
        user_id=user_id, tenant_id=tenant_id, role=role, now=dt.datetime.now(dt.UTC)
    )
    return {"Authorization": f"Bearer {token}"}


async def sql(app: FastAPI, tenant_id: uuid.UUID, statement: str, **params: object) -> object:
    """One scalar from one statement, inside the tenant's transaction."""
    async with tenant_transaction(app.state.sessionmaker, tenant_id) as s:
        return (await s.execute(text(statement), params)).scalar_one()


@contextmanager
def as_owner(tenant_id: uuid.UUID) -> Iterator[Connection]:
    """One transaction as `cashflow_migrator`, the table owner (FORCE RLS binds it too, so
    the tenant is set). For tests that play the insider: the app role can't do any of this."""
    engine = create_engine(_migrator_test_url())
    try:
        with engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)}
            )
            yield conn
    finally:
        engine.dispose()


def purge_audit(tenant_id: uuid.UUID) -> None:
    """Test cleanup only. The audit log refuses DELETE for everyone; the owner switches the
    trigger off for one transaction (offboarding a real tenant is the same, as a runbook)."""
    with as_owner(tenant_id) as conn:
        conn.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only"))
        conn.execute(text("DELETE FROM audit_log WHERE tenant_id = :t"), {"t": tenant_id})
        conn.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only"))


async def register_corpus_accounts(app: FastAPI, tenant_id: uuid.UUID) -> None:
    """The demo seller's three bank accounts (`master_data.json`), so the corpus statements
    load (2.4c: a statement for an unregistered account is refused)."""
    master = json.loads((REPO_ROOT / "corpus" / "master_data.json").read_text(encoding="utf-8"))
    async with tenant_transaction(app.state.sessionmaker, tenant_id) as s:
        for account in master["tenant"]["bank_accounts"]:
            await register_bank_account(s, tenant_id, account["iban"])


async def drop_tenant(app: FastAPI, tenant_id: uuid.UUID, tables: tuple[str, ...]) -> None:
    """Delete one tenant's rows, children first (RLS scopes every DELETE to it)."""
    purge_audit(tenant_id)
    async with tenant_transaction(app.state.sessionmaker, tenant_id) as s:
        if "customers" in tables:
            # 3.6: the corpus has a customer group; a parent can't go before its child
            # (RESTRICT), so the links go first.
            await s.execute(text("UPDATE customers SET parent_customer_id = NULL"))
        for table in (*tables, "tenant_bank_accounts", "tenants"):
            await s.execute(text(f"DELETE FROM {table}"))  # noqa: S608  (fixed table names)


# ---------------------------------------------------------------- staff sign-in (P3-22a)
def next_mfa_step(app: FastAPI) -> dt.datetime:
    """Moves the staff MFA clock one 30-second step on and returns it: a step is accepted
    once per person (RFC 6238 section 5.2), so each sign-in in a test needs a new one."""
    previous: dt.datetime = getattr(app.state, "test_mfa_time", dt.datetime.now(dt.UTC))
    now = previous + dt.timedelta(seconds=30)
    app.state.test_mfa_time = now
    app.state.platform_mfa.clock = lambda: now
    return now


def staff_secrets(app: FastAPI) -> dict[str, bytes]:
    """The authenticator app of each staff member the test enrolled (e-mail -> secret)."""
    found: dict[str, bytes] | None = getattr(app.state, "test_staff_secrets", None)
    if found is None:
        found = {}
        app.state.test_staff_secrets = found
    return found


async def staff_sign_in(
    app: FastAPI,
    c: httpx2.AsyncClient,
    email: str,
    password: str | None = None,
    *,
    challenge: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Password (or the setup's challenge) -> enrol the first time, else a TOTP code ->
    the staff Authorization header. The client keeps the platform refresh cookie."""
    if challenge is None:
        r = await c.post("/api/v1/platform/auth/login", json={"email": email, "password": password})
        assert r.status_code == 200, r.text
        challenge = r.json()
    token = str(challenge["mfa_token"])
    if challenge["next_step"] == "enrol":
        r = await c.post("/api/v1/platform/auth/mfa/enrol/start", json={"mfa_token": token})
        assert r.status_code == 200, r.text
        staff_secrets(app)[email] = totp.from_base32(r.json()["secret"])
        path = "enrol/confirm"
    else:
        path = "verify"
    code = totp.totp(staff_secrets(app)[email], next_mfa_step(app).timestamp())
    r = await c.post(f"/api/v1/platform/auth/mfa/{path}", json={"mfa_token": token, "code": code})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
