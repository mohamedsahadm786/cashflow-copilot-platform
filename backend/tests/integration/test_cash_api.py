"""The cash review queue over HTTP (BLUEPRINT 11.2; BUILD_GUIDE 1.9 step 3's backend).

The same world as test_cash_matching (corpus ERP synced, 13 bank files loaded, matched):
12 auto-applied, 17 waiting for review, 10 unmatched. Then what the screens do: list,
open a line, approve (which applies the money), match by hand (a second person approves).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from redis.asyncio import Redis
from sqlalchemy import text

from cashflow.db.enums import (
    CreditNoteStatus,
    DecidedAction,
    DisputeClaimType,
    DisputeOutcome,
    DisputeStatus,
    Role,
)
from cashflow.db.models.actions import CreditNote
from cashflow.db.models.search import Dispute
from cashflow.matching.service import match_new_lines
from cashflow.storage.objects import MemoryObjectStore
from tests.integration.helpers import (
    REDIS_TEST_URL,
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
)
from tests.integration.test_cash_matching import (
    AL_NOOR_BULK,
    ONLY_PAYMENT,
    TABLES,
    World,
    _build,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def world() -> AsyncIterator[World]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    async with running_app() as app:
        w = await _build(app)
        await match_new_lines(app.state.sessionmaker, w.tenant_id)
        yield w
        await drop_tenant(
            app, w.tenant_id, ("idempotency_keys", "credit_notes", "disputes", *TABLES)
        )
    await r.flushdb()
    await r.aclose()


def _auth(w: World, role: Role) -> dict[str, str]:
    return bearer(w.app, w.users[role], w.tenant_id, role)


async def _get(w: World, path: str, role: Role = Role.ANALYST) -> Any:
    async with client(w.app) as c:
        r = await c.get(path, headers=_auth(w, role))
    assert r.status_code == 200, r.text
    return r.json()


async def _post(
    w: World, path: str, role: Role, body: dict[str, Any] | None = None, key: str | None = None
) -> httpx2.Response:
    headers = _auth(w, role) | {"Idempotency-Key": key or uuid.uuid4().hex}
    async with client(w.app) as c:
        return await c.post(path, headers=headers, json=body)


def _problem(r: httpx2.Response, status: int, slug: str) -> None:
    assert r.status_code == status, r.text
    assert r.json()["type"] == f"https://cashflow.ae/errors/{slug}", r.text


# ================================================================== reading


async def test_invoice_list_pages_through_all_100(world: World) -> None:
    seen: list[str] = []
    after: str | None = None
    while True:
        page = await _get(world, "/api/v1/invoices?limit=30" + (f"&after={after}" if after else ""))
        seen += [i["number"] for i in page["items"]]
        after = page["next_after"]
        if after is None:
            break
    assert len(seen) == len(set(seen)) == 100
    assert seen == sorted(seen)
    paid = await _get(world, "/api/v1/invoices?status=paid&limit=200")
    # 9 paid in the ERP + 12 paid by the auto-applied R1 payments
    assert len(paid["items"]) == 21
    first = paid["items"][0]
    assert set(first) >= {"customer_name", "open_amount", "total_amount", "due_date"}
    assert first["open_amount"] == "0.00"


async def test_a_partial_credit_note_shows_as_credited_not_paid(world: World) -> None:
    """P1-11 (22 Dec live run): a dispute resolved with a partial credit note left the invoice
    `partially_paid` with nothing paid. The list keeps that stored status (its filter uses
    it) and adds the breakdown: paid 0.00, credited, the credit note, `partially_credited`."""
    async with world.tx() as s:
        rows = (
            await s.execute(
                text(
                    "SELECT id, number, customer_id, total_amount FROM invoices"
                    " WHERE status = 'open' AND open_amount = total_amount AND total_amount > 0"
                    " ORDER BY number LIMIT 2"
                )
            )
        ).all()
        row, pending = rows
        total = Decimal(row.total_amount)
        credited = (total * Decimal("0.4")).quantize(Decimal("0.01"))
        dispute = Dispute(
            tenant_id=world.tenant_id, ref="D-2026-9001", customer_id=row.customer_id,
            invoice_id=row.id, claim_type=DisputeClaimType.DAMAGED_GOODS,
            claimed_amount=credited, status=DisputeStatus.RESOLVED,
            outcome=DisputeOutcome.PARTIAL_CREDIT, resolved_amount=credited,
            opened_on=dt.date(2026, 11, 10), resolved_on=dt.date(2026, 11, 10),
            decided_action=DecidedAction.PARTIAL_CREDIT, decided_amount=credited,
        )  # fmt: skip
        s.add(dispute)
        await s.flush()
        for status, number in (
            (CreditNoteStatus.CREATED_IN_ERP, "RINV/2026/00001"),
            # Cancelled (the ERP refused): nothing was created there, so nothing credited.
            (CreditNoteStatus.CANCELLED, None),
        ):
            s.add(
                CreditNote(
                    tenant_id=world.tenant_id,
                    invoice_id=row.id,
                    dispute_id=dispute.id,
                    amount=credited,
                    reason="Damaged on delivery",
                    status=status,
                    erp_id=None if status is CreditNoteStatus.CANCELLED else "9001",
                    erp_ref="D-2026-9001",
                    number=number,
                )
            )
        # Created in the ERP but its dispute isn't resolved yet (open not lowered): not
        # credited yet, or credited + open would exceed the total.
        waiting = Dispute(
            tenant_id=world.tenant_id, ref="D-2026-9002", customer_id=pending.customer_id,
            invoice_id=pending.id, claim_type=DisputeClaimType.DAMAGED_GOODS,
            claimed_amount=Decimal("10.00"), status=DisputeStatus.APPROVED,
            opened_on=dt.date(2026, 11, 10),
            decided_action=DecidedAction.PARTIAL_CREDIT, decided_amount=Decimal("10.00"),
        )  # fmt: skip
        s.add(waiting)
        await s.flush()
        s.add(
            CreditNote(
                tenant_id=world.tenant_id, invoice_id=pending.id, dispute_id=waiting.id,
                amount=Decimal("10.00"), reason="Damaged on delivery",
                status=CreditNoteStatus.CREATED_IN_ERP, erp_id="9002", erp_ref="D-2026-9002",
                number="RINV/2026/00002",
            )
        )  # fmt: skip
        # As cashflow.disputes.credit.resolve leaves it: open lowered, status partially_paid.
        await s.execute(
            text(
                "UPDATE invoices SET open_amount = :left, status = 'partially_paid' WHERE id = :i"
            ),
            {"left": total - credited, "i": row.id},
        )
    everything = await _get(world, "/api/v1/invoices?limit=200")
    (item,) = [i for i in everything["items"] if i["number"] == row.number]
    assert item["status"] == "partially_paid"  # stored, unchanged
    assert item["settlement_status"] == "partially_credited"
    assert item["paid_amount"] == "0.00"
    assert item["credited_amount"] == f"{credited:.2f}"
    assert item["open_amount"] == f"{total - credited:.2f}"
    assert item["credit_notes"] == [
        {"number": "RINV/2026/00001", "amount": f"{credited:.2f}", "dispute": "D-2026-9001"}
    ]
    # The status filter still filters the stored status.
    filtered = await _get(world, "/api/v1/invoices?status=partially_paid&limit=200")
    assert row.number in [i["number"] for i in filtered["items"]]
    # An invoice without a credit note: its stored status, nothing credited.
    for i in everything["items"]:
        if i["number"] != row.number:
            assert i["settlement_status"] == i["status"], i
            assert i["credited_amount"] == "0.00" and i["credit_notes"] == [], i
            expected = Decimal(i["total_amount"]) - Decimal(i["open_amount"])
            assert Decimal(i["paid_amount"]) == max(expected, Decimal("0.00")), i


async def test_the_review_queue(world: World) -> None:
    queue = await _get(world, "/api/v1/bank-lines?status=review&limit=200")
    assert len(queue["items"]) == 17
    assert queue["next_after"] is None
    for line in queue["items"]:
        p = line["proposal"]
        assert p["status"] == "pending_review"
        assert Decimal(p["total"]) <= Decimal(line["amount"])
        assert p["allocations"] and p["reason"]
    dates = [line["value_date"] for line in queue["items"]]
    assert dates == sorted(dates)  # oldest first

    page = await _get(world, "/api/v1/bank-lines?limit=20")  # every payment, 2 pages
    rest = await _get(world, f"/api/v1/bank-lines?limit=20&after={page['next_after']}")
    ids = [x["id"] for x in page["items"] + rest["items"]]
    assert len(ids) == len(set(ids)) == 39


async def test_a_line_shows_its_task_and_candidates(world: World) -> None:
    line = await world.line(ONLY_PAYMENT)
    detail = await _get(world, f"/api/v1/bank-lines/{line.id}")
    assert (detail["status"], detail["reference_text"], detail["proposal"]) == (
        "unmatched",
        "PAYMENT",
        None,
    )
    (task,) = detail["tasks"]
    assert [c["number"] for c in task["candidates"]] == ["INV-2026-0088"]


async def test_another_tenants_line_is_not_found(world: World) -> None:
    line = await world.line(AL_NOOR_BULK)
    stranger = bearer(world.app, uuid.uuid4(), uuid.uuid4(), Role.CONTROLLER)
    async with client(world.app) as c:
        r = await c.get(f"/api/v1/bank-lines/{line.id}", headers=stranger)
    _problem(r, 404, "not-found")


# ================================================================== deciding


async def test_approving_from_the_queue_applies_the_money(world: World) -> None:
    pid = await world.proposal(AL_NOOR_BULK)
    r = await _post(world, f"/api/v1/proposals/{pid}/approve", Role.CONTROLLER)
    assert r.status_code == 200, r.text
    assert r.json()["outcome"] == "approved"
    assert r.json()["applied"]["total"] == "89950.00"
    assert (await world.invoice("INV-2026-0081")).status == "paid"
    assert (await world.line(AL_NOOR_BULK)).status == "applied"
    queue = await _get(world, "/api/v1/bank-lines?status=review&limit=200")
    assert len(queue["items"]) == 16


async def test_an_approval_that_cant_move_the_money_is_rolled_back(world: World) -> None:
    pid = await world.proposal(AL_NOOR_BULK)
    async with world.tx() as s:  # the ERP took a payment on 0082 meanwhile
        await s.execute(
            text(
                "UPDATE invoices SET open_amount = 100, status = 'partially_paid'"
                " WHERE number = 'INV-2026-0082'"
            )
        )
    r = await _post(world, f"/api/v1/proposals/{pid}/approve", Role.CONTROLLER)
    _problem(r, 409, "invoice-changed")
    # The approval didn't stick either: the proposal still waits for a decision.
    assert (
        await world.scalar(
            "SELECT DISTINCT status FROM payment_allocations WHERE proposal_id = :p", p=pid
        )
        == "pending_review"
    )
    assert await world.scalar("SELECT count(*) FROM approvals") == 0


async def test_a_manual_match_needs_a_second_person(world: World) -> None:
    line = await world.line(ONLY_PAYMENT)
    inv = await world.scalar("SELECT id FROM invoices WHERE number = 'INV-2026-0088'")
    body = {
        "allocations": [{"invoice_id": str(inv), "amount": "83100.00"}],
        "comment": "Arabic email from Oasis says this is 0088",
    }
    r = await _post(world, f"/api/v1/bank-lines/{line.id}/match", Role.ANALYST, body)
    assert r.status_code == 200, r.text
    pid = r.json()["proposal_id"]
    assert (await world.line(ONLY_PAYMENT)).status == "review"
    assert (
        await world.scalar(
            "SELECT status FROM ar_tasks WHERE details->>'bank_line_id' = :l", l=str(line.id)
        )
        == "done"
    )

    mine = await _post(world, f"/api/v1/proposals/{pid}/approve", Role.ANALYST)
    _problem(mine, 403, "maker-checker")  # the analyst made it: can't also approve it

    ok = await _post(world, f"/api/v1/proposals/{pid}/approve", Role.CONTROLLER)
    assert ok.status_code == 200, ok.text
    assert (await world.invoice("INV-2026-0088")).status == "paid"
    assert (await world.line(ONLY_PAYMENT)).status == "applied"
    trail = await world.scalar(
        "SELECT string_agg(action, ',' ORDER BY seq) FROM audit_log WHERE subject_id = :p", p=pid
    )
    assert trail == "payment_proposal.proposed,payment_proposal.approved,payment_proposal.applied"


async def test_a_manual_match_replaces_the_waiting_suggestion(world: World) -> None:
    line = await world.line(AL_NOOR_BULK)
    old = await world.proposal(AL_NOOR_BULK)
    inv = await world.scalar("SELECT id FROM invoices WHERE number = 'INV-2026-0081'")
    body = {"allocations": [{"invoice_id": str(inv), "amount": "36680.00"}]}
    r = await _post(world, f"/api/v1/bank-lines/{line.id}/match", Role.ANALYST, body)
    assert r.status_code == 200, r.text
    assert (
        await world.scalar(
            "SELECT DISTINCT status FROM payment_allocations WHERE proposal_id = :p", p=old
        )
        == "superseded"
    )
    detail = await _get(world, f"/api/v1/bank-lines/{line.id}")
    assert detail["proposal"]["method"] == "manual"
    assert [p["status"] for p in detail["proposals"]] == ["pending_review", "superseded"]


async def test_bad_manual_matches_are_refused(world: World) -> None:
    line = await world.line(ONLY_PAYMENT)
    inv = await world.scalar("SELECT id FROM invoices WHERE number = 'INV-2026-0088'")
    path = f"/api/v1/bank-lines/{line.id}/match"

    too_much = {"allocations": [{"invoice_id": str(inv), "amount": "83100.01"}]}
    _problem(await _post(world, path, Role.ANALYST, too_much), 422, "over-allocated")

    paid = await world.scalar("SELECT id FROM invoices WHERE number = 'INV-2026-0008'")
    on_paid = {"allocations": [{"invoice_id": str(paid), "amount": "1.00"}]}
    _problem(await _post(world, path, Role.ANALYST, on_paid), 422, "invoice-not-open")

    auto = await world.scalar(
        "SELECT id FROM bank_lines WHERE status = 'auto_applied' ORDER BY id LIMIT 1"
    )
    ok_body = {"allocations": [{"invoice_id": str(inv), "amount": "1.00"}]}
    _problem(
        await _post(world, f"/api/v1/bank-lines/{auto}/match", Role.ANALYST, ok_body),
        409,
        "not-matchable",
    )

    async with client(world.app) as c:  # no Idempotency-Key
        r = await c.post(path, headers=_auth(world, Role.ANALYST), json=ok_body)
    _problem(r, 400, "idempotency-key-required")


async def test_a_double_click_matches_once(world: World) -> None:
    line = await world.line(ONLY_PAYMENT)
    inv = await world.scalar("SELECT id FROM invoices WHERE number = 'INV-2026-0088'")
    body = {"allocations": [{"invoice_id": str(inv), "amount": "83100.00"}]}
    first = await _post(world, f"/api/v1/bank-lines/{line.id}/match", Role.ANALYST, body, "k1")
    again = await _post(world, f"/api/v1/bank-lines/{line.id}/match", Role.ANALYST, body, "k1")
    assert first.json() == again.json()
    assert again.headers["Idempotent-Replayed"] == "true"
    assert (
        await world.scalar(
            "SELECT count(DISTINCT proposal_id) FROM payment_allocations WHERE bank_line_id = :l",
            l=line.id,
        )
        == 1
    )


async def test_the_maker_may_withdraw_their_own_match(world: World) -> None:
    line = await world.line(ONLY_PAYMENT)
    inv = await world.scalar("SELECT id FROM invoices WHERE number = 'INV-2026-0088'")
    body = {"allocations": [{"invoice_id": str(inv), "amount": "83100.00"}]}
    r = await _post(world, f"/api/v1/bank-lines/{line.id}/match", Role.ANALYST, body)
    pid = r.json()["proposal_id"]
    # Rejecting moves no money: the person who made the match may take it back.
    back = await _post(world, f"/api/v1/proposals/{pid}/reject", Role.ANALYST)
    assert back.status_code == 200, back.text
    assert back.json()["outcome"] == "rejected"
    assert (await world.invoice("INV-2026-0088")).status == "open"


# ========================================================== 1.10: inbox, badges, dates, upload

NEW_FILE = (
    b":20:UPLOAD0001\n:25:AE070330000110123456001/AED\n:28C:00099/00001\n"
    b":60F:C261111AED1000,00\n"
    b":61:2611111111C34392,00NTRFNONREF//UPL0001\n"
    b":86:TT TRF - TechMart Electronics - INV-2026-0001\n"
    b":62F:C261111AED35392,00\n-\n"
)


async def test_the_badges_count_each_tab(world: World) -> None:
    counts = await _get(world, "/api/v1/bank-lines/counts")
    assert counts == {
        "waiting_for_me": 0,
        "review": 17,
        "unmatched": 10,
        "auto_applied": 12,
        "applied": 0,
    }
    november = await _get(world, "/api/v1/bank-lines/counts?from=2026-11-01&to=2026-11-10")
    assert (
        november["review"] + november["unmatched"] + november["auto_applied"] == 31
    )  # 1 CSV + 30 MT940


async def test_the_controllers_inbox(world: World) -> None:
    pid = await world.proposal(AL_NOOR_BULK)
    step1 = await _post(world, f"/api/v1/proposals/{pid}/approve", Role.ANALYST)
    assert step1.json()["outcome"] == "awaiting_controller"

    # Omar: it waits for him. Priya: not for her (she gave step 1, and it's over her limit).
    omar = await _get(world, "/api/v1/bank-lines/counts", Role.CONTROLLER)
    assert omar["waiting_for_me"] == 1
    inbox = await _get(world, "/api/v1/bank-lines?waiting_for=me", Role.CONTROLLER)
    assert [x["proposal"]["status"] for x in inbox["items"]] == ["awaiting_controller"]
    assert (await _get(world, "/api/v1/bank-lines/counts"))["waiting_for_me"] == 0

    done = await _post(world, f"/api/v1/proposals/{pid}/approve", Role.CONTROLLER)
    assert done.json()["outcome"] == "approved"
    assert (await _get(world, "/api/v1/bank-lines/counts", Role.CONTROLLER))["waiting_for_me"] == 0


async def test_a_controllers_own_match_is_not_in_his_inbox(world: World) -> None:
    line = await world.line(ONLY_PAYMENT)
    inv = await world.scalar("SELECT id FROM invoices WHERE number = 'INV-2026-0088'")
    body = {"allocations": [{"invoice_id": str(inv), "amount": "83100.00"}]}
    r = await _post(world, f"/api/v1/bank-lines/{line.id}/match", Role.CONTROLLER, body)
    pid = r.json()["proposal_id"]
    # Priya gives step 1 (83,100 > her 25,000); Omar made the match, so it's not for him.
    await _post(world, f"/api/v1/proposals/{pid}/approve", Role.ANALYST)
    assert (await _get(world, "/api/v1/bank-lines/counts", Role.CONTROLLER))["waiting_for_me"] == 0


async def test_the_date_filter(world: World) -> None:
    page = await _get(world, "/api/v1/bank-lines?from=2026-11-08&to=2026-11-08&limit=200")
    assert {x["value_date"] for x in page["items"]} == {"2026-11-08"}
    assert len(page["items"]) == 6
    async with client(world.app) as c:
        r = await c.get(
            "/api/v1/bank-lines?from=2026-11-09&to=2026-11-01", headers=_auth(world, Role.ANALYST)
        )
    _problem(r, 422, "bad-date-range")


async def _upload(world: World, data: bytes, name: str = "statement_2026-11-11.mt940") -> Any:
    headers = _auth(world, Role.ANALYST) | {"Content-Type": "application/octet-stream"}
    async with client(world.app) as c:
        return await c.post(
            f"/api/v1/bank-statements?file_name={name}", headers=headers, content=data
        )


async def test_uploading_a_bank_file_matches_it_at_once(world: World) -> None:
    world.app.state.object_store = MemoryObjectStore()
    r = await _upload(world, NEW_FILE)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["created"], body["format"], body["credit_count"], body["auto_applied"]) == (
        True,
        "mt940",
        1,
        1,
    )
    assert (await world.invoice("INV-2026-0001")).status == "paid"  # R1: number + amount + payer
    again = (await _upload(world, NEW_FILE, "renamed.sta")).json()
    assert (again["created"], again["auto_applied"]) == (False, 0)  # the same file: once


async def test_bad_uploads_are_refused(world: World) -> None:
    world.app.state.object_store = MemoryObjectStore()
    unbalanced = NEW_FILE.replace(b"35392,00", b"35392,01")
    _problem(await _upload(world, unbalanced), 422, "bad-bank-file")
    _problem(await _upload(world, b"x" * (10 * 1024 * 1024 + 1)), 413, "file-too-large")
    _problem(await _upload(world, NEW_FILE, "..%2Fetc"), 422, "validation")


# ========================================================== 2.4c: a statement for another account


async def test_uploading_another_companys_statement_is_refused(world: World) -> None:
    """Last in this module: it leaves an open task behind (the badges test counts tasks)."""
    world.app.state.object_store = MemoryObjectStore()
    foreign = NEW_FILE.replace(b"AE070330000110123456001", b"AE550990000000000009123")
    r = await _upload(world, foreign, "someone_elses_statement.mt940")
    _problem(r, 422, "bad-bank-file")
    assert "AE55…9123" in r.json()["detail"]
    assert "AE550990000000000009123" not in r.text  # masked for the uploader too
