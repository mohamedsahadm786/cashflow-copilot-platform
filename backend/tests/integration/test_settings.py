"""The tenant settings tab (phase 3.7b) over HTTP: dual approval, limits, email caps.

**The proof (BUILD_PLAN 3.7b)**, `test_above_the_dual_amount_two_different_people_must_approve`:
the tenant's admin sets dual approval for payments at AED 20,000; a AED 30,000 payment stays
`awaiting_controller` after Omar's approval, although his AED 250,000 limit covers it; Omar
can't approve it twice; Sara, a second controller, finishes it and the money moves.

Then: the rules are read at decision time (a limit lowered between step 1 and step 2 applies
to step 2; a rule set after the item was proposed applies to it); exactly the amount is one
approval; every write is refused to non-admins (403) and every bad value with 422; the
self-promotion warning; the database's own CHECKs. Reuses the approvals tests' shop (one
tenant, two people per role, the default limits).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    REDIS_TEST_URL,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
)
from tests.integration.test_approvals import (
    CHILD_TABLES,
    Shop,
    _decide,
    _new_shop,
    _problem,
)

pytestmark = pytest.mark.integration

LIMITS = "/api/v1/approval-limits"
DUAL = "/api/v1/settings/dual-approval"
CAPS = "/api/v1/settings/email-caps"
ADMIN_40K = {"role": "tenant_admin", "action_type": "payment_allocation", "max_amount": "40000.00"}
PAYMENTS_AT_20K = {"rules": [{"action_type": "payment_allocation", "above_amount": "20000.00"}]}


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def shop() -> AsyncIterator[Shop]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    async with running_app() as app:
        s = await _new_shop(app, f"set-{uuid.uuid4().hex[:8]}")
        yield s
        await drop_tenant(app, s.tenant_id, CHILD_TABLES)
    await r.flushdb()
    await r.aclose()


async def _put(shop: Shop, who: str, path: str, body: dict[str, Any]) -> Any:
    async with client(shop.app) as c:
        return await c.put(path, headers=shop.auth(who), json=body)


async def _limits(shop: Shop, **changes: str) -> list[dict[str, Any]]:
    """The current table with some payment limits changed, e.g. controller="25000.00"."""
    async with client(shop.app) as c:
        rows: list[dict[str, Any]] = (await c.get(LIMITS, headers=shop.auth("admin"))).json()[
            "limits"
        ]
    for row in rows:
        if row["action_type"] == "payment_allocation" and row["role"] in changes:
            row["max_amount"] = changes[row["role"]]
    return rows


# ================================================================== the proof
async def test_above_the_dual_amount_two_different_people_must_approve(shop: Shop) -> None:
    p = await shop.proposal("30000.00")  # proposed before the rule exists
    put = await _put(shop, "admin", DUAL, PAYMENTS_AT_20K)
    assert put.status_code == 200, put.text
    assert put.json() == PAYMENTS_AT_20K | {"strict": True}  # strict is ON by default

    async with client(shop.app) as c:
        omar = await _decide(c, shop, "omar", p)
        assert omar.status_code == 200, omar.text
        body = omar.json()
        assert (body["outcome"], body["step"], body["is_final"]) == (
            "awaiting_controller",
            1,
            False,
        )
        assert (body["dual_approval"], body["needs_role"]) == (True, "controller")
        assert await shop.status(p) == ["awaiting_controller"]  # nothing moved yet

        # The same person can't approve twice (maker-checker), whatever his limit.
        _problem(await _decide(c, shop, "omar", p), 403, "maker-checker")
        # An analyst can't finish it either: AED 30,000 is over her own limit.
        _problem(await _decide(c, shop, "priya", p), 403, "approval-limit")

        sara = await _decide(c, shop, "sara", p)
    assert sara.status_code == 200, sara.text
    assert (sara.json()["outcome"], sara.json()["step"], sara.json()["is_final"]) == (
        "approved",
        2,
        True,
    )
    assert sara.json()["dual_approval"] is False
    assert await shop.status(p) == ["applied"]
    decisions = await shop.rows(
        "SELECT user_id, step, is_final FROM approvals WHERE subject_id = :p ORDER BY step", p=p
    )
    assert [(d["user_id"], d["step"], d["is_final"]) for d in decisions] == [
        (shop.users["omar"], 1, False),
        (shop.users["sara"], 2, True),
    ]
    (event,) = await shop.rows(
        "SELECT payload FROM outbox WHERE aggregate_id = :p AND payload->>'step' = '1'", p=p
    )
    assert event["payload"]["dual_approval"] is True
    (trail,) = await shop.rows(
        "SELECT actor_id, details FROM audit_log WHERE action = 'dual_approval.replaced'"
    )
    assert trail["actor_id"] == shop.users["admin"]
    assert trail["details"] == {
        "before": {"rules": [], "strict": True},
        "after": {"rules": PAYMENTS_AT_20K["rules"], "strict": True},
    }


async def test_exactly_the_dual_amount_is_one_approval(shop: Shop) -> None:
    await _put(shop, "admin", DUAL, PAYMENTS_AT_20K)
    p = await shop.proposal("20000.00")
    async with client(shop.app) as c:
        r = await _decide(c, shop, "priya", p)
    assert (r.json()["outcome"], r.json()["step"], r.json()["dual_approval"]) == (
        "approved",
        1,
        False,
    )


async def test_turning_the_rule_off_restores_one_approval(shop: Shop) -> None:
    await _put(shop, "admin", DUAL, PAYMENTS_AT_20K)
    off = await _put(shop, "admin", DUAL, {"rules": []})
    assert off.status_code == 200 and off.json() == {"rules": [], "strict": True}
    p = await shop.proposal("30000.00")
    async with client(shop.app) as c:
        r = await _decide(c, shop, "omar", p)
    assert (r.json()["outcome"], r.json()["step"]) == ("approved", 1)


async def test_the_rule_does_not_apply_to_other_actions(shop: Shop) -> None:
    rule = {"rules": [{"action_type": "credit_note", "above_amount": "1000.00"}]}
    assert (await _put(shop, "admin", DUAL, rule)).status_code == 200
    p = await shop.proposal("30000.00")
    async with client(shop.app) as c:
        r = await _decide(c, shop, "omar", p)
    assert r.json()["outcome"] == "approved"


# ================================================================== strict dual approval
ADMIN_10K = {"role": "tenant_admin", "action_type": "payment_allocation", "max_amount": "10000.00"}


async def _line_of(shop: Shop, p: uuid.UUID) -> str:
    (row,) = await shop.rows(
        "SELECT DISTINCT bank_line_id FROM payment_allocations WHERE proposal_id = :p", p=p
    )
    return str(row["bank_line_id"])


async def _detail(shop: Shop, who: str, p: uuid.UUID) -> dict[str, Any]:
    async with client(shop.app) as c:
        r = await c.get(f"/api/v1/bank-lines/{await _line_of(shop, p)}", headers=shop.auth(who))
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def test_strict_refuses_a_first_approval_over_the_approvers_limit(shop: Shop) -> None:
    """Strict ON (the default): above AED 20,000, both people must be within their own limit.
    The admin (AED 10,000) can't give step 1 on AED 200,000; two controllers can."""
    rows = await _limits(shop) + [ADMIN_10K]
    assert (await _put(shop, "admin", LIMITS, {"limits": rows})).status_code == 200
    assert (await _put(shop, "admin", DUAL, PAYMENTS_AT_20K)).status_code == 200
    p = await shop.proposal("200000.00")

    # The screen knows before the click (the same check, read-only).
    seen = await _detail(shop, "admin", p)
    assert seen["approve_blocked_reason"] == (
        "Above 20,000.00 AED this company needs two people who can each approve this amount."
        " 200,000.00 AED > 10,000.00 AED for tenant_admin. Someone whose own limit covers it"
        " must give the first approval."
    )
    assert seen["approved_step1_by_me"] is False
    assert (await _detail(shop, "omar", p))["approve_blocked_reason"] is None

    async with client(shop.app) as c:
        r = await _decide(c, shop, "admin", p)
        _problem(r, 403, "not-authorised-for-dual-approval")
        assert r.json()["title"] == (
            "Above 20,000.00 AED this company needs two people who can each approve this amount"
        )
        # Nothing recorded: no approval, no event, no audit row, the status unchanged.
        assert await shop.rows("SELECT 1 FROM approvals WHERE subject_id = :p", p=p) == []
        assert await shop.rows("SELECT 1 FROM outbox WHERE aggregate_id = :p", p=p) == []
        assert await shop.status(p) == ["pending_review"]
        # An analyst (AED 25,000) is refused the same way.
        _problem(await _decide(c, shop, "priya", p), 403, "not-authorised-for-dual-approval")

        omar = await _decide(c, shop, "omar", p)
        assert (omar.json()["outcome"], omar.json()["dual_approval"]) == (
            "awaiting_controller",
            True,
        )
        assert (await _detail(shop, "omar", p))["approved_step1_by_me"] is True
        assert (await _detail(shop, "sara", p))["approved_step1_by_me"] is False
        sara = await _decide(c, shop, "sara", p)
    assert (sara.json()["outcome"], sara.json()["step"]) == ("approved", 2)
    assert await shop.status(p) == ["applied"]


async def test_strict_off_lets_a_low_limit_give_step_1(shop: Shop) -> None:
    """Strict OFF: the 3.7b behaviour. The admin's AED 10,000 approval is step 1, a
    controller finishes it."""
    rows = await _limits(shop) + [ADMIN_10K]
    assert (await _put(shop, "admin", LIMITS, {"limits": rows})).status_code == 200
    off = await _put(shop, "admin", DUAL, PAYMENTS_AT_20K | {"strict": False})
    assert off.status_code == 200 and off.json() == PAYMENTS_AT_20K | {"strict": False}
    p = await shop.proposal("200000.00")
    assert (await _detail(shop, "admin", p))["approve_blocked_reason"] is None
    async with client(shop.app) as c:
        admin = await _decide(c, shop, "admin", p)
        assert (admin.json()["outcome"], admin.json()["step"]) == ("awaiting_controller", 1)
        assert admin.json()["dual_approval"] is False  # over his limit: a plain step 1
        omar = await _decide(c, shop, "omar", p)
    assert (omar.json()["outcome"], omar.json()["step"]) == ("approved", 2)
    decisions = await shop.rows(
        "SELECT user_id, step FROM approvals WHERE subject_id = :p ORDER BY step", p=p
    )
    assert [(d["user_id"], d["step"]) for d in decisions] == [
        (shop.users["admin"], 1),
        (shop.users["omar"], 2),
    ]


async def test_strict_changes_nothing_below_the_dual_amount(shop: Shop) -> None:
    await _put(
        shop,
        "admin",
        DUAL,
        {"rules": [{"action_type": "payment_allocation", "above_amount": "50000.00"}]},
    )
    p = await shop.proposal("30000.00")  # over priya's 25,000, under the dual 50,000
    assert (await _detail(shop, "priya", p))["approve_blocked_reason"] is None
    async with client(shop.app) as c:
        r = await _decide(c, shop, "priya", p)
    assert (r.json()["outcome"], r.json()["step"]) == ("awaiting_controller", 1)


async def test_switching_strict_is_audited_and_omitting_it_keeps_it(shop: Shop) -> None:
    off = await _put(shop, "admin", DUAL, {"rules": [], "strict": False})
    assert off.json() == {"rules": [], "strict": False}
    kept = await _put(shop, "admin", DUAL, PAYMENTS_AT_20K)  # no `strict`: left as it is
    assert kept.json() == PAYMENTS_AT_20K | {"strict": False}
    assert await shop.rows("SELECT dual_approval_strict AS s FROM tenants") == [{"s": False}]
    trail = await shop.rows(
        "SELECT actor_id, details FROM audit_log WHERE action = 'dual_approval.replaced'"
        " ORDER BY seq"
    )
    assert [t["actor_id"] for t in trail] == [shop.users["admin"]] * 2
    assert trail[0]["details"] == {
        "before": {"rules": [], "strict": True},
        "after": {"rules": [], "strict": False},
    }
    assert trail[1]["details"]["after"] == PAYMENTS_AT_20K | {"strict": False}


async def test_a_step_1_given_before_strict_was_switched_on_stays(shop: Shop) -> None:
    """Documented: strict only judges new first approvals. A step 1 recorded while it was
    off stays; the finisher must still be within their own limit (rule 4)."""
    await _put(shop, "admin", DUAL, PAYMENTS_AT_20K | {"strict": False})
    p = await shop.proposal("30000.00")
    async with client(shop.app) as c:
        assert (await _decide(c, shop, "priya", p)).json()["step"] == 1
        await _put(shop, "admin", DUAL, PAYMENTS_AT_20K | {"strict": True})
        omar = await _decide(c, shop, "omar", p)
    assert (omar.json()["outcome"], omar.json()["step"]) == ("approved", 2)


# ================================================================== decision time
async def test_limits_changed_between_step_1_and_step_2_apply_to_step_2(shop: Shop) -> None:
    await _put(shop, "admin", DUAL, PAYMENTS_AT_20K)
    p = await shop.proposal("30000.00")
    async with client(shop.app) as c:
        step1 = await _decide(c, shop, "omar", p)
        assert step1.json()["outcome"] == "awaiting_controller"

        # Controllers down to 25,000; the admin gets 40,000, so someone still covers it
        # (with nobody covering it, the item would become a manual task instead).
        rows = await _limits(shop, controller="25000.00") + [ADMIN_40K]
        lowered = await _put(shop, "admin", LIMITS, {"limits": rows})
        assert lowered.status_code == 200, lowered.text
        r = await _decide(c, shop, "sara", p)
        _problem(r, 403, "approval-limit")
        assert r.json()["detail"] == "30,000.00 AED > 25,000.00 AED for controller"

        raised = await _put(
            shop, "admin", LIMITS, {"limits": await _limits(shop, controller="40000.00")}
        )
        assert raised.status_code == 200, raised.text
        step2 = await _decide(c, shop, "sara", p)
    assert (step2.json()["outcome"], step2.json()["step"]) == ("approved", 2)


async def test_a_lowered_limit_turns_a_final_approval_into_step_1(shop: Shop) -> None:
    p = await shop.proposal("20000.00")  # within priya's 25,000 when proposed
    assert (
        await _put(shop, "admin", LIMITS, {"limits": await _limits(shop, analyst="15000.00")})
    ).status_code == 200
    async with client(shop.app) as c:
        r = await _decide(c, shop, "priya", p)
    assert (r.json()["outcome"], r.json()["dual_approval"]) == ("awaiting_controller", False)


# ================================================================== who may change settings
@pytest.mark.parametrize("who", ["omar", "priya", "rashid"])
async def test_every_settings_write_needs_a_tenant_admin(shop: Shop, who: str) -> None:
    async with client(shop.app) as c:
        h = shop.auth(who)
        calls = [
            await c.put(LIMITS, headers=h, json={"limits": []}),
            await c.put(DUAL, headers=h, json=PAYMENTS_AT_20K),
            await c.put(
                CAPS, headers=h, json={"daily_contact_email_cap": 5, "daily_email_cap": 50}
            ),
            await c.post(
                "/api/v1/bank-accounts", headers=h, json={"iban": "AE070330000110123456001"}
            ),
            await c.delete(f"/api/v1/bank-accounts/{uuid.uuid4()}", headers=h),
            await c.get(CAPS, headers=h),
        ]
    for r in calls:
        _problem(r, 403, "forbidden")
    assert len(await shop.rows("SELECT 1 FROM approval_limits")) == 6  # nothing changed
    assert await shop.rows("SELECT 1 FROM dual_approval_rules") == []
    async with client(shop.app) as c:
        off = await c.put(DUAL, headers=shop.auth(who), json={"rules": [], "strict": False})
    _problem(off, 403, "forbidden")
    assert await shop.rows("SELECT dual_approval_strict AS s FROM tenants") == [{"s": True}]


async def test_controllers_read_the_rules_analysts_do_not(shop: Shop) -> None:
    await _put(shop, "admin", DUAL, PAYMENTS_AT_20K)
    async with client(shop.app) as c:
        omar = await c.get(DUAL, headers=shop.auth("omar"))
        priya = await c.get(DUAL, headers=shop.auth("priya"))
    assert omar.status_code == 200 and omar.json() == PAYMENTS_AT_20K | {"strict": True}
    _problem(priya, 403, "forbidden")


# ================================================================== bad values
@pytest.mark.parametrize(
    "rule",
    [
        {"action_type": "payment_allocation", "above_amount": "0.00"},
        {"action_type": "payment_allocation", "above_amount": "-1.00"},
        {"action_type": "payment_allocation", "above_amount": "20000.001"},
        {"action_type": "payment_allocation", "above_amount": "100000000.01"},
        {"action_type": "outbound_message", "above_amount": "10.00"},
        {"action_type": "payment_allocation", "above_amount": None},
    ],
)
async def test_bad_dual_approval_amounts_are_refused(shop: Shop, rule: dict[str, Any]) -> None:
    r = await _put(shop, "admin", DUAL, {"rules": [rule]})
    assert r.status_code == 422, r.text
    assert await shop.rows("SELECT 1 FROM dual_approval_rules") == []


async def test_a_duplicate_dual_rule_is_refused(shop: Shop) -> None:
    rule = PAYMENTS_AT_20K["rules"][0]
    assert (await _put(shop, "admin", DUAL, {"rules": [rule, rule]})).status_code == 422


async def test_the_highest_amounts_are_accepted_and_one_fils_more_refused(shop: Shop) -> None:
    top = {"action_type": "payment_allocation", "above_amount": "100000000.00"}
    assert (await _put(shop, "admin", DUAL, {"rules": [top]})).status_code == 200
    rows = await _limits(shop, controller="100000000.00")
    assert (await _put(shop, "admin", LIMITS, {"limits": rows})).status_code == 200
    rows = await _limits(shop, controller="100000000.01")
    assert (await _put(shop, "admin", LIMITS, {"limits": rows})).status_code == 422


@pytest.mark.parametrize(
    "caps",
    [
        {"daily_contact_email_cap": 0, "daily_email_cap": 500},
        {"daily_contact_email_cap": 11, "daily_email_cap": 500},
        {"daily_contact_email_cap": 3, "daily_email_cap": 0},
        {"daily_contact_email_cap": 3, "daily_email_cap": 5001},
        {"daily_contact_email_cap": 3},
    ],
)
async def test_bad_email_caps_are_refused(shop: Shop, caps: dict[str, Any]) -> None:
    r = await _put(shop, "admin", CAPS, caps)
    assert r.status_code == 422, r.text


# ================================================================== email caps
async def test_email_caps_are_read_changed_and_audited(shop: Shop) -> None:
    async with client(shop.app) as c:
        now = await c.get(CAPS, headers=shop.auth("admin"))
    assert now.json() == {"daily_contact_email_cap": 3, "daily_email_cap": 500}  # the defaults
    new = {"daily_contact_email_cap": 10, "daily_email_cap": 5000}  # both ends of the ranges
    r = await _put(shop, "admin", CAPS, new)
    assert r.status_code == 200 and r.json() == new
    (row,) = await shop.rows("SELECT daily_contact_email_cap, daily_email_cap FROM tenants")
    assert row == new
    (trail,) = await shop.rows(
        "SELECT actor_id, details FROM audit_log WHERE action = 'email_caps.changed'"
    )
    assert trail["actor_id"] == shop.users["admin"]
    assert trail["details"] == {
        "before": {"daily_contact_email_cap": 3, "daily_email_cap": 500},
        "after": new,
    }


# ================================================================== self-promotion
async def test_an_admin_giving_their_own_role_a_limit_is_warned_and_marked(shop: Shop) -> None:
    async with client(shop.app) as c:
        first = (await c.get(LIMITS, headers=shop.auth("admin"))).json()
    assert (first["admin_can_approve"], first["self_promotion"]) == (False, False)
    rows = first["limits"] + [
        {"role": "tenant_admin", "action_type": "payment_allocation", "max_amount": "50000.00"}
    ]
    r = await _put(shop, "admin", LIMITS, {"limits": rows})
    assert r.status_code == 200, r.text
    assert (r.json()["admin_can_approve"], r.json()["self_promotion"]) == (True, True)
    same = await _put(shop, "admin", LIMITS, {"limits": rows})  # no change: no new warning
    assert (same.json()["admin_can_approve"], same.json()["self_promotion"]) == (True, False)
    marks = await shop.rows(
        "SELECT details->'self_promotion' AS mark FROM audit_log"
        " WHERE action = 'approval_limits.replaced' ORDER BY seq"
    )
    assert [m["mark"] for m in marks] == [True, False]

    # Dual approval still applies to the admin: within their 50,000, but two people needed.
    await _put(shop, "admin", DUAL, PAYMENTS_AT_20K)
    p = await shop.proposal("30000.00")
    async with client(shop.app) as c:
        mine = await _decide(c, shop, "admin", p)
        assert (mine.json()["outcome"], mine.json()["dual_approval"]) == (
            "awaiting_controller",
            True,
        )
        _problem(await _decide(c, shop, "admin", p), 403, "maker-checker")
        assert (await _decide(c, shop, "omar", p)).json()["outcome"] == "approved"


# ================================================================== the database's own checks
@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO dual_approval_rules (tenant_id, action_type, above_amount)"
        " VALUES (:t, 'outbound_message', 10)",
        "INSERT INTO dual_approval_rules (tenant_id, action_type, above_amount)"
        " VALUES (:t, 'payment_allocation', 0)",
        "INSERT INTO dual_approval_rules (tenant_id, action_type, above_amount)"
        " VALUES (:t, 'payment_allocation', 100000000.01)",
        "UPDATE approval_limits SET max_amount = 100000000.01"
        " WHERE action_type = 'payment_allocation' AND tenant_id = :t",
        "UPDATE tenants SET daily_email_cap = 0 WHERE id = :t",
        "UPDATE tenants SET daily_contact_email_cap = 11 WHERE id = :t",
    ],
)
async def test_the_database_holds_the_ranges_too(shop: Shop, sql: str) -> None:
    with pytest.raises(IntegrityError):
        async with tenant_transaction(shop.app.state.sessionmaker, shop.tenant_id) as s:
            await s.execute(text(sql), {"t": shop.tenant_id})


async def test_another_tenants_rules_do_not_apply(shop: Shop) -> None:
    app: FastAPI = shop.app
    other = await _new_shop(app, f"oth-{uuid.uuid4().hex[:8]}")
    try:
        assert (await _put(other, "admin", DUAL, PAYMENTS_AT_20K)).status_code == 200
        async with client(app) as c:
            assert (await c.get(DUAL, headers=shop.auth("omar"))).json() == {
                "rules": [],
                "strict": True,
            }
            p = await shop.proposal("30000.00")
            assert (await _decide(c, shop, "omar", p)).json()["outcome"] == "approved"
    finally:
        await drop_tenant(app, other.tenant_id, CHILD_TABLES)


# ================================================================== the Approve button's limits
async def test_the_screen_knows_a_final_approval_is_over_my_limit(shop: Shop) -> None:
    """Step 1 given by an analyst; a second analyst (AED 25,000) opens the AED 200,000 line:
    the screen gets the reason before the click, and the click is refused the same way."""
    p = await shop.proposal("200000.00")
    assert (await _detail(shop, "priya", p))["approve_blocked_reason"] is None  # step 1 is fine
    async with client(shop.app) as c:
        step1 = await _decide(c, shop, "priya", p)
        assert step1.json()["outcome"] == "awaiting_controller"
        noura = await _detail(shop, "noura", p)
        assert noura["approve_blocked_reason"] == (
            "This needs a final approval from someone whose limit covers AED 200,000.00;"
            " your limit is AED 25,000.00 (analyst)."
        )
        assert (noura["approved_step1_by_me"], noura["above_every_limit"]) == (False, False)
        _problem(await _decide(c, shop, "noura", p), 403, "approval-limit")
        mine = await _detail(shop, "priya", p)
        assert (mine["approved_step1_by_me"], mine["approve_blocked_reason"]) == (True, None)
        omar = await _detail(shop, "omar", p)  # within his AED 250,000: free to finish it
        assert (omar["approve_blocked_reason"], omar["above_every_limit"]) == (None, False)


async def test_the_screen_knows_an_item_is_above_every_limit(shop: Shop) -> None:
    """AED 746,640 is above the controllers' AED 250,000: the screen gets the flag and the
    highest limit; the unchanged approve path turns it into a manual ERP task (1.4b)."""
    p = await shop.proposal("746640.00")
    for who in ("priya", "omar"):
        seen = await _detail(shop, who, p)
        assert (seen["above_every_limit"], seen["highest_approval_limit"]) == (True, "250000.00")
        assert seen["approve_blocked_reason"] is None
    async with client(shop.app) as c:
        r = await _decide(c, shop, "priya", p)
    assert r.status_code == 200 and r.json()["outcome"] == "needs_manual_action", r.text
    assert await shop.status(p) == ["needs_manual_action"]
    after = await _detail(shop, "omar", p)  # handed over: no longer waiting for a decision
    assert (after["above_every_limit"], after["highest_approval_limit"]) == (False, None)


async def test_a_normal_approval_has_nothing_to_say(shop: Shop) -> None:
    p = await shop.proposal("30000.00")
    seen = await _detail(shop, "omar", p)
    assert seen["approve_blocked_reason"] is None
    assert seen["approved_step1_by_me"] is False
    assert (seen["above_every_limit"], seen["highest_approval_limit"]) == (False, None)


# ================================================================== invoice numbers (P2-17)
NUMBERS = "/api/v1/settings/invoice-numbers"
ODOO = r"INV/\d{4}/\d{5}"


async def _invoices(shop: Shop, *numbers: str) -> None:
    async with tenant_transaction(shop.app.state.sessionmaker, shop.tenant_id) as s:
        for n, number in enumerate(numbers, start=1):
            await s.execute(
                text(
                    "INSERT INTO invoices (tenant_id, customer_id, erp_id, number,"
                    " issue_date, due_date, total_amount, open_amount)"
                    " VALUES (:t, :c, :e, :n, :d, '2026-12-01', 100, 100)"
                ),
                {
                    "t": shop.tenant_id,
                    "c": shop.customer_id,
                    "e": f"nf-{n}",
                    "n": number,
                    "d": dt.date(2026, 11, n),  # asyncpg binds a date, never text
                },
            )


async def test_the_invoice_number_format_is_read_set_and_audited(shop: Shop) -> None:
    await _invoices(shop, *(f"INV/2026/{n:05d}" for n in range(1, 6)), "INV-2026-0001")
    async with client(shop.app) as c:
        now = await c.get(NUMBERS, headers=shop.auth("admin"))
    assert now.json() == {
        "pattern": r"INV-\d{4}-\d{4}",
        "source": "default",
        "examples": ["INV-2026-0001"],
    }
    r = await _put(shop, "admin", NUMBERS, {"pattern": f" ^{ODOO}$ "})
    assert r.status_code == 200, r.text
    # The newest invoices first, at most 3, only those that fit.
    assert r.json() == {
        "pattern": ODOO,
        "source": "admin",
        "examples": ["INV/2026/00005", "INV/2026/00004", "INV/2026/00003"],
    }
    (row,) = await shop.rows(
        "SELECT invoice_number_pattern AS p, invoice_number_pattern_source AS s FROM tenants"
    )
    assert row == {"p": ODOO, "s": "admin"}
    (trail,) = await shop.rows(
        "SELECT actor_id, details FROM audit_log WHERE action = 'invoice_number_pattern.changed'"
    )
    assert trail["actor_id"] == shop.users["admin"]
    assert trail["details"] == {
        "before": {"pattern": r"INV-\d{4}-\d{4}", "source": "default"},
        "after": {"pattern": ODOO, "source": "admin"},
    }


@pytest.mark.parametrize(
    ("pattern", "why"),
    [
        (r"(?=INV)INV\d{4}", "lookarounds"),
        (r"INV(\d)\1", "backreferences"),
        (r"\d*", "empty number"),
        ("INV[", "not a valid regular expression"),
        ("INV" + r"\d" * 50, "longer than 100"),
        (r"inv\d{4}", "capitals"),
    ],
)
async def test_a_bad_invoice_number_format_is_refused_with_the_reason(
    shop: Shop, pattern: str, why: str
) -> None:
    r = await _put(shop, "admin", NUMBERS, {"pattern": pattern})
    _problem(r, 422, "invalid-invoice-format")
    assert why in r.json()["detail"]
    (row,) = await shop.rows("SELECT invoice_number_pattern_source AS s FROM tenants")
    assert row == {"s": "default"}  # nothing changed


@pytest.mark.parametrize("who", ["omar", "priya", "rashid"])
async def test_only_a_tenant_admin_sees_or_sets_the_invoice_number_format(
    shop: Shop, who: str
) -> None:
    async with client(shop.app) as c:
        h = shop.auth(who)
        calls = [
            await c.get(NUMBERS, headers=h),
            await c.put(NUMBERS, headers=h, json={"pattern": ODOO}),
        ]
    for r in calls:
        _problem(r, 403, "forbidden")
    (row,) = await shop.rows("SELECT invoice_number_pattern_source AS s FROM tenants")
    assert row == {"s": "default"}


async def test_the_database_knows_only_three_sources(shop: Shop) -> None:
    with pytest.raises(IntegrityError):
        async with tenant_transaction(shop.app.state.sessionmaker, shop.tenant_id) as s:
            await s.execute(text("UPDATE tenants SET invoice_number_pattern_source = 'guess'"))
