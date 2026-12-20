"""Contracts and policies uploaded from the web app (P2-11, ADR-044).

    checked = check_pdf(data)                       # in the request, before anything is stored
    upload_id = await create_upload(...)            # stored, `queued`, audit + outbox
    outcome = await index_upload(...)               # the DocumentIndex workflow's activity
    await delete_document(...)                      # row + tree + object, audit + outbox

The 3.5 pipeline (`index.index_document`: parse → section tree → cached summaries → the PDF
at `tenants/{t}/documents/{sha256}.pdf` → `documents` + `document_nodes`) is unchanged; this
module is only the way in that a customer can use (before, only `make index-documents`).

**What a file must be (approved 21 Dec 2026, OWASP File Upload Cheat Sheet):** a PDF by its
own bytes (`%PDF-` first, and pypdf opens it; the browser's Content-Type is never trusted),
at most 10 MB (checked while the request body is read) and 300 pages, not encrypted, with
text on at least one page (a scanned PDF has none: refused, not indexed into nothing). The
file name is cut to 200 characters, stripped of any path, and only ever shown as text.

**Replacing (one current MSA per customer):** an MSA for a customer who already has one
always replaces it; a policy replaces the one it names, or none. The old document stays in
use until the new one is `ready`; then, in the **same transaction** that writes the new tree
(`index_document(on_written=...)`), the old one is deleted (its nodes and upload row go with
it) and the PDF object is removed after the commit, best effort. A failed indexing leaves the
old document as it was.

**Records (ADR-006):** every change is an audit row and an outbox event in the same
transaction: `document.uploaded`, `document.indexed` / `document.index_failed`,
`document.replaced`, `document.deleted` (aggregate `document`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from pypdf import PdfReader
from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.db.enums import ActorType, DocumentKind, DocumentUploadStatus
from cashflow.db.models.access import User
from cashflow.db.models.customers import Customer
from cashflow.db.models.documents import (
    MAX_UPLOAD_BYTES,
    Document,
    DocumentNode,
    DocumentUpload,
)
from cashflow.documents.index import CONTENT_TYPE, index_document, object_key
from cashflow.events.outbox import add_event
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.types import BudgetExceeded, FixtureMissing, PromptError, TenantNotAllowed
from cashflow.storage.objects import ObjectStore
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)

MAX_FILE_BYTES = MAX_UPLOAD_BYTES  # 10 MB, as a bank file
MAX_PAGES = 300
MAX_FILE_NAME = 200
MAX_TITLE = 300
PDF_MAGIC = b"%PDF-"
AGGREGATE = "document"
IN_FLIGHT = (DocumentUploadStatus.QUEUED, DocumentUploadStatus.INDEXING)

# Why an indexing failed, in words a person reads on the Documents tab.
REASON_UNREADABLE = "The PDF could not be read into sections"
REASON_BUDGET = "Today's AI budget for your company is used up: upload it again tomorrow"
REASON_NOT_ALLOWED = "AI processing is not available for your company's data region"
REASON_NO_RECORDING = "No recorded AI answers for this file (replay mode)"
REASON_UNAVAILABLE = "The AI service did not answer: upload the file again later"
REASON_NOT_STARTED = "Indexing could not be started: upload the file again"
REASON_FILE_MISSING = "The stored file is missing: upload it again"

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class UploadRefused(ValueError):
    """The file or the request can't be accepted: `slug`/`title`/`status` are the API's
    problem answer (the title is what the person reads)."""

    def __init__(self, slug: str, title: str, status: int = 422) -> None:
        super().__init__(title)
        self.slug, self.title, self.status = slug, title, status


# ------------------------------------------------------------------ the file itself (pure)


@dataclass(frozen=True, slots=True)
class CheckedPdf:
    page_count: int


def check_pdf(data: bytes) -> CheckedPdf:
    """Accept a PDF only by its own bytes. CPU work: the API runs it in a thread."""
    if not data:
        raise UploadRefused("empty-file", "The file is empty")
    if len(data) > MAX_FILE_BYTES:
        raise UploadRefused("file-too-large", "The file is larger than 10 MB", 413)
    if not data.startswith(PDF_MAGIC):
        raise UploadRefused("not-a-pdf", "This file is not a PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
        encrypted = reader.is_encrypted
    except Exception:  # pypdf raises many kinds on a broken file: all mean "not readable"
        raise UploadRefused("not-a-pdf", "This PDF could not be read") from None
    if encrypted:
        raise UploadRefused("password-protected", "This PDF is password-protected")
    try:
        pages = len(reader.pages)
        if pages > MAX_PAGES:
            raise UploadRefused(
                "too-many-pages", f"This PDF has {pages} pages: at most {MAX_PAGES}"
            )
        has_text = pages > 0 and any((p.extract_text() or "").strip() for p in reader.pages)
    except UploadRefused:
        raise
    except Exception:
        raise UploadRefused("not-a-pdf", "This PDF could not be read") from None
    if not has_text:
        raise UploadRefused("no-text", "No text found: scanned PDFs aren't supported yet")
    return CheckedPdf(page_count=pages)


def clean_file_name(name: str) -> str:
    """The name as shown: no folder part, no control characters, at most 200 characters
    (the extension kept when the name is cut)."""
    base = _CONTROL.sub("", name.replace("\\", "/").rsplit("/", 1)[-1]).strip()
    if not base:
        return "document.pdf"
    if len(base) <= MAX_FILE_NAME:
        return base
    stem, dot, ext = base.rpartition(".")
    if dot and 0 < len(ext) <= 10:
        return stem[: MAX_FILE_NAME - len(ext) - 1] + "." + ext
    return base[:MAX_FILE_NAME]


def default_title(file_name: str) -> str:
    """The title `index_document` falls back to when the PDF names none: the file's stem."""
    stem = file_name[:-4] if file_name.lower().endswith(".pdf") else file_name
    return (stem.strip() or "Untitled document")[:MAX_TITLE]


def clean_title(title: str | None) -> str | None:
    if title is None:
        return None
    t = " ".join(_CONTROL.sub(" ", title).split())
    if not t:
        return None
    if len(t) > MAX_TITLE:
        raise UploadRefused("title-too-long", f"The title is longer than {MAX_TITLE} characters")
    return t


# ------------------------------------------------------------------ replace rules (pure)


@dataclass(frozen=True, slots=True)
class ExistingDocument:
    id: uuid.UUID
    kind: DocumentKind
    customer_id: uuid.UUID | None


def replace_target(
    kind: DocumentKind,
    customer_id: uuid.UUID | None,
    replaces: uuid.UUID | None,
    documents: Sequence[ExistingDocument],
) -> uuid.UUID | None:
    """Which document an upload takes the place of once it is ready.

    - an MSA names a customer; it replaces that customer's current MSA (if any), whether or
      not the request says so. A `replaces` that is not that customer's MSA is refused.
    - a policy names no customer; it replaces the policy it names, or nothing. Naming an MSA,
      or a document that doesn't exist, is refused.
    `documents` = the tenant's documents the rule may look at (the customer's MSAs and the
    named one)."""
    by_id = {d.id: d for d in documents}
    if kind is DocumentKind.MSA:
        if customer_id is None:
            raise UploadRefused("customer-required", "Pick the customer this contract is with")
        current = sorted(
            d.id for d in documents if d.kind is DocumentKind.MSA and d.customer_id == customer_id
        )
        if replaces is not None and replaces not in current:
            raise UploadRefused(
                "bad-replace", "A contract can only replace this customer's current contract"
            )
        return replaces if replaces is not None else (current[0] if current else None)
    if customer_id is not None:
        raise UploadRefused("no-customer-for-policy", "A company policy has no customer")
    if replaces is None:
        return None
    target = by_id.get(replaces)
    if target is None or target.kind is not DocumentKind.POLICY:
        raise UploadRefused("bad-replace", "A policy can only replace another policy")
    return replaces


# ------------------------------------------------------------------ the upload (API side)


def _uploaded_payload(u: DocumentUpload) -> dict[str, object]:
    return {
        "upload_id": str(u.id),
        "kind": u.kind.value,
        "customer_id": None if u.customer_id is None else str(u.customer_id),
        "sha256": u.sha256,
        "size_bytes": u.size_bytes,
        "page_count": u.page_count,
        "replaces_document_id": (
            None if u.replaces_document_id is None else str(u.replaces_document_id)
        ),
        "uploaded_by": str(u.uploaded_by),
    }


async def _rule_documents(
    s: AsyncSession, customer_id: uuid.UUID | None, replaces: uuid.UUID | None
) -> list[ExistingDocument]:
    conditions: list[ColumnElement[bool]] = []
    if customer_id is not None:
        conditions.append(
            (Document.kind == DocumentKind.MSA) & (Document.customer_id == customer_id)
        )
    if replaces is not None:
        conditions.append(Document.id == replaces)
    if not conditions:
        return []
    rows = await s.execute(
        select(Document.id, Document.kind, Document.customer_id).where(or_(*conditions))
    )
    return [ExistingDocument(r.id, r.kind, r.customer_id) for r in rows]


async def create_upload(
    sessions: async_sessionmaker[AsyncSession],
    store: ObjectStore,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    data: bytes,
    checked: CheckedPdf,
    *,
    kind: DocumentKind,
    customer_id: uuid.UUID | None,
    replaces: uuid.UUID | None,
    title: str | None,
    file_name: str,
) -> uuid.UUID:
    """Store the checked PDF and record the upload `queued` (audit + `document.uploaded` in
    the same transaction). The indexing is started by the caller. Refused: the same file
    again, an unknown customer, a replace the rules don't allow, a second upload in flight
    for the same customer or the same replaced document."""
    sha = hashlib.sha256(data).hexdigest()
    title = clean_title(title)
    file_name = clean_file_name(file_name)
    async with tenant_transaction(sessions, tenant_id) as s:
        await _refuse_duplicate(s, sha)
        if customer_id is not None and await s.get(Customer, customer_id) is None:
            raise UploadRefused("unknown-customer", "No such customer", 404)
        target = replace_target(
            kind, customer_id, replaces, await _rule_documents(s, customer_id, replaces)
        )
        await _refuse_in_flight(s, customer_id, target)
    await store.put(tenant_id, object_key(tenant_id, sha), data, CONTENT_TYPE)
    try:
        async with tenant_transaction(sessions, tenant_id) as s:
            # A failed upload of this same file is replaced by this one (the list stays short).
            await s.execute(
                delete(DocumentUpload).where(
                    DocumentUpload.sha256 == sha,
                    DocumentUpload.status == DocumentUploadStatus.FAILED,
                )
            )
            upload = DocumentUpload(
                tenant_id=tenant_id,
                kind=kind,
                customer_id=customer_id,
                title=title,
                file_name=file_name,
                sha256=sha,
                size_bytes=len(data),
                page_count=checked.page_count,
                status=DocumentUploadStatus.QUEUED,
                replaces_document_id=target,
                uploaded_by=user_id,
            )
            s.add(upload)
            await s.flush()
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.USER,
                actor_id=user_id,
                action="document.uploaded",
                subject_type="document_upload",
                subject_id=upload.id,
                details={
                    "kind": kind.value,
                    "customer_id": None if customer_id is None else str(customer_id),
                    "file_name": file_name,
                    "sha256": sha,
                    "size_bytes": len(data),
                    "page_count": checked.page_count,
                    "replaces_document_id": None if target is None else str(target),
                },
            )
            await add_event(
                s,
                tenant_id=tenant_id,
                event_type="document.uploaded",
                aggregate_type=AGGREGATE,
                aggregate_id=upload.id,
                payload=_uploaded_payload(upload),
            )
            upload_id: uuid.UUID = upload.id
    except IntegrityError as exc:
        # Two requests at once: the partial unique indexes decide, the loser gets the answer
        # it would have had a moment later.
        text = str(exc.orig)
        if "uq_document_uploads_live_sha256" in text:
            raise UploadRefused("already-uploaded", "This file is already uploaded", 409) from None
        raise UploadRefused(
            "upload-in-flight", "Another upload for this document is still being indexed", 409
        ) from None
    return upload_id


async def _refuse_duplicate(s: AsyncSession, sha: str) -> None:
    if await s.scalar(select(Document.id).where(Document.sha256 == sha)) is not None:
        raise UploadRefused("already-uploaded", "This file is already uploaded", 409)
    live = await s.scalar(
        select(DocumentUpload.id).where(
            DocumentUpload.sha256 == sha, DocumentUpload.status != DocumentUploadStatus.FAILED
        )
    )
    if live is not None:
        raise UploadRefused("already-uploaded", "This file is already uploaded", 409)


async def _refuse_in_flight(
    s: AsyncSession, customer_id: uuid.UUID | None, target: uuid.UUID | None
) -> None:
    """Checked again by the partial unique indexes at insert; this gives the clear answer."""
    conds = []
    if customer_id is not None:
        conds.append(DocumentUpload.customer_id == customer_id)
    if target is not None:
        conds.append(DocumentUpload.replaces_document_id == target)
    for cond in conds:
        busy = await s.scalar(
            select(DocumentUpload.id).where(cond, DocumentUpload.status.in_(IN_FLIGHT))
        )
        if busy is not None:
            raise UploadRefused(
                "upload-in-flight",
                "Another upload for this document is still being indexed",
                409,
            )


# ------------------------------------------------------------------ indexing (the activity)


@dataclass(frozen=True, slots=True)
class UploadOutcome:
    status: DocumentUploadStatus
    document_id: uuid.UUID | None = None
    reason: str | None = None


def failure_reason(exc: Exception) -> str | None:
    """The reason for an error that retrying can't fix; None = retry (an outage)."""
    if isinstance(exc, BudgetExceeded):
        return REASON_BUDGET
    if isinstance(exc, TenantNotAllowed):
        return REASON_NOT_ALLOWED
    if isinstance(exc, FixtureMissing):
        return REASON_NO_RECORDING
    if isinstance(exc, PromptError):
        return REASON_UNAVAILABLE
    if isinstance(exc, ValueError):  # the parser, or a CHECK the tree didn't fit
        return REASON_UNREADABLE
    return None


async def _start_indexing(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, upload_id: uuid.UUID
) -> DocumentUpload | UploadOutcome:
    async with tenant_transaction(sessions, tenant_id) as s:
        upload = await s.scalar(
            select(DocumentUpload).where(DocumentUpload.id == upload_id).with_for_update()
        )
        if upload is None:
            raise LookupError("document upload not found")
        if upload.status is DocumentUploadStatus.READY:
            return UploadOutcome(upload.status, upload.document_id)
        if upload.status is DocumentUploadStatus.FAILED:
            return UploadOutcome(upload.status, reason=upload.failure_reason)
        upload.status = DocumentUploadStatus.INDEXING
        return upload


async def index_upload(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    store: ObjectStore,
    tenant_id: uuid.UUID,
    upload_id: uuid.UUID,
    *,
    workflow_id: str | None = None,
) -> UploadOutcome:
    """Index one queued upload. Safe to run again: a ready or failed upload is returned as it
    is (no model call). A permanent failure (unreadable PDF, budget used up) marks the upload
    `failed` and returns; an outage is raised, for Temporal to retry."""
    started = await _start_indexing(sessions, tenant_id, upload_id)
    if isinstance(started, UploadOutcome):
        return started
    upload = started
    try:
        data = await store.get(tenant_id, object_key(tenant_id, upload.sha256))
    except KeyError:  # the memory store; S3's NoSuchKey is retried, then reported as unavailable
        return await mark_failed(sessions, store, tenant_id, upload_id, REASON_FILE_MISSING)
    removed: list[str] = []

    async def finish(s: AsyncSession, document_id: uuid.UUID) -> None:
        removed.extend(await _finish(s, tenant_id, upload_id, document_id))

    try:
        await index_document(
            sessions,
            gateway,
            store,
            tenant_id,
            data,
            kind=upload.kind,
            customer_id=upload.customer_id,
            fallback_title=default_title(upload.file_name),
            workflow_id=workflow_id,
            on_written=finish,
        )
    except Exception as exc:
        reason = failure_reason(exc)
        if reason is None:
            raise
        log.warning(
            "document indexing failed",
            extra={"upload_id": str(upload_id), "error": type(exc).__name__},
        )
        return await mark_failed(sessions, store, tenant_id, upload_id, reason)
    await _remove_objects(store, tenant_id, removed)
    async with tenant_transaction(sessions, tenant_id) as s:
        document_id = await s.scalar(
            select(DocumentUpload.document_id).where(DocumentUpload.id == upload_id)
        )
    return UploadOutcome(DocumentUploadStatus.READY, document_id)


async def _finish(
    s: AsyncSession, tenant_id: uuid.UUID, upload_id: uuid.UUID, document_id: uuid.UUID
) -> list[str]:
    """Inside the transaction that wrote the tree: the upload `ready`, the replaced
    document(s) deleted, audit + outbox. Returns the object keys to remove after commit."""
    upload = await s.scalar(
        select(DocumentUpload).where(DocumentUpload.id == upload_id).with_for_update()
    )
    if upload is None:
        raise LookupError("document upload not found")
    doc = await s.get(Document, document_id)
    if doc is None:
        raise LookupError("document not found")
    if upload.title is not None:
        doc.title = upload.title
    sections = int(
        await s.scalar(
            select(func.count()).select_from(DocumentNode).where(DocumentNode.document_id == doc.id)
        )
        or 0
    )
    # What it replaces: for an MSA every other MSA of the customer (one current contract),
    # for a policy the one it named, if it is still there.
    if upload.kind is DocumentKind.MSA:
        old_q = select(Document).where(
            Document.kind == DocumentKind.MSA,
            Document.customer_id == upload.customer_id,
            Document.id != doc.id,
        )
    elif upload.replaces_document_id is not None:
        old_q = select(Document).where(
            Document.id == upload.replaces_document_id, Document.id != doc.id
        )
    else:
        old_q = None
    old = list((await s.scalars(old_q)).all()) if old_q is not None else []
    upload.status = DocumentUploadStatus.READY
    upload.document_id = doc.id
    upload.page_count = doc.page_count
    upload.failure_reason = None
    await s.flush()
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.SYSTEM,
        actor_id=None,
        action="document.indexed",
        subject_type="document",
        subject_id=doc.id,
        details={"upload_id": str(upload.id), "sections": sections, "pages": doc.page_count},
    )
    await add_event(
        s,
        tenant_id=tenant_id,
        event_type="document.indexed",
        aggregate_type=AGGREGATE,
        aggregate_id=upload.id,
        payload={
            "upload_id": str(upload.id),
            "document_id": str(doc.id),
            "kind": doc.kind.value,
            "customer_id": None if doc.customer_id is None else str(doc.customer_id),
            "page_count": doc.page_count,
            "sections": sections,
        },
    )
    keys = []
    for o in old:
        keys.append(await _delete_row(s, o))
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="document.replaced",
            subject_type="document",
            subject_id=o.id,
            details={"replaced_by": str(doc.id), "upload_id": str(upload.id), "title": o.title},
        )
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="document.replaced",
            aggregate_type=AGGREGATE,
            aggregate_id=o.id,
            payload={
                "document_id": str(o.id),
                "replaced_by_document_id": str(doc.id),
                "upload_id": str(upload.id),
                "kind": o.kind.value,
                "customer_id": None if o.customer_id is None else str(o.customer_id),
            },
        )
    return keys


async def _delete_row(s: AsyncSession, doc: Document) -> str:
    """Delete one document (its nodes and its upload row cascade). An upload still waiting
    to replace it now replaces nothing (the pointer is cleared first: NO ACTION FK)."""
    await s.execute(
        update(DocumentUpload)
        .where(DocumentUpload.replaces_document_id == doc.id)
        .values(replaces_document_id=None)
    )
    await s.execute(delete(Document).where(Document.id == doc.id))
    return doc.object_key


async def _remove_objects(store: ObjectStore, tenant_id: uuid.UUID, keys: Sequence[str]) -> None:
    """After the commit, best effort: a leftover object holds no row and is never read."""
    for key in keys:
        try:
            await store.delete(tenant_id, key)
        except Exception:
            log.warning("could not remove a document object", extra={"key": key}, exc_info=True)


async def mark_failed(
    sessions: async_sessionmaker[AsyncSession],
    store: ObjectStore,
    tenant_id: uuid.UUID,
    upload_id: uuid.UUID,
    reason: str,
) -> UploadOutcome:
    """The upload `failed` with a short reason (audit + `document.index_failed`). A ready
    upload stays ready. The stored PDF is removed: no document points at it."""
    async with tenant_transaction(sessions, tenant_id) as s:
        upload = await s.scalar(
            select(DocumentUpload).where(DocumentUpload.id == upload_id).with_for_update()
        )
        if upload is None:
            raise LookupError("document upload not found")
        if upload.status is DocumentUploadStatus.READY:
            return UploadOutcome(upload.status, upload.document_id)
        if upload.status is DocumentUploadStatus.FAILED:
            return UploadOutcome(upload.status, reason=upload.failure_reason)
        upload.status = DocumentUploadStatus.FAILED
        upload.failure_reason = reason[:500]
        await s.flush()
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="document.index_failed",
            subject_type="document_upload",
            subject_id=upload.id,
            details={"reason": upload.failure_reason},
        )
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="document.index_failed",
            aggregate_type=AGGREGATE,
            aggregate_id=upload.id,
            payload={
                "upload_id": str(upload.id),
                "kind": upload.kind.value,
                "customer_id": None if upload.customer_id is None else str(upload.customer_id),
                "reason": upload.failure_reason,
            },
        )
        sha = upload.sha256
        still_used = await s.scalar(select(Document.id).where(Document.sha256 == sha))
    if still_used is None:
        await _remove_objects(store, tenant_id, [object_key(tenant_id, sha)])
    return UploadOutcome(DocumentUploadStatus.FAILED, reason=reason[:500])


# ------------------------------------------------------------------ delete


@dataclass(frozen=True, slots=True)
class Deleted:
    what: str  # "document" | "upload" (a failed upload dismissed)


async def delete_document(
    sessions: async_sessionmaker[AsyncSession],
    store: ObjectStore,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    item_id: uuid.UUID,
) -> Deleted:
    """Delete a document (row + tree + its upload row, then the object), or dismiss a failed
    upload. An upload still in flight can't be deleted (409): wait for it to finish."""
    async with tenant_transaction(sessions, tenant_id) as s:
        doc = await s.get(Document, item_id)
        if doc is None:
            upload = await s.get(DocumentUpload, item_id)
            if upload is None or upload.status is DocumentUploadStatus.READY:
                raise UploadRefused("not-found", "No such document", 404)
            if upload.status is not DocumentUploadStatus.FAILED:
                raise UploadRefused(
                    "still-indexing", "This upload is still being indexed: wait for it", 409
                )
            await s.delete(upload)
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.USER,
                actor_id=user_id,
                action="document_upload.dismissed",
                subject_type="document_upload",
                subject_id=item_id,
                details={"file_name": upload.file_name, "reason": upload.failure_reason},
            )
            return Deleted("upload")
        key = await _delete_row(s, doc)
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.USER,
            actor_id=user_id,
            action="document.deleted",
            subject_type="document",
            subject_id=doc.id,
            details={
                "title": doc.title,
                "kind": doc.kind.value,
                "customer_id": None if doc.customer_id is None else str(doc.customer_id),
                "sha256": doc.sha256,
            },
        )
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="document.deleted",
            aggregate_type=AGGREGATE,
            aggregate_id=doc.id,
            payload={
                "document_id": str(doc.id),
                "kind": doc.kind.value,
                "customer_id": None if doc.customer_id is None else str(doc.customer_id),
                "deleted_by": str(user_id),
            },
        )
    await _remove_objects(store, tenant_id, [key])
    return Deleted("document")


# ------------------------------------------------------------------ the list


@dataclass(frozen=True, slots=True)
class DocumentRow:
    id: uuid.UUID  # the document's id; for an upload not ready yet, the upload's
    document_id: uuid.UUID | None
    upload_id: uuid.UUID | None
    title: str
    kind: DocumentKind
    customer_id: uuid.UUID | None
    customer_name: str | None
    pages: int | None
    sections: int | None
    status: DocumentUploadStatus
    reason: str | None
    file_name: str | None
    replaces_document_id: uuid.UUID | None
    uploaded_by: str | None  # the person's name; None = loaded by our tools (the demo data)
    uploaded_at: dt.datetime


async def list_documents(s: AsyncSession) -> list[DocumentRow]:
    """In-flight and failed uploads first (newest first), then the documents (MSAs by
    customer, then policies, by title). RLS scopes `s` to the tenant."""
    sections = (
        select(DocumentNode.document_id, func.count().label("n"))
        .group_by(DocumentNode.document_id)
        .subquery()
    )
    docs = await s.execute(
        select(
            Document,
            Customer.name,
            sections.c.n,
            DocumentUpload.id.label("upload_id"),
            DocumentUpload.file_name,
            DocumentUpload.created_at.label("uploaded_at"),
            User.display_name,
        )
        .outerjoin(Customer, Customer.id == Document.customer_id)
        .outerjoin(sections, sections.c.document_id == Document.id)
        .outerjoin(DocumentUpload, DocumentUpload.document_id == Document.id)
        .outerjoin(User, User.id == DocumentUpload.uploaded_by)
        .order_by(Document.kind, Customer.name, Document.title)
    )
    pending = await s.execute(
        select(DocumentUpload, Customer.name, User.display_name)
        .outerjoin(Customer, Customer.id == DocumentUpload.customer_id)
        .outerjoin(User, User.id == DocumentUpload.uploaded_by)
        .where(DocumentUpload.status != DocumentUploadStatus.READY)
        .order_by(DocumentUpload.created_at.desc())
    )
    out = [
        DocumentRow(
            id=u.id,
            document_id=None,
            upload_id=u.id,
            title=u.title or default_title(u.file_name),
            kind=u.kind,
            customer_id=u.customer_id,
            customer_name=customer,
            pages=u.page_count,
            sections=None,
            status=u.status,
            reason=u.failure_reason,
            file_name=u.file_name,
            replaces_document_id=u.replaces_document_id,
            uploaded_by=person,
            uploaded_at=u.created_at,
        )
        for u, customer, person in pending
    ]
    out += [
        DocumentRow(
            id=d.id,
            document_id=d.id,
            upload_id=upload_id,
            title=d.title,
            kind=d.kind,
            customer_id=d.customer_id,
            customer_name=customer,
            pages=d.page_count,
            sections=int(n or 0),
            status=DocumentUploadStatus.READY,
            reason=None,
            file_name=file_name,
            replaces_document_id=None,
            uploaded_by=person,
            uploaded_at=uploaded_at or d.created_at,
        )
        for d, customer, n, upload_id, file_name, uploaded_at, person in docs
    ]
    return out
