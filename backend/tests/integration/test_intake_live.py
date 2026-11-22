"""The scheduled-intake activities against Postgres (BUILD_GUIDE 2.3c).

- `store_bank_file`: a corpus file dropped in the folder is loaded (S3 + rows) and moved to
  `processed/`; the same file dropped again is a `duplicate` (nothing new written); a file
  that isn't a bank statement is `rejected` and moved aside;
- `erp_sync` on the demo's `fake://corpus` connection: the first run creates the corpus
  customers and invoices, the second changes nothing; a fake connection is refused unless
  allowed (production).
"""

from __future__ import annotations

import shutil
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from temporalio.testing import ActivityEnvironment

from cashflow.config import REPO_ROOT
from cashflow.connectors.base import PermanentConnectorError
from cashflow.db.enums import ConnectionKind
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import create_connection
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.activities import ErpActivities, PollActivities
from cashflow.workflows.types import ErpSyncRef, FileRef, PollRef
from tests.integration.helpers import (
    drop_tenant,
    migrate_test_db,
    register_corpus_accounts,
    running_app,
)
from tests.integration.test_cash_matching import TABLES

pytestmark = pytest.mark.integration

FILE = REPO_ROOT / "corpus" / "bank_statements" / "statement_2026-11-05.mt940"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def tenant() -> AsyncIterator[tuple[FastAPI, uuid.UUID, str]]:
    async with running_app() as app:
        tid = uuid.uuid4()
        slug = f"in-{tid.hex[:8]}"
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
                {"i": tid, "s": slug},
            )
        await register_corpus_accounts(app, tid)
        yield app, tid, slug
        await drop_tenant(app, tid, TABLES)


async def test_a_dropped_file_is_loaded_once_and_moved_aside(
    tenant: tuple[FastAPI, uuid.UUID, str], tmp_path: Path
) -> None:
    app, tid, slug = tenant
    acts = PollActivities(app.state.sessionmaker, MemoryObjectStore(), tmp_path)
    folder = tmp_path / slug
    folder.mkdir()
    shutil.copy(FILE, folder / FILE.name)
    (folder / "notes.txt").write_text("not a bank statement", encoding="utf-8")

    files = await acts.list_bank_files(PollRef(str(tid), slug))
    assert [f.name for f in files] == ["notes.txt", FILE.name]
    results = {f.name: await acts.store_bank_file(f) for f in files}
    assert results[FILE.name].outcome == "loaded" and results[FILE.name].sha256
    assert results["notes.txt"].outcome == "rejected" and results["notes.txt"].error
    assert (folder / "processed" / FILE.name).exists()
    assert (folder / "rejected" / "notes.txt").exists()
    assert await acts.list_bank_files(PollRef(str(tid), slug)) == []

    # The bank sends the same file again: recognised by its SHA-256, nothing new is written.
    shutil.copy(FILE, folder / FILE.name)
    again = await acts.store_bank_file(FileRef(str(tid), slug, FILE.name, FILE.stat().st_size))
    assert again.outcome == "duplicate"
    assert again.statement_id == results[FILE.name].statement_id
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        assert (await s.execute(text("SELECT count(*) FROM bank_statements"))).scalar_one() == 1


async def test_a_dropped_file_for_another_account_is_moved_to_rejected(
    tenant: tuple[FastAPI, uuid.UUID, str], tmp_path: Path
) -> None:
    """2.4c: a misrouted statement in the tenant's folder is refused and put aside."""
    app, tid, slug = tenant
    acts = PollActivities(app.state.sessionmaker, MemoryObjectStore(), tmp_path)
    folder = tmp_path / slug
    folder.mkdir()
    foreign = FILE.read_bytes().replace(b"AE070330000110123456001", b"AE550990000000000009123")
    (folder / "misrouted.mt940").write_bytes(foreign)

    [ref] = await acts.list_bank_files(PollRef(str(tid), slug))
    result = await acts.store_bank_file(ref)
    assert result.outcome == "rejected" and "AE55…9123" in (result.error or "")
    assert (folder / "rejected" / "misrouted.mt940").exists()
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        assert (await s.execute(text("SELECT count(*) FROM bank_statements"))).scalar_one() == 0
        reason = text("SELECT details->>'reason' FROM ar_tasks")
        assert (await s.execute(reason)).scalar_one() == "unknown_bank_account"


async def test_erp_sync_on_the_demo_connection(tenant: tuple[FastAPI, uuid.UUID, str]) -> None:
    app, tid, _ = tenant
    kms = kms_from_settings(app.state.settings)
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        conn = await create_connection(
            s,
            kms,
            tenant_id=tid,
            kind=ConnectionKind.ODOO,
            display_name="demo",
            config={"url": "fake://corpus", "database": "x"},
            secret="k",  # noqa: S106  (a test value; the fake ERP ignores it)
        )
    ref = ErpSyncRef(str(tid), str(conn.id))
    env = ActivityEnvironment()  # gives the activity its context (heartbeats)
    acts = ErpActivities(app.state.sessionmaker, kms, allow_fake=True)
    first = await env.run(acts.erp_sync, ref)
    second = await env.run(acts.erp_sync, ref)
    assert first.customers_created >= 10 and first.invoices_created == 100
    assert (second.customers_created, second.invoices_created, second.events) == (0, 0, 0)

    production = ErpActivities(app.state.sessionmaker, kms, allow_fake=False)
    with pytest.raises(PermanentConnectorError, match="fake"):
        await env.run(production.erp_sync, ref)
