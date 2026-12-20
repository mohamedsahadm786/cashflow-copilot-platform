"""DocumentIndex: index one contract or policy uploaded from the web app (P2-11, ADR-044).

    DocumentIndex   `{t}:document:{upload id}`   started by `POST /api/v1/documents`

The API stores the PDF, writes the upload row `queued` and starts this workflow with ids only,
then answers at once (indexing takes seconds to minutes: summaries are model calls). The
workflow:
1. `index_document_upload` (`llm` queue, 5 min, 3 attempts): `ready`, or `failed` by the
   activity itself when retrying can't help (an unreadable file, the AI budget used up);
2. if the activity still fails after its retries (an outage): `fail_document_upload` (`io`)
   marks the upload `failed` with "The AI service did not answer". Nothing is left `indexing`.

Deterministic workflow code: no I/O here, as every workflow (BLUEPRINT 9.4).
"""

from __future__ import annotations

from temporalio import workflow
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from cashflow.documents.uploads import REASON_UNAVAILABLE
    from cashflow.workflows import policies as p
    from cashflow.workflows.document_activities import DocumentActivities, DocumentAiActivities
    from cashflow.workflows.types import DocumentFailure, DocumentIndexed, DocumentUploadRef


def document_workflow_id(tenant_id: str, upload_id: str) -> str:
    return f"{tenant_id}:document:{upload_id}"


@workflow.defn(name="DocumentIndex")
class DocumentIndex:
    @workflow.run
    async def run(self, ref: DocumentUploadRef) -> DocumentIndexed:
        try:
            return await workflow.execute_activity_method(
                DocumentAiActivities.index_document_upload,
                ref,
                task_queue=p.LLM_QUEUE,
                start_to_close_timeout=p.DOCUMENT_INDEX_TIMEOUT,
                retry_policy=p.DOCUMENT_INDEX_RETRY,
            )
        except ActivityError:
            workflow.logger.warning("document indexing failed for good; the upload is marked")
            return await workflow.execute_activity_method(
                DocumentActivities.fail_document_upload,
                DocumentFailure(ref.tenant_id, ref.upload_id, REASON_UNAVAILABLE),
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.IO_TIMEOUT,
                retry_policy=p.IO_RETRY,
            )
