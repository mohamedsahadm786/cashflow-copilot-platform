"""The AR dashboard against Postgres (phase 4.6). Runs in CI (`make test-int`); no model is
called ($0: the AI step below uses a scripted gateway).

The world of the matching tests (corpus ERP synced, the 13 bank files loaded and matched by
the rules), "today" = the corpus's `as_of_date` (read from `corpus/CORPUS.json`, never the
real date). What it proves:
1. **demo truth:** every dashboard number equals an independent SQL query for the same
   as_of (aging with SQL date arithmetic, DSO with SQL's own round, the cash split);
2. the MCP `aging_summary` reads the same numbers;
3. 8 SQL statements per dashboard;
4. a credit the AI step calls a refund leaves the auto-apply denominator;
5. every tenant role may read it; no token → 401; a future as_of → 422; another tenant sees
   none of it (RLS).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

import pytest
from redis.asyncio import Redis
from sqlalchemy import event, text

from cashflow.config import REPO_ROOT
from cashflow.db.enums import Role
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.schemas import BankReferenceFactsV2
from cashflow.matching.service import ai_match_line, match_new_lines
from cashflow.mcp import queries as q
from cashflow.metrics.dashboard import build_dashboard
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    REDIS_TEST_URL,
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
)
from tests.integration.test_ai_match_live import ScriptedGateway
from tests.integration.test_cash_matching import TABLES, World, _build

pytestmark = pytest.mark.integration

AS_OF = dt.date.fromisoformat(
    json.loads((REPO_ROOT / "corpus" / "CORPUS.json").read_text(encoding="utf-8"))["as_of_date"]
)
NOW = dt.datetime.combine(AS_OF, dt.time(12, 0), tzinfo=dt.UTC)
OPEN = "status IN ('open', 'partially_paid') AND open_amount > 0 AND currency = 'AED'"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def world() -> AsyncIterator[World]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    async with running_app() as app:
        app.state.today = lambda: AS_OF
        app.state.now = lambda: NOW
        w = await _build(app)
        await match_new_lines(app.state.sessionmaker, w.tenant_id)
        async with w.tx() as s:
            for role in (Role.VIEWER, Role.TENANT_ADMIN):
                w.users[role] = (
                    await s.execute(
                        text(
                            "INSERT INTO users (tenant_id, email, display_name, role)"
                            " VALUES (:t, :e, :e, :r) RETURNING id"
                        ),
                        {"t": w.tenant_id, "e": f"{role.value}@example.ae", "r": role.value},
                    )
                ).scalar_one()
        yield w
        await drop_tenant(app, w.tenant_id, TABLES)
    await r.flushdb()
    await r.aclose()


async def _dashboard(w: World, role: Role = Role.CONTROLLER, query: str = "") -> Any:
    async with client(w.app) as c:
        r = await c.get(
            f"/api/v1/dashboard{query}", headers=bearer(w.app, w.users[role], w.tenant_id, role)
        )
    assert r.status_code == 200, r.text
    return r.json()


async def _row(w: World, sql: str, **params: object) -> Any:
    async with w.tx() as s:
        return (await s.execute(text(sql), params)).one()


async def test_every_number_equals_independent_sql(world: World) -> None:
    w = world
    got = await _dashboard(w)
    assert got["as_of"] == AS_OF.isoformat() and got["currency"] == "AED"
    for block in ("ar", "dso", "aging", "cash", "queues"):
        assert got[block]["as_of"] == AS_OF.isoformat() and got[block]["definition"]

    # Aging and AR: SQL's own date arithmetic (date - date = days), no Python bucketing.
    edges = {
        "current": "CAST(:d AS date) - due_date <= 0",
        "days_1_30": "CAST(:d AS date) - due_date BETWEEN 1 AND 30",
        "days_31_60": "CAST(:d AS date) - due_date BETWEEN 31 AND 60",
        "days_61_90": "CAST(:d AS date) - due_date BETWEEN 61 AND 90",
        "days_over_90": "CAST(:d AS date) - due_date > 90",
    }
    for bucket in got["aging"]["buckets"]:
        amount, count = await _row(
            w,
            f"SELECT coalesce(sum(open_amount), 0), count(*) FROM invoices"  # noqa: S608
            f" WHERE {OPEN} AND {edges[bucket['key']]}",
            d=AS_OF,
        )
        assert (Decimal(bucket["amount"]), bucket["count"]) == (amount, count), bucket["key"]
    total, n, overdue, n_overdue = await _row(
        w,
        f"SELECT coalesce(sum(open_amount), 0), count(*),"  # noqa: S608
        " coalesce(sum(open_amount) FILTER (WHERE due_date < :d), 0),"
        f" count(*) FILTER (WHERE due_date < :d) FROM invoices WHERE {OPEN}",
        d=AS_OF,
    )
    assert total > 0 and n_overdue > 0  # the corpus has overdue AR on its as-of date
    assert (Decimal(got["ar"]["total_open"]), got["ar"]["open_count"]) == (total, n)
    assert (Decimal(got["ar"]["overdue"]), got["ar"]["overdue_count"]) == (overdue, n_overdue)
    assert Decimal(got["aging"]["total"]) == total

    # Top 10: the biggest overdue customer first, as SQL ranks them.
    top = got["aging"]["top_overdue"]
    (most,) = await _row(
        w,
        "SELECT max(o) FROM (SELECT sum(open_amount) AS o FROM invoices"  # noqa: S608
        f" WHERE {OPEN} AND due_date < :d GROUP BY customer_id) x",
        d=AS_OF,
    )
    assert 0 < len(top) <= 10 and Decimal(top[0]["overdue"]) == most
    assert [Decimal(c["overdue"]) for c in top] == sorted(
        (Decimal(c["overdue"]) for c in top), reverse=True
    )

    # DSO: the inputs and the result, with SQL's round (half away from zero).
    invoiced, count, dso = await _row(
        w,
        "WITH s AS (SELECT coalesce(sum(total_amount), 0) AS inv, count(*) AS n FROM invoices"
        " WHERE issue_date BETWEEN CAST(:d AS date) - 89 AND :d AND status <> 'cancelled'"
        " AND currency = 'AED')"
        " SELECT inv, n, CASE WHEN inv > 0 THEN round(:ar / inv * 90, 1) END FROM s",
        d=AS_OF,
        ar=total,
    )
    assert invoiced > 0
    assert (Decimal(got["dso"]["invoiced"]), got["dso"]["invoiced_count"]) == (invoiced, count)
    assert Decimal(got["dso"]["ar_open"]) == total
    assert Decimal(got["dso"]["days"]) == dso and got["dso"]["reason"] is None

    # Cash: credit lines with a value date in the 30 days, by status.
    r1, waiting, unmatched, lines = await _row(
        w,
        "SELECT count(*) FILTER (WHERE l.status = 'auto_applied' AND EXISTS ("
        "   SELECT 1 FROM payment_allocations a WHERE a.bank_line_id = l.id"
        "   AND a.status = 'applied' AND a.method = 'rule:reference+amount+payer')),"
        " count(*) FILTER (WHERE l.status IN ('review', 'approved', 'rejected')),"
        " count(*) FILTER (WHERE l.status = 'unmatched'), count(*)"
        " FROM bank_lines l WHERE l.direction = 'credit' AND l.currency = 'AED'"
        " AND l.value_date BETWEEN CAST(:d AS date) - 29 AND :d",
        d=AS_OF,
    )
    cash = got["cash"]
    assert lines > 0 and cash["total"] == lines and cash["excluded_not_customer"] == 0
    assert cash["auto_applied_r1"]["count"] == r1
    assert cash["waiting_review"]["count"] == waiting
    assert cash["unmatched"]["count"] == unmatched
    parts = ("auto_applied_r1", "auto_applied_other", "approved_suggestion", "matched_by_hand",
             "waiting_review", "unmatched", "not_yet_matched")  # fmt: skip
    assert sum(cash[p]["count"] for p in parts) == lines
    expected_rate = (Decimal(r1) * 100 / Decimal(lines)).quantize(Decimal("0.1"), ROUND_HALF_UP)
    assert Decimal(cash["auto_apply_rate"]) == expected_rate
    assert cash["label"] == "auto-apply rate (last 30 days)"

    # Queues: proposals waiting and open tasks, counted directly.
    (proposals,) = await _row(
        w,
        "SELECT count(DISTINCT proposal_id) FROM payment_allocations"
        " WHERE status IN ('pending_review', 'awaiting_controller')",
    )
    (tasks,) = await _row(w, "SELECT count(*) FROM ar_tasks WHERE status = 'open'")
    waiting_rows = {x["kind"]: x for x in got["queues"]["waiting"]}
    assert waiting_rows["payment_proposals"]["count"] == proposals
    assert got["queues"]["tasks_total"] == tasks
    unmatched_tasks = next(t for t in got["queues"]["tasks"] if t["kind"] == "unmatched_cash")
    (n_unmatched_tasks,) = await _row(
        w, "SELECT count(*) FROM ar_tasks WHERE status = 'open' AND kind = 'unmatched_cash'"
    )
    assert unmatched_tasks["count"] == n_unmatched_tasks


async def test_the_mcp_tool_reads_the_same_aging(world: World) -> None:
    got = await _dashboard(world)
    async with world.tx() as s:
        mcp = await q.aging(s, AS_OF, "customer", 50, None)
    (aed,) = [t for t in mcp.totals if t.currency == "AED"]
    assert [aed.current, aed.days_1_30, aed.days_31_60, aed.days_61_90, aed.days_over_90] == [
        b["amount"] for b in got["aging"]["buckets"]
    ]
    overdue = [(r.customer.name, r.total_overdue) for r in mcp.customers if r.customer]
    assert overdue[: len(got["aging"]["top_overdue"])] == [
        (c["name"], c["overdue"]) for c in got["aging"]["top_overdue"]
    ]


async def test_one_dashboard_is_eight_sql_statements(world: World) -> None:
    statements: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    async with tenant_transaction(world.app.state.sessionmaker, world.tenant_id) as s:
        engine = s.bind.sync_engine  # type: ignore[union-attr]
        event.listen(engine, "before_cursor_execute", count)
        try:
            await build_dashboard(s, AS_OF, NOW)
        finally:
            event.remove(engine, "before_cursor_execute", count)
    assert len(statements) == 8, statements


async def test_a_credit_the_ai_calls_a_refund_leaves_the_denominator(world: World) -> None:
    w = world
    line_id, value_date = await _row(
        w,
        "SELECT l.id, l.value_date FROM bank_lines l JOIN ar_tasks t"
        " ON t.details->>'bank_line_id' = l.id::text AND t.status = 'open'"
        " WHERE l.status = 'unmatched' AND jsonb_array_length(t.details->'candidates') > 0"
        " ORDER BY l.value_date, l.line_no LIMIT 1",  # the line the AI tests use
    )
    query = f"?as_of={value_date.isoformat()}"  # the window ends on the line's own day
    before = (await _dashboard(w, query=query))["cash"]
    refund = BankReferenceFactsV2(
        invoice_refs=[],
        payer_name=None,
        mentions_bank_charges=False,
        language="en",
        payment_kind="refund",
    )
    gw = ScriptedGateway(refund)
    out = await ai_match_line(w.app.state.sessionmaker, cast(LlmGateway, gw), w.tenant_id, line_id)
    assert out.status.value == "unmatched" and gw.calls == 1  # the matcher was never asked
    (kind,) = await _row(
        w,
        "SELECT details->>'payment_kind' FROM ar_tasks"
        " WHERE details->>'bank_line_id' = :l AND status = 'open'",
        l=str(line_id),
    )
    assert kind == "refund"
    after = (await _dashboard(w, query=query))["cash"]
    assert after["excluded_not_customer"] == before["excluded_not_customer"] + 1
    assert after["total"] == before["total"] - 1
    assert after["unmatched"]["count"] == before["unmatched"]["count"] - 1
    assert after["auto_applied_r1"]["count"] == before["auto_applied_r1"]["count"]


async def test_every_role_reads_it_and_nobody_else(world: World) -> None:
    w = world
    for role in (Role.VIEWER, Role.ANALYST, Role.CONTROLLER, Role.TENANT_ADMIN):
        assert (await _dashboard(w, role))["ar"]["total_open"]
    async with client(w.app) as c:
        assert (await c.get("/api/v1/dashboard")).status_code == 401
        auth = bearer(w.app, w.users[Role.ANALYST], w.tenant_id, Role.ANALYST)
        future = (AS_OF + dt.timedelta(days=1)).isoformat()
        r = await c.get(f"/api/v1/dashboard?as_of={future}", headers=auth)
        assert r.status_code == 422 and r.json()["type"].endswith("/bad-as-of")
        r = await c.get("/api/v1/dashboard?as_of=yesterday", headers=auth)
        assert r.status_code == 422


async def test_another_tenant_sees_none_of_it(world: World) -> None:
    w = world
    other = uuid.uuid4()
    async with tenant_transaction(w.app.state.sessionmaker, other) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": other, "s": f"dash-{other.hex[:8]}"},
        )
        bob = (
            await s.execute(
                text(
                    "INSERT INTO users (tenant_id, email, display_name, role)"
                    " VALUES (:t, 'bob@example.ae', 'Bob', 'controller') RETURNING id"
                ),
                {"t": other},
            )
        ).scalar_one()
    try:
        async with client(w.app) as c:
            r = await c.get("/api/v1/dashboard", headers=bearer(w.app, bob, other, Role.CONTROLLER))
        assert r.status_code == 200, r.text
        got = r.json()
        assert got["ar"]["total_open"] == "0.00" and got["ar"]["open_count"] == 0
        assert got["aging"]["top_overdue"] == [] and got["cash"]["total"] == 0
        assert got["dso"]["days"] is None and got["dso"]["reason"]
        assert got["cash"]["auto_apply_rate"] is None
        assert got["queues"]["tasks_total"] == 0
        assert all(x["count"] == 0 for x in got["queues"]["waiting"])
    finally:
        await drop_tenant(w.app, other, ("users",))
