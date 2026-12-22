"""Every event type the code writes, its aggregate (= its Kafka topic) and its schema versions.

    event type                →  aggregate type          →  topic (5.2, ADR-033)
    ar.payment.applied           invoice                    cashflow.invoice
    ar.dispute.decided           dispute                    cashflow.dispute

Debezium routes a message by the outbox row's `aggregate_type`, so a Kafka consumer that wants
an event type must subscribe to its aggregate's topic, and it gets the topic's other event
types too (it skips them). This table is how a consumer finds its topics (5.3) and how it
tells a **known event type it doesn't want** (skip) from an **unknown one** (a poison
message: a producer newer than this consumer, or garbage → DLQ).

`tests/unit/test_events_catalog.py` holds it to the code: every `add_event(...)` call's event
type and aggregate type must be a row here, so a new event can't silently miss its topic.

`ar.approval.recorded` and `ar.approval.needs_manual_action` take the approval subject's type
as their aggregate (`payment_proposal`, `dispute`, `credit_note`, `outbound_message`, ...): they
are listed with every subject type they can have.

Schema versions (5.4, ADR-035): each type's versions are its files in `events/schemas/<type>/`
(`contracts.py`); `CURRENT_VERSION` is what `add_event` writes, `SCHEMA_VERSIONS` what a consumer
can read (older ones through an upcaster). A version not listed is a poison message. The
compatibility rules between versions: `schema_check.py` (`make schema-check`).
"""

from __future__ import annotations

from cashflow.db.enums import ApprovalSubject
from cashflow.events import contracts

SUBJECT_TYPES = frozenset(s.value for s in ApprovalSubject)

# event type -> the aggregate types it is written with
EVENT_AGGREGATES: dict[str, frozenset[str]] = {
    "ar.approval.recorded": SUBJECT_TYPES,
    "ar.approval.needs_manual_action": SUBJECT_TYPES,
    "ar.bank_line.received": frozenset({"bank_statement"}),
    "ar.invoice.synced": frozenset({"invoice"}),
    "ar.payment.applied": frozenset({"invoice"}),
    "ar.email.received": frozenset({"email"}),
    "ar.email.classified": frozenset({"email"}),
    "ar.email.facts_extracted": frozenset({"email"}),
    # P2-18: a held email released when the ERP sync added its sender (no consumer yet: the
    # re-run is started by the sync itself; the event is the record).
    "ar.email.sender_verified": frozenset({"email"}),
    "ar.dispute.opened": frozenset({"dispute"}),
    "ar.dispute.recommended": frozenset({"dispute"}),
    "ar.dispute.decided": frozenset({"dispute"}),
    "ar.dispute.resolved": frozenset({"dispute"}),
    "ar.dispute.saga_failed": frozenset({"dispute"}),
    "ar.credit_note.issued": frozenset({"credit_note"}),
    "ar.outbound_message.drafted": frozenset({"outbound_message"}),
    "ar.outbound_message.decided": frozenset({"outbound_message"}),
    "ar.outbound_message.blocked": frozenset({"outbound_message"}),
    "ar.outbound_message.sent": frozenset({"outbound_message"}),
    "ar.outbound_message.failed": frozenset({"outbound_message"}),
    "sales_hold.opened": frozenset({"sales_hold"}),
    "sales_hold.released": frozenset({"sales_hold"}),
    "einvoice.submitted": frozenset({"einvoice_submission"}),
    "einvoice.accepted": frozenset({"einvoice_submission"}),
    "einvoice.rejected": frozenset({"einvoice_submission"}),
    "collection.reminder_drafted": frozenset({"collection_case"}),
    "collection.reminder_approved": frozenset({"collection_case"}),
    "collection.reminder_sent": frozenset({"collection_case"}),
    "collection.reminder_requested": frozenset({"collection_case"}),
    "collection.case_paused": frozenset({"collection_case"}),
    "collection.case_resumed": frozenset({"collection_case"}),
    "collection.case_closed": frozenset({"collection_case"}),
    "collection.step_skipped": frozenset({"collection_case"}),
    # 6.6c: a company created in the platform console (no consumer yet: the event is the
    # record a later provisioning step, e.g. billing or a CRM of ours, subscribes to).
    "tenant.created": frozenset({"tenant"}),
    # P2-11 (ADR-044): contracts and policies uploaded from the web app. No consumer yet: the
    # record a later step (e.g. re-running disputes that found no clause) subscribes to.
    "document.uploaded": frozenset({"document"}),
    "document.indexed": frozenset({"document"}),
    "document.index_failed": frozenset({"document"}),
    "document.replaced": frozenset({"document"}),
    "document.deleted": frozenset({"document"}),
}


def _versions() -> dict[str, frozenset[int]]:
    missing = sorted(set(EVENT_AGGREGATES) - contracts.event_types())
    if missing:
        raise RuntimeError(f"event types with no schema file in events/schemas/: {missing}")
    return {t: contracts.versions(t) for t in EVENT_AGGREGATES}


# event type -> the payload schema versions this code can read (the files; 5.4)
SCHEMA_VERSIONS: dict[str, frozenset[int]] = _versions()
# event type -> the version add_event writes (the newest file)
CURRENT_VERSION: dict[str, int] = {t: max(v) for t, v in SCHEMA_VERSIONS.items()}

TOPIC_PREFIX = "cashflow."


def topic_for(aggregate_type: str) -> str:
    """One topic per aggregate type (the 5.2 router's `cashflow.${routedByValue}`)."""
    return f"{TOPIC_PREFIX}{aggregate_type}"


def topics_for(event_types: frozenset[str]) -> list[str]:
    """The topics a consumer of `event_types` must subscribe to (sorted, no repeats)."""
    unknown = sorted(event_types - EVENT_AGGREGATES.keys())
    if unknown:
        raise KeyError(f"event types missing from the catalog: {unknown}")
    return sorted({topic_for(a) for t in event_types for a in EVENT_AGGREGATES[t]})
