"""Connect a tenant's Odoo from the app (6.6c, ADR-043): test, save, sync now, disconnect.

The UI's Settings -> Connections -> Odoo calls these through `api/connections.py`:

**Test** (nothing stored): the URL passes the SSRF guard (`security/egress.py`), then four
JSON-2 calls with the given database and API key: who am I (`res.users.context_get`), my login,
and whether I can READ customers (`res.partner`) and customer invoices (`account.move`):
what the sync needs. Each failure becomes one code the UI explains:

    unreachable     no answer (DNS, refused, timeout) or Odoo 5xx / 429
    bad_key         HTTP 401: the API key is wrong or revoked
    wrong_database  HTTP 404 / Odoo's "database not found": the database name is wrong
    missing_rights  HTTP 403 / odoo.exceptions.AccessError: the user may not read them
    refused         any other 4xx (the HTTP status and Odoo's exception NAME only)

Odoo's own message and traceback are never shown or logged (they can hold record data), and
the API key never appears in any message. Assumed, not verified against a live Odoo in 6.6c:
which status Odoo 19 returns for an unknown database (404 is what its database router answers
for a missing db); the fallback `refused` is still a clear answer.

**Save**: the test runs again (nothing stored if it fails), then one transaction: the
tenant's Odoo connection (one per tenant: created, or updated on a reconnect) with the API key
sealed by the tenant's KMS context (`seal()`; never returned to the browser again), status
active, config {url, database, login}, audit `connection.connected` by the admin.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import httpx2
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.connectors.odoo.client import OdooClient
from cashflow.db.enums import ActorType, ConnectionKind, ConnectionStatus
from cashflow.db.models.integrations import Connection
from cashflow.security.envelope import Kms, context_for, seal
from cashflow.sync.connections import create_connection
from cashflow.tenancy.context import tenant_transaction

MESSAGES = {
    "unreachable": "Odoo didn't answer at that address. Check the URL and that the server is up.",
    "bad_key": "Odoo refused the API key. Create a new key for the integration user and paste it.",
    "wrong_database": "Odoo has no database with that name. Check the database name.",
    "missing_rights": (
        "The Odoo user can't read customers and invoices. Give it the Invoicing / Accounting"
        " 'Billing' or read access."
    ),
    "refused": "Odoo refused the request.",
}


@dataclass(frozen=True, slots=True)
class OdooCheck:
    ok: bool
    code: str | None  # None when ok
    message: str
    login: str | None = None


def _code(exc: PermanentConnectorError) -> str:
    text = str(exc)
    if "HTTP 401" in text:
        return "bad_key"
    if "HTTP 404" in text or "Database" in text or "KeyError" in text:
        return "wrong_database"
    if "HTTP 403" in text or "AccessError" in text:
        return "missing_rights"
    return "refused"


async def test_odoo(
    url: str,
    database: str,
    api_key: str,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> OdooCheck:
    """The four calls above. Never raises for an Odoo answer: returns the check."""
    client = OdooClient(url, database, api_key, transport=transport)
    try:
        context = await client.call("res.users", "context_get")
        uid = context.get("uid") if isinstance(context, dict) else None
        if not isinstance(uid, int):
            return OdooCheck(False, "refused", MESSAGES["refused"] + " (no user in its answer)")
        rows = await client.search_read("res.users", [["id", "=", uid]], ["login"])
        login = str(rows[0]["login"]) if rows else str(uid)
        await client.call("res.partner", "search_count", domain=[["customer_rank", ">", 0]])
        await client.call(
            "account.move", "search_count", domain=[["move_type", "=", "out_invoice"]]
        )
    except TransientConnectorError:
        return OdooCheck(False, "unreachable", MESSAGES["unreachable"])
    except PermanentConnectorError as exc:
        code = _code(exc)
        detail = str(exc).split(": ", 1)[-1] if code == "refused" else ""
        return OdooCheck(False, code, f"{MESSAGES[code]} {detail}".strip())
    except (ValueError, KeyError, TypeError):  # a 200 that isn't Odoo's JSON
        return OdooCheck(False, "refused", MESSAGES["refused"] + " (not an Odoo JSON-2 answer)")
    finally:
        await client.aclose()
    return OdooCheck(True, None, f"Connected as {login}", login)


async def _odoo_row(s: AsyncSession) -> Connection | None:
    row: Connection | None = (
        await s.execute(
            select(Connection)
            .where(Connection.kind == ConnectionKind.ODOO)
            .order_by(Connection.status == ConnectionStatus.DISABLED, Connection.created_at)
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    return row


async def save_odoo(
    sm: async_sessionmaker[AsyncSession],
    kms: Kms,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    *,
    url: str,
    database: str,
    api_key: str,
    login: str,
) -> tuple[uuid.UUID, bool]:
    """Store the (already tested) connection. Returns (connection id, reconnected)."""
    config = {"url": url, "database": database, "login": login}
    async with tenant_transaction(sm, tenant_id) as s:
        existing = await _odoo_row(s)
        if existing is None:
            connection = await create_connection(
                s,
                kms,
                tenant_id=tenant_id,
                kind=ConnectionKind.ODOO,
                display_name="Odoo",
                config=config,
                secret=api_key,
            )
        else:
            connection = existing
            sealed = seal(kms, api_key, context_for(tenant_id, ConnectionKind.ODOO.value))
            connection.config = config
            connection.secret_ciphertext = sealed.ciphertext
            connection.wrapped_data_key = sealed.wrapped_data_key
            connection.kms_key_id = sealed.kms_key_id
            connection.status = ConnectionStatus.ACTIVE
            connection.last_error = connection.last_error_at = None
            # Another Odoo (a new URL or database) starts reading from the beginning.
            if existing.config.get("url") != url or existing.config.get("database") != database:
                connection.cursor = {}
            await s.flush()
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.USER,
            actor_id=actor_id,
            action="connection.connected",
            subject_type="connection",
            subject_id=connection.id,
            details={
                "provider": "odoo",
                "url": url,
                "database": database,
                "login": login,
                "reconnected": existing is not None,
            },
        )
        return connection.id, existing is not None


async def disconnect_odoo(
    sm: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, actor_id: uuid.UUID
) -> int:
    """Every Odoo connection of the tenant `disabled`, its sealed key deleted, audited. The
    synced customers and invoices stay (history); the schedules drop the ERP sync."""
    async with tenant_transaction(sm, tenant_id) as s:
        ids = (
            (
                await s.execute(
                    update(Connection)
                    .where(
                        Connection.kind == ConnectionKind.ODOO,
                        Connection.status != ConnectionStatus.DISABLED,
                    )
                    .values(
                        status=ConnectionStatus.DISABLED,
                        last_error=None,
                        last_error_at=None,
                        secret_ciphertext=None,
                        wrapped_data_key=None,
                        kms_key_id=None,
                    )
                    .returning(Connection.id)
                )
            )
            .scalars()
            .all()
        )
        for connection_id in ids:
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.USER,
                actor_id=actor_id,
                action="connection.disconnected",
                subject_type="connection",
                subject_id=connection_id,
                details={"provider": "odoo"},
            )
    return len(ids)
