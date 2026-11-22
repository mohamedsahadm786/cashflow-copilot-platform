"""Load one bank file: check → parse → store in S3 → rows + events, once (BLUEPRINT 5.4, 9).

    ingest_bank_file(sessionmaker, store, tenant_id=…, file_name=…, data=…) -> IngestResult

The same steps serve the manual upload (`POST /bank-statements`, 1.9) and, from 2.x, the
`BankStatementPoll` → `BankStatementIngest` workflows (the SFTP or folder poll).

1. **Limits** (approved 15 Nov 2026): at most 10 MB per file and 99,999 lines. A mid-market
   company's day is a few hundred lines; 10 MB of camt.053 is about 15,000. SAP caps one
   statement at 99,999 items. The rate limit A3 (30 uploads/hour/tenant) sits in front.
2. **Fingerprint:** SHA-256 of the exact bytes. Already loaded for this tenant → return the
   existing statement, write nothing (`created=False`). A bank that sends the same file
   twice, a retry after a timeout, or a user clicking twice all land here.
3. **Parse before storing:** a file that doesn't parse or doesn't balance is refused with
   `BankFileError` before anything is written anywhere.
3b. **Whose account** (phase 2.4c): the statement's account must be one of the tenant's
   registered accounts (`tenant_bank_accounts`). Otherwise nothing is stored, no line is
   written, an audit row and one open task (`manual_action`, for the tenant admin) record the
   refusal, and `UnknownBankAccountError` (a `BankFileError`) is raised: the upload answers 422,
   the folder poll moves the file to `rejected/`. The same file refused twice gives one task.
4. **S3 first, then the database.** The key contains the SHA-256, so writing it twice puts
   the same bytes at the same place. If the transaction then fails, the object is an
   orphan that the next try overwrites; the reverse order could leave a row pointing at a
   file that doesn't exist.
5. **One transaction:** the `bank_statements` row, every `bank_lines` row, one outbox event
   `ar.bank_line.received` per credit (only credits go to matching) and one audit row. Debit
   lines go straight to `ignored` (the status machine's only move for them).
6. **Two uploads at the same moment:** both pass step 2. The statement insert is
   `ON CONFLICT (tenant_id, file_sha256) DO NOTHING`, so the second waits on the unique
   index, then inserts nothing and returns the first one's statement.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.bankfiles import BankFileError, StatementDTO, parse_bank_file
from cashflow.bankfiles.accounts import UnknownBankAccountError, is_registered, mask
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    ArTaskStatus,
    BankFileFormat,
    BankLineStatus,
    Direction,
    Role,
)
from cashflow.db.models.cash import BankLine, BankStatement
from cashflow.db.models.customers import ArTask
from cashflow.events.outbox import add_event
from cashflow.storage.objects import ObjectStore, tenant_prefix
from cashflow.tenancy.context import tenant_transaction

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_LINES = 99_999

# Extension and content type of the stored original, by format.
_STORED_AS = {
    BankFileFormat.MT940: ("mt940", "text/plain"),
    BankFileFormat.CAMT053: ("xml", "application/xml"),
    BankFileFormat.CSV: ("csv", "text/csv"),
}


@dataclass(frozen=True, slots=True)
class IngestResult:
    statement_id: uuid.UUID
    created: bool  # False = this exact file was already loaded; nothing was written
    format: BankFileFormat
    line_count: int
    credit_count: int
    object_key: str
    sha256: str  # names the BankStatementIngest workflow: `{t}:bank:{sha256}`


def object_key(tenant_id: uuid.UUID, stmt: StatementDTO, sha256: str) -> str:
    """BLUEPRINT 16: tenants/{t}/bank/{yyyy-mm-dd}/{sha256}.{ext}"""
    ext = _STORED_AS[stmt.format][0]
    return f"{tenant_prefix(tenant_id)}bank/{stmt.statement_date.isoformat()}/{sha256}.{ext}"


async def ingest_bank_file(
    sessionmaker: async_sessionmaker[AsyncSession],
    store: ObjectStore,
    *,
    tenant_id: uuid.UUID,
    file_name: str,
    data: bytes,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
    connection_id: uuid.UUID | None = None,
) -> IngestResult:
    if len(data) > MAX_FILE_BYTES:
        raise BankFileError(f"the file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    sha256 = hashlib.sha256(data).hexdigest()

    if (existing := await _existing(sessionmaker, tenant_id, sha256)) is not None:
        return existing

    stmt = parse_bank_file(data)
    if len(stmt.lines) > MAX_LINES:
        raise BankFileError(f"more than {MAX_LINES} lines in one statement")
    await _check_account(sessionmaker, tenant_id, file_name, stmt, sha256, actor_type, actor_id)
    key = object_key(tenant_id, stmt, sha256)
    await store.put(tenant_id, key, data, _STORED_AS[stmt.format][1])

    async with tenant_transaction(sessionmaker, tenant_id) as s:
        statement_id = (
            await s.execute(
                insert(BankStatement)
                .values(
                    tenant_id=tenant_id,
                    connection_id=connection_id,
                    file_name=file_name,
                    file_sha256=sha256,
                    object_key=key,
                    format=stmt.format,
                    account_iban=stmt.account_iban,
                    statement_date=stmt.statement_date,
                    opening_balance=stmt.opening_balance,
                    closing_balance=stmt.closing_balance,
                    line_count=len(stmt.lines),
                )
                .on_conflict_do_nothing(index_elements=["tenant_id", "file_sha256"])
                .returning(BankStatement.id)
            )
        ).scalar_one_or_none()
        if statement_id is not None:
            await _write_lines(s, tenant_id, statement_id, stmt)
            await _audit(s, tenant_id, statement_id, stmt, sha256, actor_type, actor_id)

    if statement_id is None:  # a concurrent upload of the same file won; we wrote nothing
        found = await _existing(sessionmaker, tenant_id, sha256)
        if found is None:  # pragma: no cover - the winner's row is committed by now
            raise RuntimeError("the statement vanished after a conflict")
        return found
    return IngestResult(
        statement_id, True, stmt.format, len(stmt.lines), _credits(stmt), key, sha256
    )


async def _check_account(
    sessionmaker: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    file_name: str,
    stmt: StatementDTO,
    sha256: str,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
) -> None:
    """Refuse a statement for an account the tenant hasn't registered (step 3b). The refusal
    is committed before raising, so the audit row and the task survive the error."""
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        if await is_registered(s, stmt.account_iban):
            return
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action="bank_file.rejected_unknown_account",
            subject_type="bank_file",
            subject_id=None,
            details={
                "file_name": file_name[:200],
                "file_sha256": sha256,
                "account": mask(stmt.account_iban),
                "statement_date": stmt.statement_date.isoformat(),
            },
        )
        already = await s.execute(
            select(ArTask.id).where(
                ArTask.kind == ArTaskKind.MANUAL_ACTION,
                ArTask.status == ArTaskStatus.OPEN,
                ArTask.details["file_sha256"].astext == sha256,
            )
        )
        if already.first() is None:
            s.add(
                ArTask(
                    tenant_id=tenant_id,
                    kind=ArTaskKind.MANUAL_ACTION,
                    title=f"Bank file for an unknown account {mask(stmt.account_iban)}: check it",
                    details={
                        "reason": "unknown_bank_account",
                        "iban": stmt.account_iban,
                        "file_name": file_name[:200],
                        "file_sha256": sha256,
                        "statement_date": stmt.statement_date.isoformat(),
                    },
                    assignee_role=Role.TENANT_ADMIN,
                )
            )
    raise UnknownBankAccountError(stmt.account_iban)


async def _audit(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    statement_id: uuid.UUID,
    stmt: StatementDTO,
    sha256: str,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
) -> None:
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action="bank_statement.ingested",
        subject_type="bank_statement",
        subject_id=statement_id,
        details={
            "format": stmt.format.value,
            "file_sha256": sha256,
            "statement_date": stmt.statement_date.isoformat(),
            "lines": len(stmt.lines),
            "credits": _credits(stmt),
            "total_credits": str(stmt.total_credits),
            "total_debits": str(stmt.total_debits),
        },
    )


def _credits(stmt: StatementDTO) -> int:
    return sum(x.direction is Direction.CREDIT for x in stmt.lines)


async def _existing(
    sessionmaker: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, sha256: str
) -> IngestResult | None:
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        row = (
            await s.execute(select(BankStatement).where(BankStatement.file_sha256 == sha256))
        ).scalar_one_or_none()
        if row is None:
            return None
        credits = len(
            (
                await s.execute(
                    select(BankLine.id).where(
                        BankLine.statement_id == row.id,
                        BankLine.direction == Direction.CREDIT,
                    )
                )
            ).all()
        )
        return IngestResult(
            row.id, False, row.format, row.line_count, credits, row.object_key, sha256
        )


async def _write_lines(
    s: AsyncSession, tenant_id: uuid.UUID, statement_id: uuid.UUID, stmt: StatementDTO
) -> None:
    if not stmt.lines:
        return
    ids = (
        await s.execute(
            insert(BankLine).returning(BankLine.id, sort_by_parameter_order=True),
            [
                {
                    "tenant_id": tenant_id,
                    "statement_id": statement_id,
                    "line_no": x.line_no,
                    "value_date": x.value_date,
                    "amount": x.amount,
                    "currency": x.currency,
                    "direction": x.direction,
                    "payer_name": x.payer_name,
                    "payer_account": x.payer_account,
                    "reference_text": x.reference_text,
                    "bank_ref": x.bank_ref,
                    "status": BankLineStatus.NEW
                    if x.direction is Direction.CREDIT
                    else BankLineStatus.IGNORED,
                    "unapplied_amount": x.amount,
                }
                for x in stmt.lines
            ],
        )
    ).scalars()
    for line, line_id in zip(stmt.lines, ids, strict=True):
        if line.direction is not Direction.CREDIT:
            continue
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="ar.bank_line.received",
            aggregate_type="bank_statement",
            aggregate_id=statement_id,  # key {t}:{statement id} (BLUEPRINT 10)
            payload={
                "bank_line_id": str(line_id),
                "statement_id": str(statement_id),
                "line_no": line.line_no,
                "amount": str(line.amount),
                "currency": line.currency,
                "value_date": line.value_date.isoformat(),
                "payer_name": line.payer_name,
            },
        )
