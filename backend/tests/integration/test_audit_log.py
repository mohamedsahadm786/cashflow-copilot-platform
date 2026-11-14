"""The hash-chained audit log against Postgres (docs/BLUEPRINT.md 5.7, 19).

Three layers, each tested: the app role can't edit or delete; the trigger refuses even the
table owner; and when an insider switches the trigger off and edits anyway, `verify_chain`
names the exact row. Then where the chain stops helping (a whole rewritten tail), and why an
external anchor is needed for that.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from cashflow.audit import log as audit
from cashflow.db.enums import ActorType, Role
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    REDIS_TEST_URL,
    as_owner,
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
)

pytestmark = pytest.mark.integration
Tenant = tuple[uuid.UUID, dict[str, uuid.UUID]]  # (tenant id, user ids by name)


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    async with running_app() as app:
        yield app
    await r.aclose()


async def _new_tenant(app: FastAPI) -> Tenant:
    tid = uuid.uuid4()
    users = {}
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"au-{uuid.uuid4().hex[:8]}"},
        )
        for name, role in (("omar", "controller"), ("priya", "analyst"), ("admin", "tenant_admin")):
            users[name] = (
                await s.execute(
                    text(
                        "INSERT INTO users (tenant_id, email, display_name, role)"
                        " VALUES (:t, :e, :n, :r) RETURNING id"
                    ),
                    {"t": tid, "e": f"{name}@example.ae", "n": name, "r": role},
                )
            ).scalar_one()
    return tid, users


@pytest.fixture
async def tenant(app: FastAPI) -> AsyncIterator[Tenant]:
    t = await _new_tenant(app)
    yield t
    await drop_tenant(app, t[0], ("approval_limits", "users"))


async def _write(app: FastAPI, tid: uuid.UUID, n: int, **details: object) -> list[int]:
    seqs = []
    for i in range(n):
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            row = await audit.append(
                s,
                tenant_id=tid,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="test.event",
                subject_type="test",
                details={"n": i, "amount": f"{1000 + i}.00", **details},
            )
            seqs.append(row.seq)
    return seqs


async def _verify(app: FastAPI, tid: uuid.UUID) -> audit.ChainReport:
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        return await audit.verify_chain(s, tid)


def _tamper(tid: uuid.UUID, sql: str, **params: object) -> None:
    """The insider: the table owner switches the trigger off, changes history, switches it on."""
    with as_owner(tid) as conn:
        conn.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only"))
        conn.execute(text(sql), params)
        conn.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only"))


# ================================================================== the chain
async def test_rows_chain_from_genesis(app: FastAPI, tenant: Tenant) -> None:
    tid, _ = tenant
    await _write(app, tid, 3)
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        rows = (await s.execute(text("SELECT prev_hash, hash FROM audit_log ORDER BY seq"))).all()
    assert rows[0].prev_hash == audit.GENESIS
    assert rows[1].prev_hash == rows[0].hash and rows[2].prev_hash == rows[1].hash
    report = await _verify(app, tid)
    assert (report.ok, report.rows_checked, report.head_hash) == (True, 3, rows[2].hash)


async def test_arabic_details_survive_the_round_trip(app: FastAPI, tenant: Tenant) -> None:
    tid, _ = tenant
    await _write(app, tid, 2, customer="مؤسسة النور الطبية")
    assert (await _verify(app, tid)).ok


async def test_parallel_writers_never_fork_the_chain(app: FastAPI, tenant: Tenant) -> None:
    tid, _ = tenant

    async def one(i: int) -> None:
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await audit.append(
                s,
                tenant_id=tid,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="test.parallel",
                subject_type="test",
                details={"i": i},
            )

    await asyncio.gather(*(one(i) for i in range(20)))
    report = await _verify(app, tid)
    assert (report.ok, report.rows_checked) == (True, 20)


async def test_each_tenant_has_its_own_chain(app: FastAPI, tenant: Tenant) -> None:
    a, _ = tenant
    b, _ = await _new_tenant(app)
    try:
        for _ in range(3):
            await _write(app, a, 1)
            await _write(app, b, 1)
        ra, rb = await _verify(app, a), await _verify(app, b)
        assert (ra.ok, ra.rows_checked, rb.ok, rb.rows_checked) == (True, 3, True, 3)
        async with tenant_transaction(app.state.sessionmaker, a) as s:
            tenants = (await s.execute(text("SELECT DISTINCT tenant_id FROM audit_log"))).scalars()
            assert list(tenants) == [a]  # RLS: B's rows are invisible
    finally:
        await drop_tenant(app, b, ("users",))


# ================================================================== layer 1: the app role
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE audit_log SET action = 'x'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
    ],
)
async def test_app_role_cannot_change_history(app: FastAPI, tenant: Tenant, sql: str) -> None:
    tid, _ = tenant
    await _write(app, tid, 1)
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await s.execute(text(sql))
    assert (await _verify(app, tid)).rows_checked == 1


# ================================================================== layer 2: the trigger
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE audit_log SET action = 'x'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
    ],
)
async def test_even_the_owner_is_refused_by_the_trigger(
    app: FastAPI, tenant: Tenant, sql: str
) -> None:
    tid, _ = tenant
    await _write(app, tid, 1)
    with pytest.raises(DBAPIError, match="append-only"), as_owner(tid) as conn:
        conn.execute(text(sql))


# ======================================== layer 3: the chain catches the insider
async def test_edited_row_is_named_exactly(app: FastAPI, tenant: Tenant) -> None:
    """The phase 1.5 proof: change one amount in row 2 of 4."""
    tid, _ = tenant
    seqs = await _write(app, tid, 4)
    _tamper(
        tid,
        "UPDATE audit_log SET details = jsonb_set(details, '{amount}', '\"1.00\"') WHERE seq = :s",
        s=seqs[1],
    )
    report = await _verify(app, tid)
    assert (report.ok, report.broken_at_seq, report.reason) == (
        False,
        seqs[1],
        "the row's content was changed",
    )
    assert report.rows_checked == 1  # row 1 was still fine


async def test_deleted_row_breaks_the_next_link(app: FastAPI, tenant: Tenant) -> None:
    tid, _ = tenant
    seqs = await _write(app, tid, 4)
    _tamper(tid, "DELETE FROM audit_log WHERE seq = :s", s=seqs[1])
    report = await _verify(app, tid)
    assert (report.ok, report.broken_at_seq) == (False, seqs[2])
    assert report.reason is not None and report.reason.startswith("prev_hash does not match")


async def test_edit_with_a_recomputed_hash_is_still_caught(app: FastAPI, tenant: Tenant) -> None:
    """A smarter insider also fixes the edited row's own hash: the next row gives it away."""
    tid, _ = tenant
    seqs = await _write(app, tid, 3)
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        row = (
            await s.execute(text("SELECT * FROM audit_log WHERE seq = :s"), {"s": seqs[1]})
        ).one()
    content = {
        "tenant_id": str(tid),
        "occurred_at": row.occurred_at.isoformat(timespec="microseconds"),
        "actor_type": "system",
        "actor_id": None,
        "action": "test.event",
        "subject_type": "test",
        "subject_id": None,
        "details": {**row.details, "amount": "1.00"},
    }
    forged = audit.chain_hash(row.prev_hash, content)
    _tamper(
        tid,
        "UPDATE audit_log SET details = jsonb_set(details, '{amount}', '\"1.00\"'),"
        " hash = :h WHERE seq = :s",
        h=forged,
        s=seqs[1],
    )
    report = await _verify(app, tid)
    assert (report.ok, report.broken_at_seq) == (False, seqs[2])


async def test_a_rewritten_tail_needs_an_external_anchor(app: FastAPI, tenant: Tenant) -> None:
    """Honest limit: an insider who recomputes *every* later row leaves a valid-looking chain.
    Only a copy of the head hash kept outside their reach (the S3 archive) shows it."""
    tid, _ = tenant
    seqs = await _write(app, tid, 2)
    anchored = (await _verify(app, tid)).head_hash  # what the archive would have stored
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        last = (
            await s.execute(text("SELECT * FROM audit_log WHERE seq = :s"), {"s": seqs[1]})
        ).one()
    content = {
        "tenant_id": str(tid),
        "occurred_at": last.occurred_at.isoformat(timespec="microseconds"),
        "actor_type": "system",
        "actor_id": None,
        "action": "test.event",
        "subject_type": "test",
        "subject_id": None,
        "details": {**last.details, "amount": "1.00"},
    }
    _tamper(
        tid,
        "UPDATE audit_log SET details = jsonb_set(details, '{amount}', '\"1.00\"'),"
        " hash = :h WHERE seq = :s",
        h=audit.chain_hash(last.prev_hash, content),
        s=seqs[1],
    )
    report = await _verify(app, tid)
    assert report.ok is True  # the chain alone can't tell
    assert report.head_hash != anchored  # the anchor can


# ================================================================== what gets audited, over HTTP
async def test_actions_leave_audit_rows_and_auditors_can_read_them(
    app: FastAPI, tenant: Tenant
) -> None:
    tid, users = tenant
    admin = bearer(app, users["admin"], tid, Role.TENANT_ADMIN)
    omar = bearer(app, users["omar"], tid, Role.CONTROLLER)
    priya = bearer(app, users["priya"], tid, Role.ANALYST)
    limits = {
        "limits": [
            {"role": "analyst", "action_type": "payment_allocation", "max_amount": "25000.00"}
        ]
    }
    async with client(app) as c:
        put = await c.put("/api/v1/approval-limits", headers=admin, json=limits)
        assert put.status_code == 200, put.text
        listed = await c.get("/api/v1/audit", headers=omar)
        verified = await c.get("/api/v1/audit/verify", headers=omar)
        refused = await c.get("/api/v1/audit", headers=priya)
    assert listed.status_code == 200, listed.text
    (entry,) = listed.json()["entries"]
    assert entry["action"] == "approval_limits.replaced"
    assert entry["actor_id"] == str(users["admin"])
    assert entry["details"]["before"] == [] and len(entry["details"]["after"]) == 1
    assert verified.json() | {"head_hash": None} == {
        "ok": True,
        "rows_checked": 1,
        "broken_at_seq": None,
        "reason": None,
        "head_hash": None,
    }
    assert refused.status_code == 403


async def test_audit_list_pages_with_a_cursor(app: FastAPI, tenant: Tenant) -> None:
    tid, users = tenant
    seqs = await _write(app, tid, 5)
    omar = bearer(app, users["omar"], tid, Role.CONTROLLER)
    async with client(app) as c:
        page1 = (await c.get("/api/v1/audit?limit=2", headers=omar)).json()
        page2 = (
            await c.get(
                f"/api/v1/audit?limit=2&before_seq={page1['next_before_seq']}", headers=omar
            )
        ).json()
    assert [e["seq"] for e in page1["entries"]] == seqs[:-3:-1]
    assert [e["seq"] for e in page2["entries"]] == [seqs[2], seqs[1]]
