"""Sales holds and their settings over HTTP (phase 4.0).

The hold shows in "Needs a person" as a `sales_hold` task with a link to release it, in the
list `GET /sales-holds` with "confirm with <owner>", and on the customer's invoices. Releasing
it: controller or tenant admin only (403 for an analyst or a viewer), a comment required
(422), once (409), with who / when / the comment, its task closed, the audit row and the
outbox event in the same transaction. The settings: tenant admin only, ranges checked (422),
the values before and after in the audit row, used by the next evaluation.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text

from cashflow.connectors.mail.gmail import TokenCache
from cashflow.connectors.salesforce.client import SalesforceClient
from cashflow.connectors.salesforce.connector import SalesforceConnector
from cashflow.connectors.salesforce.fake import (
    FAKE_CLIENT_ID,
    FAKE_CLIENT_SECRET,
    FAKE_DOMAIN,
    FakeSalesforce,
)
from cashflow.crm.holds import evaluate_sales_holds
from cashflow.db.enums import Role
from cashflow.sync.crm import run_crm_sync
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    REDIS_TEST_URL,
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
)
from tests.integration.test_crm_sync import AS_OF, REAL_CONFIG, TABLES, _tenant

pytestmark = pytest.mark.integration

PEOPLE = {
    "priya": Role.ANALYST,
    "rashid": Role.VIEWER,
    "omar": Role.CONTROLLER,
    "admin": Role.TENANT_ADMIN,
}
HOLDS = "/api/v1/sales-holds"
SETTINGS = "/api/v1/settings/sales-hold"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@dataclass
class Shop:
    app: FastAPI
    tenant_id: uuid.UUID
    users: dict[str, uuid.UUID]

    def auth(self, who: str) -> dict[str, str]:
        return bearer(self.app, self.users[who], self.tenant_id, PEOPLE[who])

    async def rows(self, sql: str, **params: object) -> list[Any]:
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())


@pytest.fixture
async def shop() -> AsyncIterator[Shop]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    async with running_app() as app:
        tid, cid = await _tenant(app, crm_config=REAL_CONFIG)
        assert cid is not None
        users: dict[str, uuid.UUID] = {}
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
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
        org = FakeSalesforce.from_seed(AS_OF)
        sf = SalesforceConnector(
            SalesforceClient(
                FAKE_DOMAIN,
                FAKE_CLIENT_ID,
                FAKE_CLIENT_SECRET,
                transport=org.transport(),
                tokens=TokenCache(),
            ),
            multi_currency=True,
            corporate_currency="AED",
        )
        await run_crm_sync(app.state.sessionmaker, tid, cid, sf)
        await sf.aclose()
        assert (await evaluate_sales_holds(app.state.sessionmaker, tid, today=AS_OF)).opened == 1
        yield Shop(app, tid, users)
        await drop_tenant(app, tid, TABLES)
    await r.flushdb()
    await r.aclose()


def _problem(r: Any, status: int, slug: str) -> None:
    assert r.status_code == status, r.text
    assert r.json()["type"] == f"https://cashflow.ae/errors/{slug}", r.text


async def test_the_hold_is_in_the_inbox_the_list_and_the_invoices(shop: Shop) -> None:
    async with client(shop.app) as c:
        tasks = (
            await c.get("/api/v1/inbox/tasks?kind=sales_hold", headers=shop.auth("priya"))
        ).json()["items"]
        held = await c.get(HOLDS, headers=shop.auth("rashid"))  # every role may read
        invoices = (await c.get("/api/v1/invoices?limit=200", headers=shop.auth("priya"))).json()
    by_reason = {t["reason"]: t for t in tasks}
    assert set(by_reason) == {"sales_hold", "check_deal_currency"}
    hold_task = by_reason["sales_hold"]
    assert "confirm with Rania Haddad" in hold_task["title"]
    assert "Confirm with the account owner" in hold_task["what_to_do"]
    assert held.status_code == 200, held.text
    [hold] = held.json()["items"]
    assert hold_task["links"]["sales_hold_id"] == hold["id"]
    assert (hold["customer_name"], hold["amount"], hold["currency"], hold["owner_name"]) == (
        "Abu Dhabi Hospitality Group",
        "245000.00",
        "AED",
        "Rania Haddad",
    )
    flagged = {i["customer_name"] for i in invoices["items"] if i["sales_hold"]}
    assert flagged == {"Abu Dhabi Hospitality Group"}


async def test_only_a_controller_or_admin_releases_with_a_comment_once(shop: Shop) -> None:
    async with client(shop.app) as c:
        [hold] = (await c.get(HOLDS, headers=shop.auth("priya"))).json()["items"]
        url = f"{HOLDS}/{hold['id']}/release"
        body = {"comment": "Rania confirmed: the deal doesn't depend on it"}
        _problem(await c.post(url, headers=shop.auth("priya"), json=body), 403, "forbidden")
        _problem(await c.post(url, headers=shop.auth("rashid"), json=body), 403, "forbidden")
        assert (
            await c.post(url, headers=shop.auth("omar"), json={"comment": ""})
        ).status_code == 422
        done = await c.post(url, headers=shop.auth("omar"), json=body)
        assert done.status_code == 200, done.text
        out = done.json()
        assert (out["status"], out["release_reason"], out["released_by_name"], out["comment"]) == (
            "released",
            "by_person",
            "omar",
            body["comment"],
        )
        _problem(await c.post(url, headers=shop.auth("admin"), json=body), 409, "hold-not-active")
        _problem(
            await c.post(f"{HOLDS}/{uuid.uuid4()}/release", headers=shop.auth("omar"), json=body),
            404,
            "not-found",
        )
        assert (await c.get(HOLDS, headers=shop.auth("priya"))).json()["items"] == []
    [audit] = await shop.rows(
        "SELECT actor_id, details FROM audit_log WHERE action = 'sales_hold.released'"
    )
    assert audit.actor_id == shop.users["omar"] and audit.details["comment"] == body["comment"]
    [event] = await shop.rows("SELECT payload FROM outbox WHERE event_type = 'sales_hold.released'")
    assert event.payload["reason"] == "by_person"
    assert "comment" not in event.payload  # the person's words stay in the audit row
    [task] = await shop.rows("SELECT status FROM ar_tasks WHERE details->>'reason' = 'sales_hold'")
    assert task.status == "done"


async def test_the_settings_are_for_the_admin_with_their_ranges(shop: Shop) -> None:
    async with client(shop.app) as c:
        got = await c.get(SETTINGS, headers=shop.auth("admin"))
        assert got.json() == {"min_amount": "100000.00", "window_days": 90}
        assert (await c.get(SETTINGS, headers=shop.auth("omar"))).status_code == 403
        for bad in (
            {"min_amount": "0", "window_days": 90},
            {"min_amount": "100000000.01", "window_days": 90},
            {"min_amount": "1.234", "window_days": 90},
            {"min_amount": "100000", "window_days": 0},
            {"min_amount": "100000", "window_days": 366},
        ):
            r = await c.put(SETTINGS, headers=shop.auth("admin"), json=bad)
            assert r.status_code == 422, bad
        ok = {"min_amount": "250000.00", "window_days": 365}
        assert (await c.put(SETTINGS, headers=shop.auth("omar"), json=ok)).status_code == 403
        put = await c.put(SETTINGS, headers=shop.auth("admin"), json=ok)
        assert put.status_code == 200 and put.json() == ok
    [audit] = await shop.rows(
        "SELECT details FROM audit_log WHERE action = 'sales_hold_settings.changed'"
    )
    assert audit.details["before"] == {"min_amount": "100000.00", "window_days": 90}
    assert audit.details["after"] == ok
    # The next evaluation uses them: AED 245,000 is now below the minimum.
    report = await evaluate_sales_holds(shop.app.state.sessionmaker, shop.tenant_id, today=AS_OF)
    assert report.released == 1
