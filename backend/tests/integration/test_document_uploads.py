"""P2-11 against the real Postgres (RLS, the CHECKs and partial unique indexes), summaries and
navigation from the 3.5 recordings (replay): a company with no contracts uploads TechMart's
MSA and the three policies from the web app's API → each `ready` with its tree → the dispute
agent's `find_clause` answers the TechMart damage question with §7.3 (the 3.5 proof, now
through the upload). Then: the same file twice is refused; an analyst may list but not
upload (403); a replacement keeps the old contract in use until it is ready, then removes it
(row, tree, object; `document.replaced`); a failed indexing keeps the old one; the workflow's
activities under `ActivityEnvironment`; delete is audited; another tenant sees nothing.
(Migration 0032 up/down and "the models match the database" are `test_migrations.py`'s
generic tests; forced RLS on every tenant table is `test_rls.py`'s.)
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from temporalio.testing import ActivityEnvironment

from cashflow.config import REPO_ROOT
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ConnectionKind, DocumentKind, LlmMode, Role
from cashflow.documents import lookup, uploads
from cashflow.documents.index import object_key
from cashflow.llm.gateway import LlmGateway, build_gateway
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.document_activities import DocumentActivities, DocumentAiActivities
from cashflow.workflows.types import DocumentFailure, DocumentIndexed, DocumentUploadRef
from tests.integration.helpers import (
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
    settings_for_tests,
)

pytestmark = pytest.mark.integration

TABLES = (
    "llm_usage",
    "document_uploads",
    "document_nodes",
    "documents",
    "outbox",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "connections",
    "users",
)
CORPUS = REPO_ROOT / "corpus"
TECHMART_MSA = CORPUS / "msas" / "msa_01_techmart.pdf"
POLICIES = sorted((CORPUS / "policies").glob("*.pdf"))
TECHMART = "TechMart Electronics LLC"
TECHMART_DAMAGE = "What is TechMart's damage claim notification window?"  # rag-p-001
# The same contract as a new file (a different SHA-256, the same text: its summaries replay).
REVISED_MSA = TECHMART_MSA.read_bytes() + b"\n% revised copy\n"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


class Company:
    def __init__(self, app: FastAPI, tenant_id: uuid.UUID, users: dict[Role, uuid.UUID]) -> None:
        self.app, self.tenant_id, self.users = app, tenant_id, users
        self.sessions = app.state.sessionmaker
        self.store: MemoryObjectStore = app.state.object_store

    def gateway(self) -> LlmGateway:
        return build_gateway(
            settings_for_tests(llm_mode=LlmMode.REPLAY),
            self.sessions,
            self.app.state.redis,
            providers={},
        )

    def auth(self, role: Role) -> dict[str, str]:
        return bearer(self.app, self.users[role], self.tenant_id, role)

    async def rows(self, sql: str, tenant: uuid.UUID | None = None, **params: Any) -> list[Any]:
        async with tenant_transaction(self.sessions, tenant or self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def customer(self, name: str) -> uuid.UUID:
        (row,) = await self.rows("SELECT id FROM customers WHERE name = :n", n=name)
        customer_id: uuid.UUID = row.id
        return customer_id

    async def upload(
        self, data: bytes, role: Role = Role.CONTROLLER, **query: object
    ) -> httpx2.Response:
        params = {k: str(v) for k, v in query.items() if v is not None}
        async with client(self.app) as c:
            return await c.post(
                "/api/v1/documents",
                params=params,
                content=data,
                headers=self.auth(role) | {"Content-Type": "application/octet-stream"},
            )

    async def listing(self, role: Role = Role.VIEWER) -> dict[str, Any]:
        async with client(self.app) as c:
            r = await c.get("/api/v1/documents", headers=self.auth(role))
        assert r.status_code == 200, r.text
        body: dict[str, Any] = r.json()
        return body


async def _tenant(app: FastAPI, prefix: str) -> tuple[uuid.UUID, dict[Role, uuid.UUID]]:
    tid = uuid.uuid4()
    users: dict[Role, uuid.UUID] = {}
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"{prefix}-{tid.hex[:8]}"},
        )
        for role in Role:
            users[role] = (
                await s.execute(
                    text(
                        "INSERT INTO users (tenant_id, email, display_name, role)"
                        " VALUES (:t, :e, :d, :r) RETURNING id"
                    ),
                    {
                        "t": tid,
                        "e": f"{role.value}@{prefix}.example.ae",
                        "d": f"{role.value.title()} person",
                        "r": role.value,
                    },
                )
            ).scalar_one()
    return tid, users


@pytest.fixture
async def company() -> AsyncIterator[Company]:
    async with running_app(llm_mode=LlmMode.REPLAY) as app:
        await app.state.redis.flushdb()
        app.state.object_store = MemoryObjectStore()
        tid, users = await _tenant(app, "upl")
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            conn = await create_connection(
                s,
                kms_from_settings(app.state.settings),
                tenant_id=tid,
                kind=ConnectionKind.ODOO,
                display_name="Odoo (demo)",
                config={"url": "fake://corpus", "database": "rimalcrest"},
                secret=secrets.token_urlsafe(16),
            )
        await run_erp_sync(app.state.sessionmaker, tid, conn.id, FakeErpConnector())
        c = Company(app, tid, users)
        yield c
        await drop_tenant(app, tid, TABLES)
        await app.state.redis.flushdb()


def _problem(r: httpx2.Response, status: int, slug: str) -> None:
    assert r.status_code == status, r.text
    assert r.json()["type"] == f"https://cashflow.ae/errors/{slug}", r.text


async def _upload_demo_set(c: Company) -> uuid.UUID:
    techmart = await c.customer(TECHMART)
    r = await c.upload(
        TECHMART_MSA.read_bytes(), kind="msa", customer_id=techmart, file_name=TECHMART_MSA.name
    )
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "ready" and r.json()["reason"] is None
    for path in POLICIES:
        r = await c.upload(path.read_bytes(), Role.TENANT_ADMIN, kind="policy", file_name=path.name)
        assert r.status_code == 202 and r.json()["status"] == "ready", r.text
    return techmart


# ------------------------------------------------------------------ the proof


async def test_uploaded_contracts_answer_the_techmart_damage_question(company: Company) -> None:
    c = company
    techmart = await _upload_demo_set(c)

    listing = await c.listing(Role.VIEWER)  # every role may see the list
    assert listing["indexing"] is False
    msa = next(i for i in listing["items"] if i["kind"] == "msa")
    assert (msa["customer_name"], msa["status"], msa["uploaded_by"]) == (
        TECHMART,
        "ready",
        "Controller person",
    )
    assert msa["sections"] > 0 and msa["pages"] >= 1 and msa["file_name"] == TECHMART_MSA.name
    assert sorted(i["kind"] for i in listing["items"]) == ["msa"] + ["policy"] * len(POLICIES)

    (doc,) = await c.rows("SELECT sha256, object_key FROM documents WHERE kind = 'msa'")
    assert doc.object_key == object_key(c.tenant_id, doc.sha256) in c.store.objects
    async with client(c.app) as h:  # the upload form's customer picker
        picked = (await h.get("/api/v1/customers", headers=c.auth(Role.VIEWER))).json()["items"]
    contracts = {p["name"]: p["has_contract"] for p in picked}
    assert contracts[TECHMART] is True and sum(contracts.values()) == 1

    got = await lookup.find_clause(c.sessions, c.gateway(), c.tenant_id, techmart, TECHMART_DAMAGE)
    first = got.clauses[0]
    assert (first.section_no, first.title) == ("7.3", "Damaged Goods Claims")
    assert "within 7 Business Days of the delivery date" in " ".join(first.text.split())

    events = await c.rows("SELECT event_type, count(*) AS n FROM outbox GROUP BY event_type")
    by_type = {e.event_type: e.n for e in events}
    assert by_type["document.uploaded"] == by_type["document.indexed"] == 1 + len(POLICIES)
    audit = await c.rows(
        "SELECT action, actor_id FROM audit_log WHERE action = 'document.uploaded'"
        " ORDER BY seq LIMIT 1"
    )
    assert audit[0].actor_id == c.users[Role.CONTROLLER]


async def test_the_same_file_twice_is_refused(company: Company) -> None:
    c = company
    await _upload_demo_set(c)
    r = await c.upload(POLICIES[0].read_bytes(), kind="policy", file_name="again.pdf")
    _problem(r, 409, "already-uploaded")
    assert r.json()["title"] == "This file is already uploaded"


async def test_an_analyst_can_list_but_not_upload_or_delete(company: Company) -> None:
    c = company
    r = await c.upload(POLICIES[0].read_bytes(), Role.ANALYST, kind="policy", file_name="p.pdf")
    _problem(r, 403, "forbidden")
    assert (await c.listing(Role.ANALYST))["items"] == []
    async with client(c.app) as h:
        r = await h.delete(f"/api/v1/documents/{uuid.uuid4()}", headers=c.auth(Role.ANALYST))
    _problem(r, 403, "forbidden")


async def test_files_that_are_not_text_pdfs_are_refused_before_storing(company: Company) -> None:
    c = company
    r = await c.upload(b"PK\x03\x04 not a pdf", kind="policy", file_name="contract.pdf")
    _problem(r, 422, "not-a-pdf")
    r = await c.upload(b"%PDF-1.7\n" + b"0" * uploads.MAX_FILE_BYTES, kind="policy", file_name="x")
    _problem(r, 413, "file-too-large")
    r = await c.upload(POLICIES[0].read_bytes(), kind="msa", file_name="no-customer.pdf")
    _problem(r, 422, "customer-required")
    assert c.store.objects == {}
    assert await c.rows("SELECT id FROM document_uploads") == []


# ------------------------------------------------------------------ replace


async def test_a_new_contract_replaces_the_old_one_only_once_it_is_ready(
    company: Company,
) -> None:
    c = company
    techmart = await _upload_demo_set(c)
    (old,) = await c.rows("SELECT id, object_key FROM documents WHERE kind = 'msa'")

    upload_id = await uploads.create_upload(
        c.sessions,
        c.store,
        c.tenant_id,
        c.users[Role.CONTROLLER],
        REVISED_MSA,
        uploads.check_pdf(REVISED_MSA),
        kind=DocumentKind.MSA,
        customer_id=techmart,
        replaces=None,  # an MSA always replaces the customer's current one
        # No typed title: the PDF's own (the navigation outline names it, and its answer
        # is recorded for that title).
        title=None,
        file_name="techmart-revised.pdf",
    )
    (queued,) = await c.rows(
        "SELECT status, replaces_document_id FROM document_uploads WHERE id = :u", u=upload_id
    )
    assert (queued.status, queued.replaces_document_id) == ("queued", old.id)
    # Still in use while the new one waits: the agent's candidates are the old contract.
    async with tenant_transaction(c.sessions, c.tenant_id) as s:
        trees = await lookup.candidate_trees(s, techmart)
    assert [t.document_id for t in trees if t.kind is DocumentKind.MSA] == [old.id]
    # A second replacement while this one is in flight is refused.
    with pytest.raises(uploads.UploadRefused) as caught:
        await uploads.create_upload(
            c.sessions,
            c.store,
            c.tenant_id,
            c.users[Role.CONTROLLER],
            REVISED_MSA + b"% again\n",
            uploads.check_pdf(REVISED_MSA + b"% again\n"),
            kind=DocumentKind.MSA,
            customer_id=techmart,
            replaces=None,
            title=None,
            file_name="third.pdf",
        )
    assert caught.value.slug == "upload-in-flight"

    env = ActivityEnvironment()
    ai = DocumentAiActivities(c.sessions, c.gateway(), c.store)
    ref = DocumentUploadRef(str(c.tenant_id), str(upload_id))
    done = await env.run(ai.index_document_upload, ref)
    assert done.status == "ready" and done.document_id is not None

    msas = await c.rows("SELECT id FROM documents WHERE kind = 'msa'")
    assert [str(m.id) for m in msas] == [done.document_id] != [str(old.id)]
    left = await c.rows("SELECT count(*) AS n FROM document_nodes WHERE document_id = :d", d=old.id)
    assert left[0].n == 0
    assert old.object_key not in c.store.objects
    (replaced,) = await c.rows("SELECT payload FROM outbox WHERE event_type = 'document.replaced'")
    assert replaced.payload["document_id"] == str(old.id)
    assert replaced.payload["replaced_by_document_id"] == done.document_id
    # The agent now reads the new contract (the same text: the same answer).
    got = await lookup.find_clause(c.sessions, c.gateway(), c.tenant_id, techmart, TECHMART_DAMAGE)
    assert got.clauses[0].section_no == "7.3" and "TechMart" in got.clauses[0].document_title
    # Run again (a retried activity): nothing changes, no model call.
    again = await env.run(ai.index_document_upload, ref)
    assert again == done


async def test_a_failed_replacement_keeps_the_old_policy(company: Company) -> None:
    c = company
    await _upload_demo_set(c)
    (old,) = await c.rows("SELECT id FROM documents WHERE title = 'Credit Policy'")
    revised = POLICIES[1].read_bytes() + b"\n% revised\n"
    upload_id = await uploads.create_upload(
        c.sessions,
        c.store,
        c.tenant_id,
        c.users[Role.TENANT_ADMIN],
        revised,
        uploads.check_pdf(revised),
        kind=DocumentKind.POLICY,
        customer_id=None,
        replaces=old.id,
        title=None,
        file_name="credit-2027.pdf",
    )
    ref = DocumentUploadRef(str(c.tenant_id), str(upload_id))
    # The workflow's fallback after the retries are spent (an outage).
    env = ActivityEnvironment()
    io = DocumentActivities(c.sessions, c.store)
    failed = await env.run(
        io.fail_document_upload,
        DocumentFailure(ref.tenant_id, ref.upload_id, uploads.REASON_UNAVAILABLE),
    )
    assert failed == DocumentIndexed("failed", reason=uploads.REASON_UNAVAILABLE)
    assert await c.rows("SELECT id FROM documents WHERE id = :d", d=old.id)  # still there
    listing = await c.listing()
    row = next(i for i in listing["items"] if i["id"] == str(upload_id))
    assert (row["status"], row["reason"]) == ("failed", uploads.REASON_UNAVAILABLE)
    assert listing["indexing"] is False
    # A late indexing attempt after the failure changes nothing.
    ai = DocumentAiActivities(c.sessions, c.gateway(), c.store)
    late = await env.run(ai.index_document_upload, ref)
    assert late.status == "failed"
    assert len(await c.rows("SELECT id FROM documents WHERE kind = 'policy'")) == len(POLICIES)
    (event,) = await c.rows("SELECT payload FROM outbox WHERE event_type = 'document.index_failed'")
    assert event.payload["reason"] == uploads.REASON_UNAVAILABLE

    # The failed upload is dismissed; the same file may then be tried again.
    async with client(c.app) as h:
        r = await h.delete(f"/api/v1/documents/{upload_id}", headers=c.auth(Role.CONTROLLER))
    assert r.status_code == 200 and r.json() == {"deleted": "upload"}, r.text
    r = await c.upload(
        revised,
        kind="policy",
        replaces_document_id=old.id,
        title="  Credit Policy   2027 ",
        file_name="credit.pdf",
    )
    assert r.status_code == 202 and r.json()["status"] == "ready", r.text
    assert not await c.rows("SELECT id FROM documents WHERE id = :d", d=old.id)
    (new,) = await c.rows("SELECT title FROM documents WHERE id = :d", d=r.json()["document_id"])
    assert new.title == "Credit Policy 2027"  # the typed title wins over the PDF's own


# ------------------------------------------------------------------ delete and isolation


async def test_delete_removes_row_tree_and_object_and_is_audited(company: Company) -> None:
    c = company
    await _upload_demo_set(c)
    (doc,) = await c.rows("SELECT id, object_key FROM documents WHERE kind = 'msa'")
    async with client(c.app) as h:
        r = await h.delete(f"/api/v1/documents/{doc.id}", headers=c.auth(Role.CONTROLLER))
        assert r.status_code == 200 and r.json() == {"deleted": "document"}, r.text
        again = await h.delete(f"/api/v1/documents/{doc.id}", headers=c.auth(Role.CONTROLLER))
    _problem(again, 404, "not-found")
    assert not await c.rows("SELECT id FROM documents WHERE id = :d", d=doc.id)
    assert not await c.rows("SELECT id FROM document_nodes WHERE document_id = :d", d=doc.id)
    assert not await c.rows("SELECT id FROM document_uploads WHERE kind = 'msa'")
    assert doc.object_key not in c.store.objects
    (audit,) = await c.rows(
        "SELECT actor_id, subject_id FROM audit_log WHERE action = 'document.deleted'"
    )
    assert (audit.actor_id, audit.subject_id) == (c.users[Role.CONTROLLER], doc.id)
    (event,) = await c.rows("SELECT payload FROM outbox WHERE event_type = 'document.deleted'")
    assert event.payload["deleted_by"] == str(c.users[Role.CONTROLLER])


async def test_another_tenant_sees_none_of_the_uploads(company: Company) -> None:
    c = company
    await _upload_demo_set(c)
    other, other_users = await _tenant(c.app, "upl-b")
    try:
        assert (await c.rows("SELECT count(*) AS n FROM document_uploads", other))[0].n == 0
        b = Company(c.app, other, other_users)
        assert (await b.listing(Role.TENANT_ADMIN))["items"] == []
        (doc,) = await c.rows("SELECT id FROM documents WHERE kind = 'msa'")
        async with client(c.app) as h:
            r = await h.delete(f"/api/v1/documents/{doc.id}", headers=b.auth(Role.TENANT_ADMIN))
        _problem(r, 404, "not-found")
        # The same file in another company is that company's own (not a duplicate).
        r = await b.upload(
            POLICIES[0].read_bytes(), Role.TENANT_ADMIN, kind="policy", file_name="p.pdf"
        )
        assert r.status_code == 202 and r.json()["status"] == "ready", r.text
    finally:
        await drop_tenant(c.app, other, TABLES)
