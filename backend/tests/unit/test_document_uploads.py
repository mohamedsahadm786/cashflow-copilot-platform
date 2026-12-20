"""P2-11 without a database: what an uploaded file must be (by its own bytes), the file name
and title rules, the replace rules (one current MSA per customer), which indexing errors are
final, and the DocumentIndex workflow on the time-skipping server with fake activities."""

from __future__ import annotations

import io
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
from pypdf import PdfWriter
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.config import REPO_ROOT
from cashflow.db.enums import DocumentKind
from cashflow.documents import uploads
from cashflow.documents.uploads import (
    MAX_FILE_NAME,
    MAX_PAGES,
    ExistingDocument,
    UploadRefused,
    check_pdf,
    clean_file_name,
    clean_title,
    default_title,
    failure_reason,
    replace_target,
)
from cashflow.llm.types import (
    BudgetExceeded,
    FixtureMissing,
    ProviderUnavailable,
    TenantNotAllowed,
)
from cashflow.workflows import policies as p
from cashflow.workflows.documents import DocumentIndex, document_workflow_id
from cashflow.workflows.types import DocumentFailure, DocumentIndexed, DocumentUploadRef

MSA = REPO_ROOT / "corpus" / "msas" / "msa_01_techmart.pdf"
TENANT = "00000000-0000-7000-8000-00000000d0c5"


def _pdf(pages: int = 1, *, encrypt_with: str | None = None) -> bytes:
    """A PDF of blank pages (no text), optionally encrypted (a user password)."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if encrypt_with is not None:
        writer.encrypt(encrypt_with)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _refused(data: bytes) -> UploadRefused:
    with pytest.raises(UploadRefused) as caught:
        check_pdf(data)
    return caught.value


# ------------------------------------------------------------------ the file


def test_a_real_contract_is_accepted_with_its_page_count() -> None:
    assert check_pdf(MSA.read_bytes()).page_count >= 1


@pytest.mark.parametrize(
    "data",
    [
        b"PK\x03\x04 a zip renamed contract.pdf",
        b"<html><body>not a pdf</body></html>",
        b" %PDF-1.7 the magic must be the very first bytes",
    ],
)
def test_the_first_bytes_must_be_the_pdf_magic(data: bytes) -> None:
    got = _refused(data)
    assert (got.slug, got.title, got.status) == ("not-a-pdf", "This file is not a PDF", 422)


def test_a_file_that_starts_like_a_pdf_must_also_open_as_one() -> None:
    got = _refused(b"%PDF-1.7\n this is not really a PDF at all\n")
    assert (got.slug, got.title) == ("not-a-pdf", "This PDF could not be read")


def test_an_empty_file_is_refused() -> None:
    assert _refused(b"").slug == "empty-file"


def test_an_encrypted_pdf_is_refused() -> None:
    got = _refused(_pdf(encrypt_with="x" * 8))
    assert (got.slug, got.title) == ("password-protected", "This PDF is password-protected")


def test_a_pdf_without_text_is_refused_as_scanned() -> None:
    got = _refused(_pdf(2))
    assert (got.slug, got.title) == ("no-text", "No text found: scanned PDFs aren't supported yet")


def test_more_than_300_pages_is_refused() -> None:
    got = _refused(_pdf(MAX_PAGES + 1))
    assert (got.slug, got.title) == ("too-many-pages", "This PDF has 301 pages: at most 300")


def test_300_pages_is_not_refused_for_its_length() -> None:
    assert _refused(_pdf(MAX_PAGES)).slug == "no-text"  # blank pages: only the text check left


def test_more_than_10_mb_is_refused_before_it_is_parsed() -> None:
    got = _refused(b"%PDF-1.7\n" + b"0" * uploads.MAX_FILE_BYTES)
    assert (got.slug, got.status) == ("file-too-large", 413)
    assert uploads.MAX_FILE_BYTES == 10 * 1024 * 1024


# ------------------------------------------------------------------ names and titles


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("msa_01_techmart.pdf", "msa_01_techmart.pdf"),
        ("C:\\Users\\priya\\Desktop\\contract.pdf", "contract.pdf"),
        ("../../etc/passwd.pdf", "passwd.pdf"),
        ("bad\x00name\x1f.pdf", "badname.pdf"),
        ("   ", "document.pdf"),
        ("/", "document.pdf"),
    ],
)
def test_the_file_name_keeps_no_folder_and_no_control_characters(name: str, shown: str) -> None:
    assert clean_file_name(name) == shown


def test_a_long_file_name_is_cut_to_200_keeping_the_extension() -> None:
    got = clean_file_name("x" * 400 + ".pdf")
    assert len(got) == MAX_FILE_NAME == 200 and got.endswith(".pdf")
    assert len(clean_file_name("y" * 400)) == 200


def test_the_default_title_is_the_file_stem() -> None:
    assert default_title("msa_01_techmart.pdf") == "msa_01_techmart"
    assert default_title("Policy.PDF") == "Policy"
    assert default_title(".pdf") == "Untitled document"


def test_a_typed_title_is_trimmed_blank_means_none_and_over_300_is_refused() -> None:
    assert clean_title("  Credit   policy 2027 ") == "Credit policy 2027"
    assert clean_title("   ") is None and clean_title(None) is None
    assert clean_title("t" * 300) == "t" * 300
    with pytest.raises(UploadRefused, match="longer than 300"):
        clean_title("t" * 301)


# ------------------------------------------------------------------ replace rules

C1, C2 = uuid.uuid4(), uuid.uuid4()
MSA_C1 = ExistingDocument(uuid.uuid4(), DocumentKind.MSA, C1)
MSA_C2 = ExistingDocument(uuid.uuid4(), DocumentKind.MSA, C2)
POLICY = ExistingDocument(uuid.uuid4(), DocumentKind.POLICY, None)
DOCS = [MSA_C1, MSA_C2, POLICY]


def test_an_msa_for_a_customer_without_one_replaces_nothing() -> None:
    assert replace_target(DocumentKind.MSA, C1, None, [MSA_C2, POLICY]) is None


def test_an_msa_always_replaces_the_customers_current_one() -> None:
    assert replace_target(DocumentKind.MSA, C1, None, DOCS) == MSA_C1.id
    assert replace_target(DocumentKind.MSA, C1, MSA_C1.id, DOCS) == MSA_C1.id


@pytest.mark.parametrize("named", [MSA_C2.id, POLICY.id, uuid.uuid4()])
def test_an_msa_cannot_replace_anything_but_its_customers_contract(named: uuid.UUID) -> None:
    with pytest.raises(UploadRefused) as caught:
        replace_target(DocumentKind.MSA, C1, named, DOCS)
    assert caught.value.slug == "bad-replace"


def test_an_msa_needs_a_customer() -> None:
    with pytest.raises(UploadRefused) as caught:
        replace_target(DocumentKind.MSA, None, None, DOCS)
    assert caught.value.slug == "customer-required"


def test_a_policy_is_new_or_replaces_the_policy_it_names() -> None:
    assert replace_target(DocumentKind.POLICY, None, None, DOCS) is None
    assert replace_target(DocumentKind.POLICY, None, POLICY.id, DOCS) == POLICY.id


@pytest.mark.parametrize("named", [MSA_C1.id, uuid.uuid4()])
def test_a_policy_cannot_replace_a_contract_or_a_missing_document(named: uuid.UUID) -> None:
    with pytest.raises(UploadRefused) as caught:
        replace_target(DocumentKind.POLICY, None, named, DOCS)
    assert caught.value.slug == "bad-replace"


def test_a_policy_has_no_customer() -> None:
    with pytest.raises(UploadRefused) as caught:
        replace_target(DocumentKind.POLICY, C1, None, DOCS)
    assert caught.value.slug == "no-customer-for-policy"


# ------------------------------------------------------------------ final or retried


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (BudgetExceeded(C1, Decimal("1.00"), Decimal("1.00")), uploads.REASON_BUDGET),
        (TenantNotAllowed("no"), uploads.REASON_NOT_ALLOWED),
        (FixtureMissing("no recording"), uploads.REASON_NO_RECORDING),
        (ValueError("the PDF has no pages"), uploads.REASON_UNREADABLE),
    ],
)
def test_errors_that_retrying_cannot_fix_have_a_reason(exc: Exception, reason: str) -> None:
    assert failure_reason(exc) == reason


@pytest.mark.parametrize("exc", [ProviderUnavailable("down"), ConnectionError("db"), OSError()])
def test_an_outage_is_retried(exc: Exception) -> None:
    assert failure_reason(exc) is None


# ------------------------------------------------------------------ the workflow


class FakeIndexing:
    def __init__(self, fail_times: int = 0, permanent: bool = False) -> None:
        self.fail_times, self.permanent = fail_times, permanent
        self.calls: list[str] = []
        self.failed: list[DocumentFailure] = []

    @activity.defn(name="index_document_upload")
    async def index(self, ref: DocumentUploadRef) -> DocumentIndexed:
        self.calls.append(activity.info().workflow_id or "")
        if self.permanent:
            raise ApplicationError("upload gone", type="ValidationError", non_retryable=True)
        if len(self.calls) <= self.fail_times:
            raise RuntimeError("the provider is down")
        return DocumentIndexed("ready", "doc-1")

    @activity.defn(name="fail_document_upload")
    async def fail(self, failure: DocumentFailure) -> DocumentIndexed:
        self.failed.append(failure)
        return DocumentIndexed("failed", reason=failure.reason)


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    async with await WorkflowEnvironment.start_time_skipping() as e:
        yield e


async def _run(env: WorkflowEnvironment, fake: FakeIndexing) -> DocumentIndexed:
    ref = DocumentUploadRef(TENANT, "u-1")
    async with (
        Worker(env.client, task_queue=p.WF_QUEUE, workflows=[DocumentIndex]),
        Worker(env.client, task_queue=p.LLM_QUEUE, activities=[fake.index]),
        Worker(env.client, task_queue=p.IO_QUEUE, activities=[fake.fail]),
    ):
        result: DocumentIndexed = await env.client.execute_workflow(
            DocumentIndex.run,
            ref,
            id=document_workflow_id(TENANT, "u-1"),
            task_queue=p.WF_QUEUE,
        )
    return result


async def test_the_workflow_id_names_the_tenant_and_the_upload() -> None:
    assert document_workflow_id(TENANT, "u-1") == f"{TENANT}:document:u-1"


async def test_an_upload_is_indexed_on_the_llm_queue(env: WorkflowEnvironment) -> None:
    fake = FakeIndexing(fail_times=1)  # one outage: retried, then ready
    assert await _run(env, fake) == DocumentIndexed("ready", "doc-1")
    assert fake.calls == [f"{TENANT}:document:u-1"] * 2 and fake.failed == []


async def test_an_outage_past_the_retries_marks_the_upload_failed(
    env: WorkflowEnvironment,
) -> None:
    fake = FakeIndexing(fail_times=99)
    got = await _run(env, fake)
    assert got == DocumentIndexed("failed", reason=uploads.REASON_UNAVAILABLE)
    assert len(fake.calls) == p.DOCUMENT_INDEX_RETRY.maximum_attempts == 3
    assert fake.failed == [DocumentFailure(TENANT, "u-1", uploads.REASON_UNAVAILABLE)]


async def test_a_non_retryable_error_is_not_retried(env: WorkflowEnvironment) -> None:
    fake = FakeIndexing(permanent=True)
    got = await _run(env, fake)
    assert got.status == "failed" and len(fake.calls) == 1


def test_the_timeout_is_five_minutes() -> None:
    assert p.DOCUMENT_INDEX_TIMEOUT.total_seconds() == 300
    assert "ValidationError" in (p.DOCUMENT_INDEX_RETRY.non_retryable_error_types or [])
