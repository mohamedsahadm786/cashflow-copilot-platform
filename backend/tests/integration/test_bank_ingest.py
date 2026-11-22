"""Loading bank files against Postgres + RustFS (BUILD_GUIDE 1.7 steps 3-4).

The phase's proof: all 13 corpus files load (66 lines, 39 payment events); the stored
original is byte-for-byte the uploaded file; the same file twice (also at the same moment)
is one statement; a bad file or a crash halfway leaves nothing behind.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from cashflow.bankfiles import BankFileError, ingest
from cashflow.bankfiles.accounts import UnknownBankAccountError, register_bank_account
from cashflow.bankfiles.ingest import IngestResult, ingest_bank_file
from cashflow.config import REPO_ROOT
from cashflow.db.enums import ActorType
from cashflow.storage.objects import (
    MemoryObjectStore,
    ObjectStore,
    S3ObjectStore,
    object_store_from_settings,
)
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    drop_tenant,
    migrate_test_db,
    register_corpus_accounts,
    running_app,
)

pytestmark = pytest.mark.integration

TABLES = ("outbox", "ar_tasks", "bank_lines", "bank_statements")
BANK_DIR = REPO_ROOT / "corpus" / "bank_statements"
FILES = sorted(BANK_DIR.iterdir())
AL_NOOR_DAY = BANK_DIR / "statement_2026-11-04.mt940"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


class Setup:
    def __init__(self, app: FastAPI, store: S3ObjectStore, tenant_id: uuid.UUID) -> None:
        self.app, self.store, self.tenant_id = app, store, tenant_id

    async def load(
        self, path: Any, store: ObjectStore | None = None, data: bytes | None = None
    ) -> IngestResult:
        return await ingest_bank_file(
            self.app.state.sessionmaker,
            store or self.store,
            tenant_id=self.tenant_id,
            file_name=path.name,
            data=path.read_bytes() if data is None else data,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
        )

    async def count(self, sql: str, tenant_id: uuid.UUID | None = None) -> int:
        async with tenant_transaction(
            self.app.state.sessionmaker, tenant_id or self.tenant_id
        ) as s:
            return int((await s.execute(text(sql))).scalar_one())


async def _new_tenant(app: FastAPI) -> uuid.UUID:
    tid = uuid.uuid4()
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"bk-{tid.hex[:8]}"},
        )
    await register_corpus_accounts(app, tid)
    return tid


@pytest.fixture
async def setup() -> AsyncIterator[Setup]:
    async with running_app(s3_bucket="cashflow-test") as app:
        store = object_store_from_settings(app.state.settings)
        await store.ensure_bucket()
        st = Setup(app, store, await _new_tenant(app))
        yield st
        await drop_tenant(app, st.tenant_id, TABLES)


# ================================================================== the proof
async def test_all_13_corpus_files_load(setup: Setup) -> None:
    results = [await setup.load(p) for p in FILES]

    assert all(r.created for r in results)
    assert sum(r.line_count for r in results) == 66
    assert sum(r.credit_count for r in results) == 39
    assert await setup.count("SELECT count(*) FROM bank_statements") == 13
    assert await setup.count("SELECT count(*) FROM bank_lines") == 66
    assert await setup.count("SELECT count(*) FROM bank_lines WHERE status = 'new'") == 39
    assert await setup.count("SELECT count(*) FROM bank_lines WHERE status = 'ignored'") == 27
    assert (
        await setup.count(
            "SELECT count(*) FROM bank_lines WHERE unapplied_amount = amount AND direction ="
            " 'credit'"
        )
        == 39
    )
    assert (
        await setup.count("SELECT count(*) FROM outbox WHERE event_type = 'ar.bank_line.received'")
        == 39
    )
    assert (
        await setup.count("SELECT count(*) FROM audit_log WHERE action = 'bank_statement.ingested'")
        == 13
    )
    # The stored original is exactly what was uploaded, under the tenant's prefix.
    for path, result in zip(FILES, results, strict=True):
        assert result.object_key.startswith(f"tenants/{setup.tenant_id}/bank/")
        assert await setup.store.get(setup.tenant_id, result.object_key) == path.read_bytes()


async def test_the_al_noor_line_and_its_event(setup: Setup) -> None:
    await setup.load(AL_NOOR_DAY)
    async with tenant_transaction(setup.app.state.sessionmaker, setup.tenant_id) as s:
        line = (await s.execute(text("SELECT * FROM bank_lines WHERE amount = 78500"))).one()
        event = (
            await s.execute(
                text("SELECT * FROM outbox WHERE payload->>'bank_line_id' = :i"),
                {"i": str(line.id)},
            )
        ).one()
    assert (line.line_no, line.status, line.reference_text) == (4, "new", "Payment AED 78500")
    assert event.partition_key == f"{setup.tenant_id}:{line.statement_id}"
    assert event.payload["amount"] == "78500.00"
    assert event.payload["value_date"] == "2026-11-04"


async def test_the_same_file_twice_is_one_statement(setup: Setup) -> None:
    first = await setup.load(AL_NOOR_DAY)
    second = await setup.load(AL_NOOR_DAY)

    assert first.created and not second.created
    assert second.statement_id == first.statement_id
    assert (second.line_count, second.credit_count) == (8, 4)
    assert await setup.count("SELECT count(*) FROM bank_statements") == 1
    assert await setup.count("SELECT count(*) FROM bank_lines") == 8
    assert await setup.count("SELECT count(*) FROM outbox") == 4  # no new events
    assert await setup.count("SELECT count(*) FROM audit_log") == 1


async def test_the_same_file_at_the_same_moment_is_one_statement(setup: Setup) -> None:
    a, b = await asyncio.gather(setup.load(AL_NOOR_DAY), setup.load(AL_NOOR_DAY))

    assert a.statement_id == b.statement_id
    assert sorted([a.created, b.created]) == [False, True]
    assert await setup.count("SELECT count(*) FROM bank_statements") == 1
    assert await setup.count("SELECT count(*) FROM outbox") == 4


async def test_a_renamed_copy_is_still_the_same_file(setup: Setup, tmp_path: Any) -> None:
    copy = tmp_path / "renamed.txt"
    copy.write_bytes(AL_NOOR_DAY.read_bytes())
    await setup.load(AL_NOOR_DAY)
    assert not (await setup.load(copy)).created


async def test_another_tenant_loads_the_same_file_separately(setup: Setup) -> None:
    other = await _new_tenant(setup.app)
    try:
        await setup.load(AL_NOOR_DAY)
        theirs = await ingest_bank_file(
            setup.app.state.sessionmaker,
            setup.store,
            tenant_id=other,
            file_name=AL_NOOR_DAY.name,
            data=AL_NOOR_DAY.read_bytes(),
            actor_type=ActorType.SYSTEM,
            actor_id=None,
        )
        assert theirs.created
        assert theirs.object_key.startswith(f"tenants/{other}/")
        assert await setup.count("SELECT count(*) FROM bank_statements", other) == 1
        assert await setup.count("SELECT count(*) FROM bank_statements") == 1
    finally:
        await drop_tenant(setup.app, other, TABLES)


# ================================================================== nothing left behind
async def test_a_bad_file_writes_nothing_anywhere(setup: Setup) -> None:
    memory = MemoryObjectStore()
    broken = AL_NOOR_DAY.read_bytes().replace(b":62F:C261104AED1521630,89", b":62F:C261104AED1,00")
    with pytest.raises(BankFileError, match="doesn't balance"):
        await setup.load(AL_NOOR_DAY, store=memory, data=broken)

    assert memory.objects == {}
    assert await setup.count("SELECT count(*) FROM bank_statements") == 0


async def test_a_file_over_10_mb_is_refused_before_parsing(setup: Setup) -> None:
    memory = MemoryObjectStore()
    with pytest.raises(BankFileError, match="larger than 10 MB"):
        await setup.load(AL_NOOR_DAY, store=memory, data=b" " * (ingest.MAX_FILE_BYTES + 1))
    assert memory.objects == {}


async def test_a_crash_halfway_rolls_back_and_the_retry_loads_it(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The statement row, its lines, the events and the audit row are one transaction: if
    the last step fails, none of them exist, so the retry isn't mistaken for a duplicate."""

    async def broken_audit(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(ingest, "_audit", broken_audit)
    with pytest.raises(RuntimeError):
        await setup.load(AL_NOOR_DAY)
    assert await setup.count("SELECT count(*) FROM bank_statements") == 0
    assert await setup.count("SELECT count(*) FROM bank_lines") == 0
    assert await setup.count("SELECT count(*) FROM outbox") == 0

    monkeypatch.undo()
    retry = await setup.load(AL_NOOR_DAY)
    assert retry.created
    assert await setup.count("SELECT count(*) FROM bank_lines") == 8


async def test_a_statement_over_the_line_limit_is_refused(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = MemoryObjectStore()
    monkeypatch.setattr(ingest, "MAX_LINES", 7)  # the 4 Nov file has 8 lines
    with pytest.raises(BankFileError, match="more than 7 lines"):
        await setup.load(AL_NOOR_DAY, store=memory)
    assert memory.objects == {}
    assert await setup.count("SELECT count(*) FROM bank_statements") == 0


async def test_a_duplicate_does_no_work(setup: Setup) -> None:
    """Found by mutation testing: without the early SHA-256 look-up the database still keeps
    one statement, but every duplicate would be parsed and written to S3 again."""
    await setup.load(AL_NOOR_DAY)
    memory = MemoryObjectStore()
    assert not (await setup.load(AL_NOOR_DAY, store=memory)).created
    assert memory.objects == {}


# ================================================================== 2.4c: whose account
OTHER_IBAN = "AE550990000000000009123"  # nobody's: not in master_data.json
FOREIGN_DAY = AL_NOOR_DAY.read_bytes().replace(
    b":25:AE070330000110123456001/AED", f":25:{OTHER_IBAN}/AED".encode()
)


async def _tasks(setup: Setup) -> list[Any]:
    async with tenant_transaction(setup.app.state.sessionmaker, setup.tenant_id) as s:
        return list(
            (
                await s.execute(
                    text(
                        "SELECT kind, status, assignee_role, details->>'reason' AS reason,"
                        " details->>'iban' AS iban, title FROM ar_tasks"
                    )
                )
            ).all()
        )


async def test_a_statement_for_another_account_is_refused_and_becomes_one_task(
    setup: Setup,
) -> None:
    memory = MemoryObjectStore()
    with pytest.raises(UnknownBankAccountError, match="AE55…9123") as refused:
        await setup.load(AL_NOOR_DAY, store=memory, data=FOREIGN_DAY)
    assert isinstance(refused.value, BankFileError)  # the upload and the poll already handle it
    assert refused.value.iban == OTHER_IBAN
    assert OTHER_IBAN not in str(refused.value)  # the message (shown, logged) masks it

    assert memory.objects == {}  # nothing stored
    for table in ("bank_statements", "bank_lines", "outbox"):
        assert await setup.count(f"SELECT count(*) FROM {table}") == 0  # noqa: S608
    [task] = await _tasks(setup)
    assert (task.kind, task.status, task.assignee_role, task.reason, task.iban) == (
        "manual_action",
        "open",
        "tenant_admin",
        "unknown_bank_account",
        OTHER_IBAN,
    )
    assert "AE55…9123" in task.title and OTHER_IBAN not in task.title
    audit_sql = "SELECT count(*) FROM audit_log WHERE action = 'bank_file.rejected_unknown_account'"
    assert await setup.count(audit_sql) == 1

    # The bank sends it again: audited again, still one open task.
    with pytest.raises(UnknownBankAccountError):
        await setup.load(AL_NOOR_DAY, store=memory, data=FOREIGN_DAY)
    assert len(await _tasks(setup)) == 1
    assert await setup.count(audit_sql) == 2

    # The admin registers the account (written with spaces, as people do): now it loads.
    async with tenant_transaction(setup.app.state.sessionmaker, setup.tenant_id) as s:
        await register_bank_account(s, setup.tenant_id, "ae55 0990 0000 0000 0009 123")
    loaded = await setup.load(AL_NOOR_DAY, store=memory, data=FOREIGN_DAY)
    assert loaded.created and loaded.line_count == 8


async def test_another_tenants_registered_account_does_not_count(setup: Setup) -> None:
    other = await _new_tenant(setup.app)
    try:
        async with tenant_transaction(setup.app.state.sessionmaker, other) as s:
            await register_bank_account(s, other, OTHER_IBAN)
        with pytest.raises(UnknownBankAccountError):  # RLS: only this tenant's list is read
            await setup.load(AL_NOOR_DAY, store=MemoryObjectStore(), data=FOREIGN_DAY)
    finally:
        await drop_tenant(setup.app, other, TABLES)


async def test_registering_an_account_twice_keeps_one_row(setup: Setup) -> None:
    async with tenant_transaction(setup.app.state.sessionmaker, setup.tenant_id) as s:
        await register_bank_account(s, setup.tenant_id, OTHER_IBAN)
        await register_bank_account(s, setup.tenant_id, OTHER_IBAN.lower())
    assert await setup.count("SELECT count(*) FROM tenant_bank_accounts") == 4  # 3 corpus + 1
