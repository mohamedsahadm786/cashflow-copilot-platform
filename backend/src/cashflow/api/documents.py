"""Contracts and policies from the web app (P2-11, ADR-044; BLUEPRINT 5.6 and 11).

GET    /api/v1/documents                       every role: documents + uploads not ready yet
POST   /api/v1/documents?kind=…&file_name=…    controller, tenant_admin: upload one PDF
DELETE /api/v1/documents/{id}                  controller, tenant_admin: delete a document
                                               (or dismiss a failed upload)
GET    /api/v1/customers                       every role: the synced customers (id, name),
                                               for the upload form's customer picker

The upload body is the PDF itself (`Content-Type: application/octet-stream`), as a bank
file's: no form parser to trust, and the 10 MB limit is checked while the body is read.
The file is accepted by its own bytes only (`documents.uploads.check_pdf`): the browser's
Content-Type and the file name's extension are never trusted. The request stores it, writes
the upload `queued` and starts `DocumentIndex` (WORKFLOWS_BACKEND=temporal), then answers at
once; inline (tests, `make up-lite`) it is indexed inside the request, as a bank file is
matched there.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from cashflow.api.cash import _store
from cashflow.api.deps import Principal, TenantSession, rate_limit, require
from cashflow.api.problems import ProblemError
from cashflow.auth.permissions import Permission
from cashflow.config import Settings, WorkflowsBackend
from cashflow.db.enums import DocumentKind, DocumentUploadStatus
from cashflow.db.models.customers import Customer
from cashflow.db.models.documents import Document, DocumentUpload
from cashflow.documents import uploads
from cashflow.llm.gateway import build_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.observability import tracing
from cashflow.storage.objects import S3ObjectStore
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.runner import (
    DocumentIndexer,
    InlineDocumentIndexer,
    TemporalDocumentIndexer,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["documents"])
Reader = Annotated[Principal, Depends(require(Permission.READ_DATA))]
Manager = Annotated[Principal, Depends(require(Permission.MANAGE_DOCUMENTS))]


class DocumentItem(BaseModel):
    id: uuid.UUID  # the document's id; for an upload not ready yet, the upload's
    document_id: uuid.UUID | None
    upload_id: uuid.UUID | None
    title: str
    kind: DocumentKind
    customer_id: uuid.UUID | None
    customer_name: str | None
    pages: int | None
    sections: int | None  # the section tree's nodes (ready documents only)
    status: DocumentUploadStatus
    reason: str | None  # why it failed, in a short sentence
    file_name: str | None
    replaces_document_id: uuid.UUID | None
    uploaded_by: str | None  # None = loaded by our tools (the demo data)
    uploaded_at: dt.datetime


class DocumentListOut(BaseModel):
    items: list[DocumentItem]
    indexing: bool  # an upload is queued or indexing: the page refreshes until it is done


class DocumentUploadOut(BaseModel):
    upload_id: uuid.UUID
    status: DocumentUploadStatus  # queued (temporal), or ready / failed (inline)
    document_id: uuid.UUID | None = None
    reason: str | None = None
    workflow_id: str | None = None


class DocumentDeleteOut(BaseModel):
    deleted: str  # "document" | "upload" (a failed upload dismissed)


class CustomerChoice(BaseModel):
    id: uuid.UUID
    name: str
    has_contract: bool  # an MSA is on file: a new one replaces it


class CustomerChoices(BaseModel):
    items: list[CustomerChoice]


MAX_CUSTOMERS = 2000  # a mid-market AR book; the picker is a plain select


@router.get("/customers", response_model=CustomerChoices)
async def list_customers(principal: Reader, session: TenantSession) -> CustomerChoices:
    """The tenant's customers as the ERP sync wrote them, by name."""
    has_msa = (
        select(func.count())
        .select_from(Document)
        .where(Document.customer_id == Customer.id, Document.kind == DocumentKind.MSA)
        .scalar_subquery()
    )
    rows = await session.execute(
        select(Customer.id, Customer.name, has_msa.label("msas"))
        .order_by(Customer.name, Customer.id)
        .limit(MAX_CUSTOMERS)
    )
    return CustomerChoices(
        items=[CustomerChoice(id=r.id, name=r.name, has_contract=r.msas > 0) for r in rows]
    )


@router.get("/documents", response_model=DocumentListOut)
async def list_documents(principal: Reader, session: TenantSession) -> DocumentListOut:
    rows = await uploads.list_documents(session)
    items = [_item(r) for r in rows]
    return DocumentListOut(
        items=items,
        indexing=any(i.status in uploads.IN_FLIGHT for i in items),
    )


def _item(r: uploads.DocumentRow) -> DocumentItem:
    return DocumentItem(
        id=r.id,
        document_id=r.document_id,
        upload_id=r.upload_id,
        title=r.title,
        kind=r.kind,
        customer_id=r.customer_id,
        customer_name=r.customer_name,
        pages=r.pages,
        sections=r.sections,
        status=r.status,
        reason=r.reason,
        file_name=r.file_name,
        replaces_document_id=r.replaces_document_id,
        uploaded_by=r.uploaded_by,
        uploaded_at=r.uploaded_at,
    )


async def _read_body(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > uploads.MAX_FILE_BYTES:
            raise ProblemError(
                "file-too-large",
                "The file is larger than 10 MB",
                413,
                detail=f"limit {uploads.MAX_FILE_BYTES} bytes",
            )
    return bytes(data)


async def _temporal_indexer(request: Request) -> DocumentIndexer:
    indexer: DocumentIndexer | None = getattr(request.app.state, "document_indexer", None)
    if indexer is None:
        from temporalio.client import Client  # only the temporal backend needs it

        settings: Settings = request.app.state.settings
        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        indexer = request.app.state.document_indexer = TemporalDocumentIndexer(client)
    return indexer


async def _index(request: Request, tenant_id: uuid.UUID, upload_id: uuid.UUID) -> str | None:
    settings: Settings = request.app.state.settings
    sessions = request.app.state.sessionmaker
    if settings.workflows_backend is WorkflowsBackend.TEMPORAL:
        return await (await _temporal_indexer(request)).start(tenant_id, upload_id)
    # Inline: the gateway as the workers build it (tiers, budgets, replay), for this request.
    providers = providers_from_settings(settings)
    try:
        gateway = build_gateway(settings, sessions, request.app.state.redis, providers)
        return await InlineDocumentIndexer(sessions, gateway, _store(request)).start(
            tenant_id, upload_id
        )
    finally:
        for p in providers.values():
            await p.aclose()


@router.post(
    "/documents",
    response_model=DocumentUploadOut,
    status_code=202,
    dependencies=[Depends(rate_limit(lambda r: r.upload, per="tenant"))],  # A3, as bank files
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def upload_document(
    request: Request,
    principal: Manager,
    kind: DocumentKind,
    # Cut to 200 characters and stripped of any folder part before it is stored.
    file_name: Annotated[str, Query(min_length=1, max_length=255)],
    customer_id: uuid.UUID | None = None,
    replaces_document_id: uuid.UUID | None = None,
    title: Annotated[str | None, Query(max_length=uploads.MAX_TITLE)] = None,
) -> DocumentUploadOut:
    """Upload one contract (MSA, for one customer) or company policy as the raw request body.
    Refused: not a PDF by its bytes, over 10 MB or 300 pages, password-protected, no text
    (scanned), the same file again, a second upload in flight for the same document. An MSA
    for a customer who has one replaces it once the new one is ready; a policy replaces the
    one named in `replaces_document_id`, or none."""
    data = await _read_body(request)
    try:
        checked = await asyncio.to_thread(uploads.check_pdf, data)
        store = _store(request)
        if isinstance(store, S3ObjectStore):
            await store.ensure_bucket()
        upload_id = await uploads.create_upload(
            request.app.state.sessionmaker,
            store,
            principal.tenant_id,
            principal.user_id,
            data,
            checked,
            kind=kind,
            customer_id=customer_id,
            replaces=replaces_document_id,
            title=title,
            file_name=file_name,
        )
    except uploads.UploadRefused as exc:
        raise ProblemError(exc.slug, exc.title, exc.status) from None
    try:
        workflow_id = await _index(request, principal.tenant_id, upload_id)
    except Exception:
        log.exception("could not start document indexing", extra={"upload_id": str(upload_id)})
        await uploads.mark_failed(
            request.app.state.sessionmaker,
            _store(request),
            principal.tenant_id,
            upload_id,
            uploads.REASON_NOT_STARTED,
        )
        raise ProblemError(
            "indexing-not-started", "Indexing could not be started: try again", 503
        ) from None
    async with tenant_transaction(request.app.state.sessionmaker, principal.tenant_id) as s:
        row = (
            await s.execute(
                select(
                    DocumentUpload.status, DocumentUpload.document_id, DocumentUpload.failure_reason
                ).where(DocumentUpload.id == upload_id)
            )
        ).one()
    return DocumentUploadOut(
        upload_id=upload_id,
        status=row.status,
        document_id=row.document_id,
        reason=row.failure_reason,
        workflow_id=workflow_id,
    )


@router.delete("/documents/{item_id}", response_model=DocumentDeleteOut)
async def delete_document(
    item_id: uuid.UUID, request: Request, principal: Manager
) -> DocumentDeleteOut:
    """Delete a document: its row, its section tree and the stored PDF (audited, outbox
    `document.deleted`). A failed upload's id dismisses it from the list."""
    try:
        done = await uploads.delete_document(
            request.app.state.sessionmaker,
            _store(request),
            principal.tenant_id,
            principal.user_id,
            item_id,
        )
    except uploads.UploadRefused as exc:
        raise ProblemError(exc.slug, exc.title, exc.status) from None
    return DocumentDeleteOut(deleted=done.what)
