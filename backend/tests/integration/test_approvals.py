"""Approval limits, the two-step flow and maker-checker, over HTTP (docs/BLUEPRINT.md 7).

One tenant with the default limits (analyst 25,000 · controller 250,000 for payments) and
two people per role, so "a different person" can be tested: Priya and Noura (analysts),
Omar and Sara (controllers), an admin and Rashid (viewer). Each test builds the payment
proposals it needs (one bank line split over one or more invoices).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text

from cashflow.auth.approvals import seed_default_limits
from cashflow.auth.permissions import ROLE_PERMISSIONS, Permission
from cashflow.db.enums import Role
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    REDIS_TEST_URL,
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
)

pytestmark = pytest.mark.integration

CHILD_TABLES = (
    "outbox",
    "idempotency_keys",
    "approvals",
    "ar_tasks",
    "payment_allocations",
    "bank_lines",
    "bank_statements",
    "invoices",
    "customers",
    "dual_approval_rules",
    "approval_limits",
    "users",
)
PEOPLE = {
    "priya": Role.ANALYST,
    "noura": Role.ANALYST,
    "omar": Role.CONTROLLER,
    "sara": Role.CONTROLLER,
    "admin": Role.TENANT_ADMIN,
    "rashid": Role.VIEWER,
}


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    async with running_app() as app:
        yield app
    await r.flushdb()
    await r.aclose()


@dataclass
class Shop:
    app: FastAPI
    tenant_id: uuid.UUID
    users: dict[str, uuid.UUID]
    customer_id: uuid.UUID
    statement_id: uuid.UUID
    counter: int = 0

    def auth(self, who: str) -> dict[str, str]:
        return bearer(self.app, self.users[who], self.tenant_id, PEOPLE[who])

    async def proposal(self, *amounts: str, status: str = "pending_review") -> uuid.UUID:
        """One bank line paying `amounts` across that many invoices, as one proposal."""
        proposal_id = uuid.uuid4()
        total = sum(Decimal(a) for a in amounts)
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            self.counter += 1
            line_id = (
                await s.execute(
                    text(
                        "INSERT INTO bank_lines (tenant_id, statement_id, line_no, value_date,"
                        " amount, direction, status, unapplied_amount)"
                        " VALUES (:t, :st, :n, '2026-11-10', :a, 'credit', 'review', :a)"
                        " RETURNING id"
                    ),
                    {"t": self.tenant_id, "st": self.statement_id, "n": self.counter, "a": total},
                )
            ).scalar_one()
            for i, amount in enumerate(amounts):
                number = f"INV-{self.counter}-{i}"
                invoice_id = (
                    await s.execute(
                        text(
                            "INSERT INTO invoices (tenant_id, customer_id, erp_id, number,"
                            " issue_date, due_date, total_amount, open_amount)"
                            " VALUES (:t, :c, :n, :n, '2026-10-01', '2026-11-01', :a, :a)"
                            " RETURNING id"
                        ),
                        {"t": self.tenant_id, "c": self.customer_id, "n": number, "a": amount},
                    )
                ).scalar_one()
                await s.execute(
                    text(
                        "INSERT INTO payment_allocations (tenant_id, bank_line_id, invoice_id,"
                        " proposal_id, amount, confidence, method, reason, status)"
                        " VALUES (:t, :l, :i, :p, :a, 0.9, 'ai:llm', 'test', :s)"
                    ),
                    {
                        "t": self.tenant_id,
                        "l": line_id,
                        "i": invoice_id,
                        "p": proposal_id,
                        "a": Decimal(amount),
                        "s": status,
                    },
                )
        return proposal_id

    async def status(self, proposal_id: uuid.UUID) -> list[str]:
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            rows = await s.execute(
                text("SELECT DISTINCT status FROM payment_allocations WHERE proposal_id = :p"),
                {"p": proposal_id},
            )
            return sorted(rows.scalars().all())

    async def rows(self, query: str, **params: object) -> list[dict[str, Any]]:
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            result = await s.execute(text(query), params)
            return [dict(r) for r in result.mappings().all()]


async def _new_shop(app: FastAPI, slug: str) -> Shop:
    tid = uuid.uuid4()
    users: dict[str, uuid.UUID] = {}
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:id, :s, :s)"),
            {"id": tid, "s": slug},
        )
        for name, role in PEOPLE.items():
            users[name] = (
                await s.execute(
                    text(
                        "INSERT INTO users (tenant_id, email, display_name, role)"
                        " VALUES (:t, :e, :n, :r) RETURNING id"
                    ),
                    {"t": tid, "e": f"{name}@example.ae", "n": name, "r": role.value},
                )
            ).scalar_one()
        await seed_default_limits(s, tid)
        customer_id = (
            await s.execute(
                text(
                    "INSERT INTO customers (tenant_id, erp_id, name, name_normalised,"
                    " payment_terms_days) VALUES (:t, 'C1', 'Al Noor', 'al noor', 30)"
                    " RETURNING id"
                ),
                {"t": tid},
            )
        ).scalar_one()
        statement_id = (
            await s.execute(
                text(
                    "INSERT INTO bank_statements (tenant_id, file_name, file_sha256, object_key,"
                    " format, account_iban, statement_date, opening_balance, closing_balance,"
                    " line_count) VALUES (:t, 'st.sta', :h, 'k', 'mt940',"
                    " 'AE070331234567890123456', '2026-11-10', 0, 0, 0) RETURNING id"
                ),
                {"t": tid, "h": uuid.uuid4().hex * 2},
            )
        ).scalar_one()
    return Shop(app, tid, users, customer_id, statement_id)


@pytest.fixture
async def shop(app: FastAPI) -> AsyncIterator[Shop]:
    a = await _new_shop(app, f"shop-{uuid.uuid4().hex[:8]}")
    yield a
    await drop_tenant(app, a.tenant_id, CHILD_TABLES)


async def _decide(
    c: httpx2.AsyncClient,
    shop: Shop,
    who: str,
    proposal_id: uuid.UUID,
    action: str = "approve",
    *,
    key: str | None = None,
    body: dict[str, Any] | None = None,
) -> httpx2.Response:
    headers = shop.auth(who) | {"Idempotency-Key": key or uuid.uuid4().hex}
    return await c.post(f"/api/v1/proposals/{proposal_id}/{action}", headers=headers, json=body)


def _problem(r: httpx2.Response, status: int, slug: str) -> None:
    assert r.status_code == status, r.text
    assert r.json()["type"] == f"https://cashflow.ae/errors/{slug}", r.text


# ================================================================== the limit boundary
async def test_exactly_the_limit_is_one_final_approval(shop: Shop) -> None:
    p = await shop.proposal("25000.00")
    async with client(shop.app) as c:
        r = await _decide(c, shop, "priya", p)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["outcome"], body["step"], body["is_final"]) == ("approved", 1, True)
    # A final approval moves the money in the same transaction (1.9).
    assert await shop.status(p) == ["applied"]
    assert body["applied"] == {"total": "25000.00", "unapplied_left": "0.00", "task_id": None}
    (row,) = await shop.rows(
        "SELECT DISTINCT approved_by FROM payment_allocations WHERE proposal_id = :p", p=p
    )
    assert row["approved_by"] == shop.users["priya"]


async def test_one_fils_over_needs_a_controller(shop: Shop) -> None:
    p = await shop.proposal("25000.01")
    async with client(shop.app) as c:
        r = await _decide(c, shop, "priya", p)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "awaiting_controller"
    assert (body["step"], body["is_final"], body["needs_role"]) == (1, False, "controller")
    assert await shop.status(p) == ["awaiting_controller"]


# ================================================================== the Al Noor story
async def test_al_noor_78500_two_steps_two_people(shop: Shop) -> None:
    """One AED 78,500 payment for two invoices (50,000 + 28,500), as in lesson 05c."""
    p = await shop.proposal("50000.00", "28500.00")
    async with client(shop.app) as c:
        step1 = await _decide(c, shop, "priya", p)
        assert step1.json()["outcome"] == "awaiting_controller", step1.text

        # Priya can't finish it herself (maker-checker)...
        _problem(await _decide(c, shop, "priya", p), 403, "maker-checker")
        # ...and a second analyst can't either: two small limits don't add up.
        r = await _decide(c, shop, "noura", p)
        _problem(r, 403, "approval-limit")
        assert r.json()["detail"] == "78,500.00 AED > 25,000.00 AED for analyst"

        step2 = await _decide(c, shop, "omar", p)
    assert step2.status_code == 200, step2.text
    assert (step2.json()["outcome"], step2.json()["step"], step2.json()["is_final"]) == (
        "approved",
        2,
        True,
    )
    assert await shop.status(p) == ["applied"]  # both invoices' rows moved together
    assert step2.json()["applied"]["total"] == "78500.00"
    decisions = await shop.rows(
        "SELECT user_id, role, step, is_final, amount FROM approvals"
        " WHERE subject_id = :p ORDER BY step",
        p=p,
    )
    assert [(d["user_id"], d["role"], d["step"], d["is_final"]) for d in decisions] == [
        (shop.users["priya"], "analyst", 1, False),
        (shop.users["omar"], "controller", 2, True),
    ]
    assert {d["amount"] for d in decisions} == {Decimal("78500.00")}
    trail = await shop.rows(
        "SELECT action, actor_id FROM audit_log WHERE subject_id = :p ORDER BY seq", p=p
    )
    assert [(t["action"], t["actor_id"]) for t in trail] == [
        ("payment_proposal.approved_step1", shop.users["priya"]),
        ("payment_proposal.approved", shop.users["omar"]),
        ("payment_proposal.applied", shop.users["omar"]),  # the money moved with it (1.9)
    ]
    (row,) = await shop.rows(
        "SELECT DISTINCT approved_by FROM payment_allocations WHERE proposal_id = :p", p=p
    )
    assert row["approved_by"] == shop.users["omar"]  # the final approver


async def test_controller_alone_approves_within_their_limit(shop: Shop) -> None:
    p = await shop.proposal("50000.00", "28500.00")
    async with client(shop.app) as c:
        r = await _decide(c, shop, "omar", p)
    assert (r.json()["outcome"], r.json()["step"]) == ("approved", 1)


async def test_above_every_limit_becomes_a_manual_task(shop: Shop) -> None:
    p = await shop.proposal("400000.00")
    async with client(shop.app) as c:
        r = await _decide(c, shop, "priya", p)
    assert r.status_code == 200, r.text
    assert r.json()["outcome"] == "needs_manual_action"
    assert await shop.status(p) == ["needs_manual_action"]
    (task,) = await shop.rows(
        "SELECT * FROM ar_tasks WHERE id = :t", t=uuid.UUID(r.json()["task_id"])
    )
    assert task["kind"] == "manual_action" and task["assignee_role"] == "controller"
    assert task["details"]["subject_id"] == str(p)
    assert "400,000.00 AED" in task["title"]
    assert await shop.rows("SELECT 1 FROM approvals WHERE subject_id = :p", p=p) == []
    (trail,) = await shop.rows("SELECT action FROM audit_log WHERE subject_id = :p", p=p)
    assert trail["action"] == "payment_proposal.needs_manual_action"
    # 5.1 (outbox review): the move out of the queue is announced, in the same transaction.
    (event,) = await shop.rows(
        "SELECT tenant_id, event_type, partition_key, schema_version, payload FROM outbox"
        " WHERE aggregate_id = :p",
        p=p,
    )
    assert event["event_type"] == "ar.approval.needs_manual_action"
    assert event["tenant_id"] == shop.tenant_id and event["schema_version"] == 1
    assert event["partition_key"] == f"{shop.tenant_id}:{p}"
    assert event["payload"]["task_id"] == r.json()["task_id"]
    assert event["payload"]["amount"] == "400000.00"
    assert event["payload"]["raised_by"] == str(shop.users["priya"])
    # It has left the queue: nobody can approve it any more.
    async with client(shop.app) as c:
        _problem(await _decide(c, shop, "omar", p), 409, "not-reviewable")


# ================================================================== who may decide
async def test_viewer_is_refused_by_the_permission_check(shop: Shop) -> None:
    p = await shop.proposal("100.00")
    async with client(shop.app) as c:
        _problem(await _decide(c, shop, "rashid", p), 403, "forbidden")


async def test_tenant_admin_has_no_limit_until_the_tenant_gives_one(shop: Shop) -> None:
    p = await shop.proposal("100.00")
    async with client(shop.app) as c:
        _problem(await _decide(c, shop, "admin", p), 403, "no-approval-right")
        current = (await c.get("/api/v1/approval-limits", headers=shop.auth("admin"))).json()
        current["limits"].append(
            {"role": "tenant_admin", "action_type": "payment_allocation", "max_amount": "1000.00"}
        )
        put = await c.put("/api/v1/approval-limits", headers=shop.auth("admin"), json=current)
        assert put.status_code == 200, put.text
        r = await _decide(c, shop, "admin", p)
    assert r.json()["outcome"] == "approved"


async def test_other_tenants_proposal_is_not_found(app: FastAPI, shop: Shop) -> None:
    other = await _new_shop(app, f"other-{uuid.uuid4().hex[:8]}")
    try:
        p = await other.proposal("100.00")
        async with client(app) as c:
            _problem(await _decide(c, shop, "omar", p), 404, "not-found")
        assert await other.status(p) == ["pending_review"]
    finally:
        await drop_tenant(app, other.tenant_id, CHILD_TABLES)


async def test_unknown_and_finished_items(shop: Shop) -> None:
    done = await shop.proposal("100.00", status="approved")
    async with client(shop.app) as c:
        _problem(await _decide(c, shop, "omar", uuid.uuid4()), 404, "not-found")
        _problem(await _decide(c, shop, "omar", done), 409, "not-reviewable")


# ================================================================== reject
async def test_reject_at_step_one_and_two(shop: Shop) -> None:
    small = await shop.proposal("90000.00")
    big = await shop.proposal("90000.00")
    async with client(shop.app) as c:
        # Anyone with a limit may reject at step 1 (it moves no money).
        r = await _decide(c, shop, "priya", small, "reject", body={"comment": "wrong customer"})
        assert (r.json()["outcome"], r.json()["step"]) == ("rejected", 1), r.text
        # At step 2 only someone whose limit covers the amount.
        await _decide(c, shop, "priya", big)
        _problem(await _decide(c, shop, "noura", big, "reject"), 403, "approval-limit")
        r2 = await _decide(c, shop, "sara", big, "reject")
    assert (r2.json()["outcome"], r2.json()["step"]) == ("rejected", 2)
    assert await shop.status(small) == ["rejected"] and await shop.status(big) == ["rejected"]
    (row,) = await shop.rows("SELECT comment FROM approvals WHERE subject_id = :p", p=small)
    assert row["comment"] == "wrong customer"


# ================================================================== events
async def test_every_decision_writes_an_outbox_event(shop: Shop) -> None:
    p = await shop.proposal("78500.00")
    async with client(shop.app) as c:
        await _decide(c, shop, "priya", p)
        await _decide(c, shop, "omar", p)
    events = await shop.rows(
        "SELECT event_type, partition_key, payload FROM outbox WHERE aggregate_id = :p"
        " ORDER BY occurred_at, id",
        p=p,
    )
    assert [e["event_type"] for e in events] == ["ar.approval.recorded"] * 2
    first, final = (e["payload"] for e in events)
    assert (first["is_final"], first["needs_role"], first["step"]) == (False, "controller", 1)
    assert (final["is_final"], final["needs_role"], final["step"]) == (True, None, 2)
    assert final["amount"] == "78500.00" and final["user_id"] == str(shop.users["omar"])
    assert {e["partition_key"] for e in events} == {f"{shop.tenant_id}:{p}"}


# ================================================================== idempotency + races
async def test_a_retried_click_is_answered_from_storage(shop: Shop) -> None:
    p = await shop.proposal("1000.00")
    async with client(shop.app) as c:
        first = await _decide(c, shop, "priya", p, key="click-1")
        again = await _decide(c, shop, "priya", p, key="click-1")
        other_body = await _decide(c, shop, "priya", p, key="click-1", body={"comment": "x"})
        missing = await c.post(f"/api/v1/proposals/{p}/approve", headers=shop.auth("priya"))
    assert again.status_code == 200 and again.json() == first.json()
    assert again.headers["idempotent-replayed"] == "true"
    _problem(other_body, 422, "idempotency-key-reused")
    _problem(missing, 400, "idempotency-key-required")
    assert len(await shop.rows("SELECT 1 FROM approvals WHERE subject_id = :p", p=p)) == 1


async def test_double_click_at_the_same_moment_acts_once(shop: Shop) -> None:
    p = await shop.proposal("1000.00")
    async with client(shop.app) as c:
        a, b = await asyncio.gather(
            _decide(c, shop, "priya", p, key="same-key"),
            _decide(c, shop, "priya", p, key="same-key"),
        )
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    assert len(await shop.rows("SELECT 1 FROM approvals WHERE subject_id = :p", p=p)) == 1


async def test_two_people_at_the_same_moment_one_wins(shop: Shop) -> None:
    p = await shop.proposal("1000.00")
    async with client(shop.app) as c:
        a, b = await asyncio.gather(_decide(c, shop, "priya", p), _decide(c, shop, "omar", p))
    codes = sorted([a.status_code, b.status_code])
    assert codes == [200, 409], (a.text, b.text)
    assert len(await shop.rows("SELECT 1 FROM approvals WHERE subject_id = :p", p=p)) == 1


# ================================================================== the limits settings
async def test_limits_read_and_write_rights(shop: Shop) -> None:
    async with client(shop.app) as c:
        omar = await c.get("/api/v1/approval-limits", headers=shop.auth("omar"))
        assert omar.status_code == 200
        assert {(x["role"], x["action_type"], x["max_amount"]) for x in omar.json()["limits"]} >= {
            ("analyst", "payment_allocation", "25000.00"),
            ("controller", "payment_allocation", "250000.00"),
            ("analyst", "outbound_message", None),
        }
        _problem(
            await c.get("/api/v1/approval-limits", headers=shop.auth("priya")), 403, "forbidden"
        )
        _problem(
            await c.put("/api/v1/approval-limits", headers=shop.auth("omar"), json={"limits": []}),
            403,
            "forbidden",
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"role": "viewer", "action_type": "payment_allocation", "max_amount": "10.00"},
        {"role": "analyst", "action_type": "outbound_message", "max_amount": "10.00"},
        {"role": "analyst", "action_type": "credit_note", "max_amount": None},
        {"role": "analyst", "action_type": "credit_note", "max_amount": "-5.00"},
        {"role": "analyst", "action_type": "credit_note", "max_amount": "1.234"},
    ],
)
async def test_bad_limits_are_refused(shop: Shop, bad: dict[str, Any]) -> None:
    async with client(shop.app) as c:
        r = await c.put(
            "/api/v1/approval-limits", headers=shop.auth("admin"), json={"limits": [bad]}
        )
    assert r.status_code == 422, r.text
    assert len(await shop.rows("SELECT 1 FROM approval_limits")) == 6  # unchanged


async def test_duplicate_limits_are_refused(shop: Shop) -> None:
    row = {"role": "analyst", "action_type": "credit_note", "max_amount": "10.00"}
    async with client(shop.app) as c:
        r = await c.put(
            "/api/v1/approval-limits", headers=shop.auth("admin"), json={"limits": [row, row]}
        )
    assert r.status_code == 422


async def test_lowering_a_limit_changes_the_next_decision(shop: Shop) -> None:
    limits = [
        {"role": "analyst", "action_type": "payment_allocation", "max_amount": "10000.00"},
        {"role": "controller", "action_type": "payment_allocation", "max_amount": "250000.00"},
    ]
    p = await shop.proposal("15000.00")
    async with client(shop.app) as c:
        put = await c.put(
            "/api/v1/approval-limits", headers=shop.auth("admin"), json={"limits": limits}
        )
        assert put.status_code == 200, put.text
        assert len(put.json()["limits"]) == 2  # the whole table was replaced
        r = await _decide(c, shop, "priya", p)
    assert r.json()["outcome"] == "awaiting_controller"


async def test_me_lists_my_limits(shop: Shop) -> None:
    async with client(shop.app) as c:
        priya = (await c.get("/api/v1/me", headers=shop.auth("priya"))).json()
        rashid = (await c.get("/api/v1/me", headers=shop.auth("rashid"))).json()
    assert priya["approval_limits"] == [
        {"action_type": "credit_note", "max_amount": "5000.00"},
        {"action_type": "outbound_message", "max_amount": None},
        {"action_type": "payment_allocation", "max_amount": "25000.00"},
    ]
    assert rashid["approval_limits"] == []
    # P1-07: the role's permissions come with /me, from the server's table, so the web app
    # hides what the server would refuse.
    assert "upload_and_match" in priya["permissions"]
    for me in (priya, rashid):
        role = Role(me["role"])
        assert me["permissions"] == sorted(x.value for x in ROLE_PERMISSIONS[role])
    assert ("upload_and_match" in rashid["permissions"]) == (
        Permission.UPLOAD_AND_MATCH in ROLE_PERMISSIONS[Role(rashid["role"])]
    )


async def test_access_token_tenant_is_the_only_tenant(shop: Shop, app: FastAPI) -> None:
    """Even a valid user id from tenant A, put in a token for tenant B, finds nothing."""
    other = await _new_shop(app, f"other-{uuid.uuid4().hex[:8]}")
    try:
        p = await shop.proposal("100.00")
        forged = bearer(app, shop.users["omar"], other.tenant_id, Role.CONTROLLER)
        async with client(app) as c:
            r = await c.post(
                f"/api/v1/proposals/{p}/approve",
                headers=forged | {"Idempotency-Key": "k"},
            )
        _problem(r, 404, "not-found")
    finally:
        await drop_tenant(app, other.tenant_id, CHILD_TABLES)
