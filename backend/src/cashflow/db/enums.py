"""Allowed values for status and kind columns (docs/BLUEPRINT.md sections 5 and 6).

Each one becomes a CHECK constraint through `db_enum()`. Add new enums here as tables need them.
"""

from __future__ import annotations

from enum import StrEnum


class TenantStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    READ_ONLY = "read_only"


class ResidencyTier(StrEnum):
    GLOBAL = "global"
    UAE_MANAGED = "uae_managed"
    UAE_SELFHOSTED = "uae_selfhosted"


class Language(StrEnum):
    EN = "en"
    AR = "ar"


class Role(StrEnum):
    """Tenant roles (platform staff roles live in `platform_users`, phase 1.4+)."""

    TENANT_ADMIN = "tenant_admin"
    CONTROLLER = "controller"
    ANALYST = "analyst"
    VIEWER = "viewer"


class PlatformRole(StrEnum):
    """Our own staff (6.6c, `platform_users`): never a tenant role, never in `users`."""

    PLATFORM_ADMIN = "platform_admin"  # creates companies
    PLATFORM_SUPPORT = "platform_support"  # sees the companies list only


class AiApp(StrEnum):
    """Which AI app an MCP client is (6.6c): the per-tenant switch's unit."""

    CLAUDE_CODE = "claude-code"
    CLAUDE_AI = "claude-ai"
    CHATGPT = "chatgpt"
    OTHER = "other"  # a registered client whose callback host is none of the above


class SsoProvider(StrEnum):
    """Identity providers for SSO (section 12.2, phase 2.7)."""

    ENTRA = "entra"
    GOOGLE = "google"


class ActionType(StrEnum):
    """What an approval limit covers (section 5.1)."""

    PAYMENT_ALLOCATION = "payment_allocation"
    CREDIT_NOTE = "credit_note"
    OUTBOUND_MESSAGE = "outbound_message"


class ContactRole(StrEnum):
    BILLING = "billing"
    AP = "ap"
    OWNER = "owner"
    OTHER = "other"


class ContactSource(StrEnum):
    ERP = "erp"
    CRM = "crm"
    MANUAL = "manual"


class InvoiceStatus(StrEnum):
    """Section 6: open → partially_paid → paid; open/partially_paid → credited; any → cancelled."""

    OPEN = "open"
    PARTIALLY_PAID = "partially_paid"
    PAID = "paid"
    CREDITED = "credited"
    CANCELLED = "cancelled"


class ArTaskKind(StrEnum):
    EINVOICE_REJECTED = "einvoice_rejected"
    MANUAL_ACTION = "manual_action"
    UNMATCHED_CASH = "unmatched_cash"
    SALES_HOLD = "sales_hold"


class ArTaskStatus(StrEnum):
    OPEN = "open"
    DONE = "done"


class BankFileFormat(StrEnum):
    MT940 = "mt940"
    CAMT053 = "camt053"
    CSV = "csv"


class Direction(StrEnum):
    CREDIT = "credit"
    DEBIT = "debit"


class BankLineStatus(StrEnum):
    """Section 6. Only credit lines go to matching; debit lines: new → ignored."""

    NEW = "new"
    MATCHING = "matching"
    AUTO_APPLIED = "auto_applied"
    REVIEW = "review"
    APPROVED = "approved"
    REJECTED = "rejected"
    UNMATCHED = "unmatched"
    APPLIED = "applied"
    IGNORED = "ignored"


class AllocationStatus(StrEnum):
    """Section 6. All rows of one proposal_id move together."""

    PROPOSED = "proposed"
    PENDING_REVIEW = "pending_review"
    AWAITING_CONTROLLER = "awaiting_controller"
    APPROVED = "approved"
    APPLIED = "applied"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"
    # Above every approval limit in the tenant: nobody approves it in our app; an
    # `ar_tasks` row (manual_action) tells the team to handle it in the ERP (section 7).
    NEEDS_MANUAL_ACTION = "needs_manual_action"


class ConnectionKind(StrEnum):
    """Section 5.1: which outside system a connection talks to."""

    ODOO = "odoo"
    SALESFORCE = "salesforce"
    GMAIL = "gmail"
    M365 = "m365"
    BANK_SFTP = "bank_sftp"
    BANK_FOLDER = "bank_folder"
    ASP = "asp"
    LLM_BYOK = "llm_byok"


class ConnectionStatus(StrEnum):
    ACTIVE = "active"
    ERROR = "error"  # a permanent error; the tenant_admin has a task
    DISABLED = "disabled"


class MailProvider(StrEnum):
    """Mailbox providers (section 5.2, phase 3.1): the `connections.kind` values that are mail."""

    GMAIL = "gmail"
    M365 = "m365"


class EmailStatus(StrEnum):
    """Section 5.6. `fetched` (3.1) → `classified` (3.2) → `extracted` (3.3) → `processed`;
    `needs_review` when a person must look (too large to read, a classification or extraction
    that doesn't validate, the AI budget spent). `classified` was added in 3.2 (migration
    0012): none of the 3.1 values meant "sorted, not yet read for facts"."""

    FETCHED = "fetched"
    CLASSIFIED = "classified"
    EXTRACTED = "extracted"
    NEEDS_REVIEW = "needs_review"
    PROCESSED = "processed"


class EmailClassification(StrEnum):
    """Section 5.6; set by the classifier (phase 3.2)."""

    DISPUTE = "dispute"
    REMITTANCE = "remittance"
    PROMISE_TO_PAY = "promise_to_pay"
    QUERY = "query"
    OTHER = "other"
    SPAM = "spam"


class EmailLanguage(StrEnum):
    """An email's language (set in 3.2). `mixed`: the corpus has bilingual mails."""

    EN = "en"
    AR = "ar"
    MIXED = "mixed"


class ApprovalSubject(StrEnum):
    PAYMENT_PROPOSAL = "payment_proposal"
    CREDIT_NOTE = "credit_note"
    OUTBOUND_MESSAGE = "outbound_message"


class Decision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class ActorType(StrEnum):
    USER = "user"
    SYSTEM = "system"
    AGENT = "agent"
    PLATFORM = "platform"


class LlmMode(StrEnum):
    """How the gateway answers (section 13.2 step 6). Tests and CI always replay."""

    REPLAY = "replay"  # read the saved answer; never touches the network
    RECORD = "record"  # call the provider and save the answer as a fixture
    LIVE = "live"  # call the provider (the only mode allowed in prod)


class LlmTask(StrEnum):
    """Task classes (section 13.1). The task, not the caller, picks the model class."""

    EXTRACT = "extract"
    CLASSIFY = "classify"
    REASON = "reason"
    DRAFT = "draft"
    # 3.4: texts → vectors for search. No model class: one embedding model per deployment
    # (`models.toml [embedding]`), run locally on CPU, so it never leaves the tenant's tier.
    EMBED = "embed"


class LlmCallStatus(StrEnum):
    """How one gateway call ended (one `llm_usage` row each)."""

    OK = "ok"
    REPAIRED = "repaired"  # the first answer didn't fit the schema; the one repair did
    SCHEMA_ERROR = "schema_error"  # still invalid after the repair: goes to a human
    PROVIDER_ERROR = "provider_error"
    BUDGET_EXCEEDED = "budget_exceeded"  # refused before any call; nothing was spent


class DeliveryStatus(StrEnum):
    """Section 10.3 (Postgres mode): one `event_deliveries` row per consumer per event."""

    PENDING = "pending"
    DONE = "done"
    DEAD = "dead"  # failed 3 times: the Postgres version of a dead-letter queue


class EmbeddingSource(StrEnum):
    """What an `embeddings` row embeds (section 5.6, phase 3.4)."""

    EMAIL = "email"
    DISPUTE = "dispute"
    # 3.5: a contract or policy section's text, as a chunk. Only the PageIndex eval's
    # side-by-side uses it (`evals/pageindex`): clauses are found by the tree, not by search.
    DOCUMENT_NODE = "document_node"


class DocumentKind(StrEnum):
    """What a stored contract or policy PDF is (section 5.6, phase 3.5)."""

    MSA = "msa"  # a customer's master service agreement: `customer_id` is set
    POLICY = "policy"  # one of the tenant's own policies: no customer


class DocumentUploadStatus(StrEnum):
    """A contract or policy uploaded from the web app (P2-11, `document_uploads.status`).

    `queued` (stored, the indexing workflow started) → `indexing` → `ready` (its
    `documents` row and tree exist) or `failed` (`failure_reason` says why, in short)."""

    QUEUED = "queued"
    INDEXING = "indexing"
    READY = "ready"
    FAILED = "failed"


class DisputeClaimType(StrEnum):
    """What a customer disputes (section 5.5; phase 3.4). The corpus's and the extractor's
    words (`EmailFacts.claim_type`, 3.3), so a dispute opened from an email keeps its type;
    BLUEPRINT's planned `short_delivery`/`pricing` are `quantity_mismatch`/`pricing_error`."""

    DAMAGED_GOODS = "damaged_goods"
    PRICING_ERROR = "pricing_error"
    QUANTITY_MISMATCH = "quantity_mismatch"
    DELIVERY_DELAY = "delivery_delay"
    SERVICE_QUALITY = "service_quality"
    DUPLICATE_BILLING = "duplicate_billing"
    OTHER = "other"


class DisputeStatus(StrEnum):
    """Section 6 (`disputes.status`). 3.4 stores past disputes (`resolved`,
    `closed_no_action`); the triage workflow (3.6) moves new ones through the rest."""

    OPEN = "open"
    INVESTIGATING = "investigating"
    RECOMMENDED = "recommended"
    AWAITING_CONTROLLER = "awaiting_controller"
    APPROVED = "approved"
    REJECTED = "rejected"
    RESOLVED = "resolved"
    CLOSED_NO_ACTION = "closed_no_action"
    NEEDS_MANUAL_ACTION = "needs_manual_action"
    # 3.7: a person accepted `request_evidence`: the dispute stays open and visible, waiting
    # for the customer's evidence (a new triage reads it; nothing is credited meanwhile).
    AWAITING_EVIDENCE = "awaiting_evidence"


class DecidedAction(StrEnum):
    """What a person decided on a dispute (3.7): the agent's action words, minus `escalate`
    (escalating is the agent asking a person; the person must pick one of these)."""

    REJECT_CLAIM = "reject_claim"
    FULL_CREDIT = "full_credit"
    PARTIAL_CREDIT = "partial_credit"
    REQUEST_EVIDENCE = "request_evidence"


class CreditNoteStatus(StrEnum):
    """Section 6 (`credit_notes.status`, 3.7). `cancelled`: the ERP refused before anything
    was created there (the dispute went back to `recommended`); never a reversal."""

    REQUESTED = "requested"
    CREATED_IN_ERP = "created_in_erp"
    E_INVOICE_SUBMITTED = "e_invoice_submitted"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class OutboundStatus(StrEnum):
    """Section 6 (`outbound_messages.status`, 3.7). Nothing is sent from `draft`."""

    DRAFT = "draft"
    APPROVED = "approved"
    SENDING = "sending"
    SENT = "sent"
    BLOCKED = "blocked"  # not on the allowlist, or a daily cap reached
    FAILED = "failed"  # the provider failed after retries
    DISCARDED = "discarded"  # a person rejected the draft


class ReplyLanguage(StrEnum):
    """An outbound message's language (3.7): English, Arabic, or both in one message."""

    EN = "en"
    AR = "ar"
    BILINGUAL = "bilingual"


class EvidenceKind(StrEnum):
    """What one `dispute_evidence` row is (3.6): which read-only tool's result it holds."""

    CLAUSE = "clause"  # a contract or policy section (find_clause)
    SIMILAR_CASE = "similar_case"  # a past dispute (find_similar_cases)
    INVOICE_FACT = "invoice_fact"  # the invoice's structured fields (get_invoice)
    EINVOICE_STATUS = "einvoice_status"  # the e-invoice's clearance status (get_einvoice_status)
    GROUP_EXPOSURE = "group_exposure"  # the customer group's open AR and disputes


class DisputeOutcome(StrEnum):
    """How a closed dispute ended (the corpus's `resolution_type`)."""

    CREDIT_NOTE = "credit_note"  # the full claimed amount credited
    PARTIAL_CREDIT = "partial_credit"
    INVOICE_CORRECTION = "invoice_correction"  # a corrected invoice instead of a credit note
    NO_ACTION = "no_action"  # the claim was rejected


class SalesHoldStatus(StrEnum):
    """A sales hold (phase 4.0, ADR-021): dunning for the customer waits while it is active."""

    ACTIVE = "active"
    RELEASED = "released"


class SalesHoldRelease(StrEnum):
    """Why a hold was released: a person, or the deal no longer qualifies."""

    BY_PERSON = "by_person"  # a controller or tenant admin, with a comment
    DEAL_CLOSED = "deal_closed"  # won or lost in the CRM
    OUT_OF_WINDOW = "out_of_window"  # the close date left the window (passed, or moved out)
    DEAL_DELETED = "deal_deleted"  # deleted in the CRM (seen on a sync or the daily check)
    BELOW_AMOUNT = "below_amount"  # the amount fell, or the tenant raised the minimum
    NOT_AED = "not_aed"  # the deal's currency changed away from AED
    UNLINKED = "unlinked"  # the CRM account no longer points at this customer
    CRM_DISCONNECTED = "crm_disconnected"  # `make crm-disconnect`


class CollectionStatus(StrEnum):
    """A collection case (phase 4.1; BLUEPRINT 6 `collection_cases.status`, as built).

    `active`: waiting for the next reminder's date; `paused`: a reason in `paused_reason`
    (a dispute, a sales hold, a promise to pay, no allowlisted contact); `waiting_approval`:
    a reminder draft waits for a person; `closed`: the invoice no longer needs collecting
    (paid, credited, cancelled); `stopped`: automation ended (a person's stop, or the +45
    day call task)."""

    ACTIVE = "active"
    PAUSED = "paused"
    WAITING_APPROVAL = "waiting_approval"
    CLOSED = "closed"
    STOPPED = "stopped"


class CollectionPause(StrEnum):
    """Why a case is paused (4.1). Checked in this order; the first that holds wins."""

    DISPUTE = "dispute"  # a dispute on the invoice that isn't closed
    SALES_HOLD = "sales_hold"  # `is_on_sales_hold()` (4.0)
    PROMISE_TO_PAY = "promise_to_pay"  # until the promised date + 3 days
    NO_CONTACT = "no_allowlisted_contact"  # nobody to write to: a task
    EINVOICE_REJECTED = "einvoice_rejected"  # 4.3: the invoice's latest e-invoice status is RE


class EInvoiceStatus(StrEnum):
    """An e-invoice submission's status (4.3), from the ASP's MLS: AB → received, AP →
    accepted (delivered to the buyer's side), RE → rejected. Never "paid": MLS is technical."""

    SUBMITTED = "submitted"
    RECEIVED = "received"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class EInvoiceVerdict(StrEnum):
    """What one MLS did to its submission (4.3, the precedence table in `einvoice.service`)."""

    APPLIED = "applied"  # moved the status forward
    STALE = "stale"  # an AB after a final status (or a second AB): kept, not applied
    REPEAT = "repeat"  # the same final code again
    CONFLICT = "conflict"  # AP after RE or RE after AP: the first final status stays


class CollectionOutcome(StrEnum):
    """How a case ended (set exactly when it is closed or stopped)."""

    PAID = "paid"
    CREDITED = "credited"
    CANCELLED = "cancelled"
    CALL_CUSTOMER = "call_customer"  # +45 days: automation stops, a controller calls
    STOPPED_BY_PERSON = "stopped_by_person"


class CollectionDraftStatus(StrEnum):
    """One reminder draft's fate (4.1). The message itself (`outbound_messages`) carries the
    approval and the send; this row is the case's record of the step."""

    PENDING = "pending"  # waiting for a person
    APPROVED = "approved"  # approved, not sent yet
    SENT = "sent"
    REJECTED = "rejected"  # a person rejected it: the step counts as handled
    BLOCKED = "blocked"  # the send refused it (allowlist, a daily cap)
    WITHDRAWN = "withdrawn"  # the case paused, closed or skipped before it was sent
    FAILED = "failed"
