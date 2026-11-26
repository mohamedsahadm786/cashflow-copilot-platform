"""What workflows and activities pass to each other (all of it lands in Temporal's history).

Plain frozen dataclasses of strings and ints: Temporal stores them as JSON, and the workflow
sandbox can import this module without touching the database or the network. Ids travel as
strings; the activity turns them back into `uuid.UUID` before it opens a tenant transaction.
Never put file bytes, bank reference text or anything secret here: ids and S3 keys only.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class StatementRef:
    tenant_id: str
    statement_id: str


@dataclass(frozen=True)
class MatchSummary:
    """A statement's credit lines after the rules ran, read back from the database (so a
    retried activity reports the same thing as the first try)."""

    auto_applied: int
    review: int
    unmatched: int
    follow_up: list[str] = field(default_factory=list)  # line ids that need a person


@dataclass(frozen=True)
class LineRef:
    tenant_id: str
    bank_line_id: str


@dataclass(frozen=True)
class LineState:
    status: str
    final: bool  # applied, auto_applied or ignored: nothing left to wait for


@dataclass(frozen=True)
class LineChanged:
    """The `line_changed` signal: "something happened to this line, look again". It only
    wakes the workflow; the database says what actually happened. `event_id` (the outbox
    event that caused it) lets the workflow ignore the same signal sent twice."""

    event_id: str


@dataclass(frozen=True)
class Reminder:
    line: LineRef
    number: int  # 1 = the first reminder (after 3 days), 2 = a day later, ...


# ------------------------------------------------------------------ scheduled intake (2.3c)


@dataclass(frozen=True)
class PollRef:
    tenant_id: str
    tenant_slug: str  # names the bank folder (laptop) or the SFTP account (M6)


@dataclass(frozen=True)
class FileRef:
    tenant_id: str
    tenant_slug: str
    name: str
    size: int


@dataclass(frozen=True)
class StoredFile:
    name: str
    outcome: str  # loaded | duplicate (this exact file was loaded before) | rejected
    statement_id: str | None = None
    sha256: str | None = None
    error: str | None = None  # why it was rejected (the parser's message: a position, no content)


@dataclass(frozen=True)
class ErpSyncRef:
    tenant_id: str
    connection_id: str


@dataclass(frozen=True)
class ErpSyncSummary:
    customers_created: int
    customers_updated: int
    invoices_created: int
    invoices_updated: int
    events: int


@dataclass(frozen=True)
class TenantRef:
    tenant_id: str


# ------------------------------------------------------------------ the AR mailbox (3.1a)


@dataclass(frozen=True)
class MailSyncRef:
    tenant_id: str
    connection_id: str
    # MailboxSync only: children per run before it continues as new. 0 = the policy's 500;
    # tests pass a small number (the workflow sandbox can't see a patched constant).
    continue_after: int = 0


@dataclass(frozen=True)
class MailPage:
    """One page of new message ids and the cursor to save once their children exist."""

    message_ids: list[str]
    cursor: str | None
    more: bool


@dataclass(frozen=True)
class MailCursor:
    ref: MailSyncRef
    history_id: str


@dataclass(frozen=True)
class MailSyncSummary:
    pages: int
    children_started: int  # start attempts this run (one already running or done counts too)
    cursor: str | None


@dataclass(frozen=True)
class EmailRef:
    tenant_id: str
    connection_id: str
    message_id: str  # the provider's id


@dataclass(frozen=True)
class FetchedEmail:
    """`fetch_email`'s answer: an id and what happened, never the email's content."""

    email_id: str
    outcome: str  # stored | duplicate (fetched before) | too_large (a person must look)


@dataclass(frozen=True)
class EmailToClassify:
    tenant_id: str
    email_id: str


@dataclass(frozen=True)
class ClassifiedEmail:
    """`classify_email`'s answer: the class and language words, never the email's text."""

    email_id: str
    # classified | unchanged (classified or sent for review before) | needs_review
    outcome: str
    classification: str | None = None
    language: str | None = None


@dataclass(frozen=True)
class ExtractedEmail:
    """`extract_email_facts`'s answer: what happened and whether the facts are valid, never
    the facts themselves (they stay in Postgres, out of Temporal's history)."""

    email_id: str
    # extracted | needs_review (invalid facts, or no valid answer) | unchanged (done before,
    # or no longer `classified`) | skipped (a class that is not read for facts)
    outcome: str
    is_valid: bool | None = None


@dataclass(frozen=True)
class EmbeddedEmail:
    """`embed_email`'s answer (3.4): what happened to the email's search vector, never the
    vector (it stays in Postgres, out of Temporal's history)."""

    email_id: str
    # embedded (sent to the model) | reused (the same text was embedded before: copied) |
    # unchanged (its vector is already right) | skipped (not searchable: spam, other, no text)
    outcome: str


@dataclass(frozen=True)
class EmailReview:
    """Send an email to a person (`email_needs_review`: the classifier could not run;
    `email_facts_needs_review`: the extractor could not run)."""

    tenant_id: str
    email_id: str
    reason: str


@dataclass(frozen=True)
class MailRenewRef:
    tenant_id: str
    connection_id: str | None = None  # None: every mailbox of the tenant


@dataclass(frozen=True)
class RenewedSubscription:
    connection_id: str
    expires_at: str  # ISO 8601, UTC


# ------------------------------------------------------------------ dispute triage (3.6)
@dataclass(frozen=True)
class TriageRef:
    """`DisputeTriage`'s input: the email and the dispute id derived from it
    (`cashflow.disputes.triage.dispute_id_for`). Ids only."""

    tenant_id: str
    email_id: str
    dispute_id: str


@dataclass(frozen=True)
class DisputeOpened:
    dispute_id: str
    outcome: str  # opened | unchanged | not_opened
    reason: str | None = None


@dataclass(frozen=True)
class DisputeRef:
    tenant_id: str
    dispute_id: str


@dataclass(frozen=True)
class DisputeRecommended:
    """The stored recommendation's action word and who must decide; never its text."""

    dispute_id: str
    outcome: str  # recommended | unchanged
    action: str | None = None
    escalation_required: bool | None = None
