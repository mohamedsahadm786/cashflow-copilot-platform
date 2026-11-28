"""The tenant admin's bank accounts API (phase 2.4d), against Postgres.

Register (with spaces, as people type it) → listed → the same IBAN again → 200, one row; a bad
IBAN → 422; an analyst can't see or change the list; another tenant can't remove it; removing
it → audited, and a statement for it is refused again (2.4c); an account that statements were
loaded for can't be removed (409, 3.7b).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from cashflow.bankfiles.accounts import UnknownBankAccountError
from cashflow.bankfiles.ingest import ingest_bank_file
from cashflow.config import REPO_ROOT
from cashflow.db.enums import ActorType, Role
from cashflow.storage.objects import MemoryObjectStore
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import bearer, client, drop_tenant, migrate_test_db, running_app

pytestmark = pytest.mark.integration

TABLES = ("outbox", "ar_tasks", "bank_lines", "bank_statements", "users")
IBAN = "AE070330000110123456001"
DAY = REPO_ROOT / "corpus" / "bank_statements" / "statement_2026-11-04.mt940"  # this IBAN


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@dataclass
class Tenant:
    app: FastAPI
    id: uuid.UUID
    users: dict[Role, uuid.UUID]

    def auth(self, role: Role) -> dict[str, str]:
        return bearer(self.app, self.users[role], self.id, role)


async def _tenant(app: FastAPI) -> Tenant:
    tid = uuid.uuid4()
    users: dict[Role, uuid.UUID] = {}
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"ba-{tid.hex[:8]}"},
        )
        for role in (Role.TENANT_ADMIN, Role.ANALYST):
            users[role] = (
                await s.execute(
                    text(
                        "INSERT INTO users (tenant_id, email, display_name, role)"
                        " VALUES (:t, :e, :e, :r) RETURNING id"
                    ),
                    {"t": tid, "e": f"{role.value}@{tid.hex[:8]}.example.com", "r": role.value},
                )
            ).scalar_one()
    return Tenant(app, tid, users)


@pytest.fixture
async def two() -> AsyncIterator[tuple[Tenant, Tenant]]:
    async with running_app() as app:
        a, b = await _tenant(app), await _tenant(app)
        yield a, b
        for t in (a, b):
            await drop_tenant(app, t.id, TABLES)


async def _load(t: Tenant) -> bool:
    try:
        result = await ingest_bank_file(
            t.app.state.sessionmaker,
            MemoryObjectStore(),
            tenant_id=t.id,
            file_name=DAY.name,
            data=DAY.read_bytes(),
            actor_type=ActorType.SYSTEM,
            actor_id=None,
        )
    except UnknownBankAccountError:
        return False
    return result.created


async def test_an_admin_registers_lists_and_removes_an_account(
    two: tuple[Tenant, Tenant],
) -> None:
    a, _ = two
    async with client(a.app) as c:
        admin = a.auth(Role.TENANT_ADMIN)
        spaced = "ae07 0330 0001 1012 3456 001"
        r = await c.post("/api/v1/bank-accounts", headers=admin, json={"iban": spaced})
        assert r.status_code == 201, r.text
        assert r.json()["iban"] == IBAN
        account_id = r.json()["id"]

        again = await c.post("/api/v1/bank-accounts", headers=admin, json={"iban": IBAN})
        assert again.status_code == 200 and again.json()["id"] == account_id

        listed = await c.get("/api/v1/bank-accounts", headers=admin)
        assert [x["iban"] for x in listed.json()["accounts"]] == [IBAN]

        gone = await c.delete(f"/api/v1/bank-accounts/{account_id}", headers=admin)
        assert gone.status_code == 204
        assert (await c.get("/api/v1/bank-accounts", headers=admin)).json()["accounts"] == []
    assert not await _load(a)  # removed: its statements are refused again (2.4c)

    async with tenant_transaction(a.app.state.sessionmaker, a.id) as s:
        actions = (
            await s.execute(
                text(
                    "SELECT action, details->>'account' FROM audit_log"
                    " WHERE subject_type = 'bank_account' ORDER BY seq"
                )
            )
        ).all()
    assert [tuple(x) for x in actions] == [
        ("bank_account.registered", "AE07…6001"),
        ("bank_account.removed", "AE07…6001"),
    ]


async def test_an_account_with_statements_cannot_be_removed(two: tuple[Tenant, Tenant]) -> None:
    a, _ = two
    async with client(a.app) as c:
        admin = a.auth(Role.TENANT_ADMIN)
        r = await c.post("/api/v1/bank-accounts", headers=admin, json={"iban": IBAN})
        assert await _load(a)  # registered: the statement loads
        refused = await c.delete(f"/api/v1/bank-accounts/{r.json()['id']}", headers=admin)
        assert refused.status_code == 409, refused.text
        assert refused.json()["type"] == "https://cashflow.ae/errors/bank-account-in-use"
        assert "AE07…6001" in refused.json()["detail"]
        listed = await c.get("/api/v1/bank-accounts", headers=admin)
        assert [x["iban"] for x in listed.json()["accounts"]] == [IBAN]  # still there
    async with tenant_transaction(a.app.state.sessionmaker, a.id) as s:
        removed = await s.scalar(
            text("SELECT count(*) FROM audit_log WHERE action = 'bank_account.removed'")
        )
    assert removed == 0


async def test_a_bad_iban_is_refused(two: tuple[Tenant, Tenant]) -> None:
    a, _ = two
    async with client(a.app) as c:
        r = await c.post(
            "/api/v1/bank-accounts",
            headers=a.auth(Role.TENANT_ADMIN),
            json={"iban": "1234 5678 9012 3456"},
        )
    assert r.status_code == 422
    assert r.json()["type"] == "https://cashflow.ae/errors/invalid-iban"


async def test_an_analyst_can_neither_see_nor_change_the_list(two: tuple[Tenant, Tenant]) -> None:
    a, _ = two
    async with client(a.app) as c:
        analyst = a.auth(Role.ANALYST)
        assert (await c.get("/api/v1/bank-accounts", headers=analyst)).status_code == 403
        post = await c.post("/api/v1/bank-accounts", headers=analyst, json={"iban": IBAN})
        assert post.status_code == 403
    assert not await _load(a)  # nothing was registered


async def test_another_tenant_cannot_remove_it(two: tuple[Tenant, Tenant]) -> None:
    a, b = two
    async with client(a.app) as c:
        r = await c.post(
            "/api/v1/bank-accounts", headers=a.auth(Role.TENANT_ADMIN), json={"iban": IBAN}
        )
        account_id = r.json()["id"]
        theirs = await c.delete(
            f"/api/v1/bank-accounts/{account_id}", headers=b.auth(Role.TENANT_ADMIN)
        )
        assert theirs.status_code == 404  # RLS: it doesn't exist for tenant B
        assert not (await c.get("/api/v1/bank-accounts", headers=b.auth(Role.TENANT_ADMIN))).json()[
            "accounts"
        ]
    assert await _load(a)  # still registered for A
