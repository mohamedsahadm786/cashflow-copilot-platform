"""Dispute triage against Postgres + Redis (phase 3.6), from the dispute eval's recordings.

The proof: one dispute email (the eval's `gen-d-001`, TechMart, 1 damaged TV with photos and
the delivery note) goes through the production activities (ActivityEnvironment): classified
and extracted (quarantined), `open_dispute` (twice: one row, one `ar.dispute.opened`, one
audit row), then `recommend_dispute` (twice: the second makes no model call). The agent
replays its recorded run: tool results stored as `dispute_evidence` rows with excerpts from
our records only (never the email's text), one `dispute.tool_called` audit row per call,
the checked recommendation (full credit of AED 4,299.00), status `recommended`, one
`ar.dispute.recommended`. Another tenant sees none of it (RLS). And the tools' scoping:
another customer's invoice, bad arguments, an over-long question → refused and audited.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text, update
from temporalio.testing import ActivityEnvironment

from cashflow.auth.approvals import seed_default_limits
from cashflow.config import REPO_ROOT
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ConnectionKind, DisputeClaimType, DisputeStatus, LlmMode
from cashflow.db.models.search import Dispute
from cashflow.disputes.case import load_case
from cashflow.disputes.history import corpus_past_disputes, load_past_disputes
from cashflow.disputes.tools import DisputeTools
from cashflow.disputes.triage import dispute_id_for
from cashflow.documents.corpus import index_corpus_documents
from cashflow.llm.gateway import LlmGateway, build_gateway
from cashflow.search.index import dispute_sources, index_sources
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.dispute_activities import DisputeActivities, DisputeAiActivities
from cashflow.workflows.mail_activities import MailAiActivities
from cashflow.workflows.types import DisputeRef, EmailToClassify, TriageRef
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app, settings_for_tests

sys.path.insert(0, str(REPO_ROOT / "evals" / "disputes"))
from dispute_cases import Case, load_cases

pytestmark = pytest.mark.integration

TABLES = (
    "dispute_evidence",
    "disputes",
    "embeddings",
    "llm_usage",
    "outbox",
    "extracted_email_facts",
    "email_messages",
    "document_nodes",
    "documents",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "approval_limits",
    "connections",
)
CASE_ID = "gen-d-001"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@dataclass
class World:
    app: FastAPI
    tenant_id: uuid.UUID
    connection_id: uuid.UUID

    @property
    def sessions(self) -> Any:
        return self.app.state.sessionmaker

    def gateway(self) -> LlmGateway:
        return build_gateway(
            settings_for_tests(llm_mode=LlmMode.REPLAY),
            self.sessions,
            self.app.state.redis,
            providers={},
        )

    async def rows(self, sql: str, **params: object) -> list[Any]:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def count(self, sql: str, **params: object) -> int:
        return int((await self.rows(sql, **params))[0][0])


async def _tenant(app: FastAPI, *, full: bool) -> World:
    tid = uuid.uuid4()
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"dsp-{tid.hex[:8]}"},
        )
        conn = await create_connection(
            s,
            kms_from_settings(app.state.settings),
            tenant_id=tid,
            kind=ConnectionKind.GMAIL,
            display_name="AR mailbox",
            config={"url": "fake://corpus", "mailbox": f"ar-{tid.hex[:8]}@example.com"},
            secret=None,
        )
        await seed_default_limits(s, tid)
    world = World(app, tid, conn.id)
    if full:
        sessions = app.state.sessionmaker
        await run_erp_sync(sessions, tid, conn.id, FakeErpConnector())
        gateway = world.gateway()
        async with tenant_transaction(sessions, tid) as s:
            await load_past_disputes(s, tid, corpus_past_disputes())
            sources = await dispute_sources(s)
        await index_sources(sessions, gateway, tid, sources)
        await index_corpus_documents(sessions, gateway, MemoryObjectStore(), tid)
    return world


@pytest.fixture
async def worlds() -> AsyncIterator[tuple[World, World]]:
    async with running_app() as app:
        await app.state.redis.flushdb()
        a = await _tenant(app, full=True)
        b = await _tenant(app, full=False)
        yield a, b
        for w in (a, b):
            await drop_tenant(app, w.tenant_id, TABLES)
        await app.state.redis.flushdb()


def _case() -> Case:
    cases, _ = load_cases()
    return next(c for c in cases if c.id == CASE_ID)


async def _email(w: World, case: Case) -> uuid.UUID:
    """The case's email as `fetch_email` stores it (the eval's own helper's columns)."""
    received = dt.datetime.fromisoformat(case.received_at)
    sha = hashlib.sha256(f"{case.subject}\n{case.body}".encode()).hexdigest()
    rows = await w.rows(
        "INSERT INTO email_messages (tenant_id, connection_id, provider_message_id, from_email,"
        " subject, received_at, object_key, size_bytes, sha256, body_text, attachments)"
        " VALUES (:t, :c, :m, :f, :s, :r, :k, :n, :h, :b, CAST(:a AS jsonb)) RETURNING id",
        t=w.tenant_id,
        c=w.connection_id,
        m=case.id,
        f=case.sender.lower(),
        s=case.subject,
        r=received,
        k=f"tenants/{w.tenant_id}/email/{received.date()}/{sha}.eml",
        n=len(case.body.encode()),
        h=sha,
        b=case.body,
        a=json.dumps(case.attachments),
    )
    email_id: uuid.UUID = rows[0][0]
    return email_id


async def test_a_dispute_email_becomes_a_checked_recommendation_under_rls(
    worlds: tuple[World, World],
) -> None:
    a, b = worlds
    case = _case()
    email_id = await _email(a, case)
    env = ActivityEnvironment()
    ai = MailAiActivities(a.sessions, a.gateway())
    ref = EmailToClassify(str(a.tenant_id), str(email_id))
    assert (await env.run(ai.classify_email, ref)).classification == "dispute"
    assert (await env.run(ai.extract_email_facts, ref)).is_valid is True

    io = DisputeActivities(a.sessions)
    dispute_id = dispute_id_for(str(a.tenant_id), str(email_id))
    triage = TriageRef(str(a.tenant_id), str(email_id), str(dispute_id))
    first = await env.run(io.open_dispute, triage)
    again = await env.run(io.open_dispute, triage)
    assert (first.outcome, again.outcome) == ("opened", "unchanged")
    [row] = await a.rows(
        "SELECT ref, status, claimed_amount, claim_type FROM disputes WHERE id = :i", i=dispute_id
    )
    assert (row.ref, row.status, row.claimed_amount, row.claim_type) == (
        "D-2026-0001",
        "investigating",
        Decimal("4299.00"),
        "damaged_goods",
    )
    assert await a.count("SELECT count(*) FROM outbox WHERE event_type = 'ar.dispute.opened'") == 1
    assert await a.count("SELECT count(*) FROM audit_log WHERE action = 'dispute.opened'") == 1

    # Our delivery record (the eval links it the same way; the email path has none yet).
    async with tenant_transaction(a.sessions, a.tenant_id) as s:
        await s.execute(
            update(Dispute)
            .where(Dispute.id == dispute_id)
            .values(delivered_on=dt.date.fromisoformat(case.delivered_on or ""))
        )

    agent = DisputeAiActivities(a.sessions, a.gateway())
    done = await env.run(agent.recommend_dispute, DisputeRef(str(a.tenant_id), str(dispute_id)))
    assert (done.outcome, done.action, done.escalation_required) == (
        "recommended",
        "full_credit",
        False,
    )
    [d] = await a.rows(
        "SELECT status, recommendation, recommended_amount FROM disputes WHERE id = :i",
        i=dispute_id,
    )
    assert d.status == "recommended" and d.recommended_amount == Decimal("4299.00")
    rec = d.recommendation
    assert rec["stop_reason"] == "answered" and rec["prompt"] == "dispute_agent@v1"
    evidence = await a.rows("SELECT handle, kind, tool, excerpt, run_id FROM dispute_evidence")
    assert len(evidence) >= 2 and len({e.run_id for e in evidence}) == 1
    handles = {e.handle for e in evidence}
    assert rec["claims"] and all(c["evidence_id"] in handles for c in rec["claims"])
    assert {e.kind for e in evidence} >= {"invoice_fact", "clause"}
    for e in evidence:  # trusted sources only: never the customer's words
        assert (
            case.body[:60] not in e.excerpt and "were damaged and cannot be sold" not in e.excerpt
        )
    tool_rows = await a.count("SELECT count(*) FROM audit_log WHERE action = 'dispute.tool_called'")
    assert tool_rows == rec["tool_calls"]
    assert await a.count("SELECT count(*) FROM audit_log WHERE action = 'dispute.recommended'") == 1
    assert (
        await a.count("SELECT count(*) FROM outbox WHERE event_type = 'ar.dispute.recommended'")
        == 1
    )

    calls = await a.count("SELECT count(*) FROM llm_usage")
    twice = await env.run(agent.recommend_dispute, DisputeRef(str(a.tenant_id), str(dispute_id)))
    assert (twice.outcome, twice.action) == ("unchanged", "full_credit")
    assert await a.count("SELECT count(*) FROM llm_usage") == calls  # no model call

    # Tenant B: nothing of A's dispute, evidence or events.
    for table in ("disputes", "dispute_evidence"):
        assert await b.count(f"SELECT count(*) FROM {table}") == 0  # noqa: S608
    async with tenant_transaction(b.sessions, b.tenant_id) as s:
        assert await load_case(s, dispute_id) is None


async def test_the_tools_are_scoped_to_the_dispute_customer(worlds: tuple[World, World]) -> None:
    a, _ = worlds
    techmart = (await a.rows("SELECT id FROM customers WHERE name = 'TechMart Electronics LLC'"))[
        0
    ][0]
    invoice = (await a.rows("SELECT id FROM invoices WHERE number = 'INV-2026-0001'"))[0][0]
    async with tenant_transaction(a.sessions, a.tenant_id) as s:
        s.add(
            Dispute(
                tenant_id=a.tenant_id,
                ref="D-2026-0099",
                customer_id=techmart,
                invoice_id=invoice,
                claim_type=DisputeClaimType.DAMAGED_GOODS,
                claimed_amount=Decimal("100.00"),
                status=DisputeStatus.INVESTIGATING,
                opened_on=dt.date(2026, 11, 1),
            )
        )
    dispute_id = (await a.rows("SELECT id FROM disputes WHERE ref = 'D-2026-0099'"))[0][0]
    async with tenant_transaction(a.sessions, a.tenant_id) as s:
        case = await load_case(s, dispute_id)
    assert case is not None
    tools = DisputeTools(a.sessions, a.gateway(), a.tenant_id, case, run_id=uuid.uuid4())

    other = await tools.run("get_invoice", {"invoice_ref": "INV-2026-0076"})  # Al Noor's
    missing = await tools.run("get_invoice", {"invoice_ref": "INV-2099-0001"})
    assert other.is_error and missing.is_error and other.content == missing.content  # no oracle
    extra = await tools.run("get_invoice", {"invoice_ref": "INV-2026-0001", "customer": "x"})
    long_q = await tools.run("find_clause", {"question": "x" * 501})
    unknown = await tools.run("approve_credit", {"amount": "1"})
    assert extra.is_error and long_q.is_error and unknown.is_error
    mine = await tools.run("get_invoice", {"invoice_ref": " inv-2026-0001 "})  # normalised
    assert not mine.is_error and json.loads(mine.content)["results"][0]["evidence_id"] == "E1"

    assert (
        await a.count("SELECT count(*) FROM dispute_evidence WHERE dispute_id = :d", d=dispute_id)
        == 1
    )
    audit = await a.rows(
        "SELECT details->>'tool' AS tool, details->>'outcome' AS outcome FROM audit_log"
        " WHERE action = 'dispute.tool_called' AND subject_id = :d ORDER BY seq",
        d=dispute_id,
    )
    assert [r.outcome for r in audit] == ["refused"] * 5 + ["ok"]
    assert audit[-2].tool == "approve_credit"
