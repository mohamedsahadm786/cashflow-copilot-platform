"""Phase 3.9 without a database: the inbox's reasons and advice, the evidence card helpers,
and the new routes' authentication (a 401 before anything is read)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from cashflow.api import openapi_export
from cashflow.config import Settings
from cashflow.db.enums import EvidenceKind
from cashflow.db.models.search import DisputeEvidence
from cashflow.disputes.screen import split_clause_ref, structured_fields
from cashflow.inbox import (
    EMAIL_ADVICE,
    REVIEW_ACTIONS,
    SAGA_ADVICE,
    TASK_ADVICE,
    email_reason,
    task_advice,
    task_detail,
    task_reason,
)
from cashflow.main import create_app


# ------------------------------------------------------------------ the inbox's reasons
@pytest.mark.parametrize(
    ("action", "details", "cls", "code", "detail"),
    [
        (
            "email.sender_unverified",
            {"reason": "unverified_sender", "from_email": "x@evil.example.net"},
            "dispute",
            "unverified_sender",
            None,
        ),
        (
            "email.classification_failed",
            {"reason": "SchemaError"},
            None,
            "classifier_refused",
            "SchemaError",
        ),
        (
            "email.classification_failed",
            {"reason": "classifier_unavailable"},
            None,
            "classifier_refused",
            "classifier_unavailable",
        ),
        (
            "email.facts_rejected",
            {"reason": "facts_not_in_email"},
            "dispute",
            "facts_rejected",
            "facts_not_in_email",
        ),
        ("email.rejected_too_large", {"reason": "email_too_large"}, None, "too_large", None),
        (None, {}, "spam", "spam", None),
        (None, {}, "dispute", "needs_review", None),
    ],
)
def test_every_inbox_email_says_why(
    action: str | None, details: dict[str, str], cls: str | None, code: str, detail: str | None
) -> None:
    reason = email_reason(action, details, cls)
    assert (reason.code, reason.detail) == (code, detail)
    assert reason.advice == EMAIL_ADVICE[code] and reason.advice


def test_every_review_action_has_advice() -> None:
    assert set(REVIEW_ACTIONS.values()) <= set(EMAIL_ADVICE)
    # The sender gate's audit row (cashflow.mail.sender) and the size limit's are covered.
    assert REVIEW_ACTIONS["email.sender_unverified"] == "unverified_sender"


def test_a_long_or_odd_detail_is_cut_and_never_breaks_the_page() -> None:
    reason = email_reason("email.facts_rejected", {"reason": "x" * 999}, "dispute")
    assert reason.detail is not None and len(reason.detail) == 200
    assert email_reason("email.facts_rejected", None, None).detail is None


@pytest.mark.parametrize(
    ("kind", "details", "title", "reason", "advice"),
    [
        (
            "manual_action",
            {"reason": "mailbox_reauth_required", "connection_id": "c"},
            "Gmail authorization expired",
            "mailbox_reauth_required",
            TASK_ADVICE["mailbox_reauth_required"],
        ),
        (
            "einvoice_rejected",
            {"reason": "einvoice_rejected", "dispute_id": "d"},
            "Fix credit note CN-1",
            "einvoice_rejected",
            TASK_ADVICE["einvoice_rejected"],
        ),
        (
            "manual_action",
            {"reason": "saga_resolve", "dispute_id": "d"},
            "The saga failed",
            "saga_resolve",
            SAGA_ADVICE,
        ),
        (
            "manual_action",
            {"subject_type": "credit_note", "subject_id": "s", "amount": "77400.00"},
            "Handle in the ERP: 77,400.00 AED is above every approval limit",
            "above_every_limit",
            TASK_ADVICE["above_every_limit"],
        ),
        ("sales_hold", {}, "Hold sales to TechMart", "sales_hold", TASK_ADVICE["sales_hold"]),
        (
            "unmatched_cash",
            {"reason": "No rule fired; candidates for a human"},
            "Unmatched payment of AED 169,000.00 on 2026-11-09",
            "unmatched_cash",
            TASK_ADVICE["unmatched_cash"],
        ),
        (
            "manual_action",
            {"reason": "brand_new_reason"},
            "Do X by hand",
            "brand_new_reason",
            "Do X by hand",
        ),
    ],
)
def test_every_task_says_what_to_do(
    kind: str, details: dict[str, str], title: str, reason: str, advice: str
) -> None:
    assert task_reason(kind, details) == reason
    assert task_advice(kind, details, title) == advice


def test_a_reason_written_as_a_sentence_is_shown_as_detail_not_as_a_code() -> None:
    assert task_detail({"reason": "No rule fired; candidates for a human"}) == (
        "No rule fired; candidates for a human"
    )
    assert task_detail({"reason": "einvoice_rejected"}) is None
    assert task_detail({}) is None


# ------------------------------------------------------------------ evidence cards
def test_a_clause_ref_splits_into_its_document_and_section() -> None:
    assert split_clause_ref("Master Service Agreement — Al Noor Medical Supplies §7.3") == (
        "Master Service Agreement — Al Noor Medical Supplies",
        "7.3",
    )
    assert split_clause_ref("A § B §12.4") == ("A § B", "12.4")  # the last mark wins
    assert split_clause_ref("INV-2026-0076") is None
    assert split_clause_ref(" §7.3") is None


def _evidence(kind: EvidenceKind, excerpt: str) -> DisputeEvidence:
    return DisputeEvidence(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        dispute_id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        handle="E1",
        kind=kind,
        tool="get_invoice",
        ref="INV-2026-0076",
        excerpt=excerpt,
    )


def test_structured_fields_come_from_the_tools_json_and_never_from_a_clause() -> None:
    fields = {"invoice_number": "INV-2026-0076", "open_amount": "24085.00"}
    assert structured_fields(_evidence(EvidenceKind.INVOICE_FACT, json.dumps(fields))) == fields
    assert structured_fields(_evidence(EvidenceKind.CLAUSE, json.dumps(fields))) is None
    assert structured_fields(_evidence(EvidenceKind.SIMILAR_CASE, "not json")) is None
    assert structured_fields(_evidence(EvidenceKind.SIMILAR_CASE, "[1, 2]")) is None


# ------------------------------------------------------------------ the routes
@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    # No lifespan: a request without a token is refused before any database read.
    yield TestClient(create_app(settings), base_url="https://testserver")


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/inbox/emails",
        "/api/v1/inbox/tasks",
        f"/api/v1/emails/{uuid.uuid4()}/original",
        f"/api/v1/disputes/{uuid.uuid4()}",
    ],
)
def test_the_new_reads_need_a_token(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_the_new_routes_and_models_are_in_the_api_document() -> None:
    doc = openapi_export.build()
    for path in (
        "/api/v1/inbox/emails",
        "/api/v1/inbox/tasks",
        "/api/v1/emails/{email_id}/original",
    ):
        assert "get" in doc["paths"][path]
    names = doc["components"]["schemas"]
    for model in (
        "InboxEmailOut",
        "InboxTaskOut",
        "OriginalEmailOut",
        "ClauseCardOut",
        "DisputeFactsOut",
    ):
        assert model in names
    evidence = names["EvidenceOut"]["properties"]
    assert {"clause", "fields", "cited", "tool"} <= set(evidence)
