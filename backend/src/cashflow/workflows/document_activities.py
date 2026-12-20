"""The DocumentIndex workflow's activities (P2-11, ADR-044; the workflow is
`cashflow.workflows.documents`).

- `index_document_upload` (`llm`, worker-agents): reads the PDF back from object storage and
  runs the 3.5 pipeline (`documents.uploads.index_upload`): parse → summaries through the
  gateway → the tree, the upload `ready` and the replaced document deleted in one
  transaction. A file that can't be read or a used-up AI budget marks the upload `failed`
  here and returns (no retry); an outage is raised for Temporal to retry.
- `fail_document_upload` (`io`, worker-workflows): the workflow's fallback once the retries
  are spent: the upload `failed` with a reason a person can read; an old document it was
  to replace stays in use.

Only ids, a status and our own reason go back to the workflow, never the document's text.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from cashflow.documents import uploads
from cashflow.llm.gateway import LlmGateway
from cashflow.storage.objects import ObjectStore
from cashflow.workflows.types import DocumentFailure, DocumentIndexed, DocumentUploadRef


def _indexed(outcome: uploads.UploadOutcome) -> DocumentIndexed:
    return DocumentIndexed(
        outcome.status.value,
        None if outcome.document_id is None else str(outcome.document_id),
        outcome.reason,
    )


def _not_found() -> ApplicationError:
    return ApplicationError("document upload not found", type="ValidationError", non_retryable=True)


class DocumentActivities:
    """The `io` side (worker-workflows)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], store: ObjectStore) -> None:
        self._sessions, self._store = sessionmaker, store

    @activity.defn(name="fail_document_upload")
    async def fail_document_upload(self, failure: DocumentFailure) -> DocumentIndexed:
        try:
            outcome = await uploads.mark_failed(
                self._sessions,
                self._store,
                uuid.UUID(failure.tenant_id),
                uuid.UUID(failure.upload_id),
                failure.reason,
            )
        except LookupError:
            raise _not_found() from None
        return _indexed(outcome)

    def all(self) -> list[Callable[..., Any]]:
        return [self.fail_document_upload]


class DocumentAiActivities:
    """The `llm` side (worker-agents): the section summaries are model calls."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        gateway: LlmGateway,
        store: ObjectStore,
    ) -> None:
        self._sessions, self._gateway, self._store = sessionmaker, gateway, store

    @activity.defn(name="index_document_upload")
    async def index_document_upload(self, ref: DocumentUploadRef) -> DocumentIndexed:
        try:
            outcome = await uploads.index_upload(
                self._sessions,
                self._gateway,
                self._store,
                uuid.UUID(ref.tenant_id),
                uuid.UUID(ref.upload_id),
                workflow_id=activity.info().workflow_id,
            )
        except LookupError:
            raise _not_found() from None
        return _indexed(outcome)

    def all(self) -> list[Callable[..., Any]]:
        return [self.index_document_upload]
