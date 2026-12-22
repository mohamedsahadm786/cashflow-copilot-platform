"""The AR mailbox as workflows (BLUEPRINT 9.4; phase 3.1a, approved 25 Nov 2026).

    MailboxSync            `{t}:mailsync:{c}`          list what's new → one EmailIngest each
    EmailIngest            `{t}:email:{c}:{message}`   fetch_email (3.1) → classify_email (3.2)
                                                       → email_sender_gate (3.8, action classes)
                                                       → extract_email_facts (3.3)
                                                       → embed_email (3.4)
                                                       → DisputeTriage child (3.6)
    EmailIngest again      `{t}:email:{c}:{message}:recheck`  started by `ErpSync` (P2-18)
                                                       for an email the sender gate held
                                                       whose sender the ERP has added since
    MailSubscriptionRenew  schedule, daily             renew the mailbox's watch

**Why a sync workflow at all** (BLUEPRINT had the webhook start `EmailIngest` directly): a
Gmail push carries no message id, only the mailbox and its new `historyId`. What arrived has
to be asked for (`history.list` from the position we saved), page by page, and the saved
position must move only once every message of a page has its own workflow. That is
`MailboxSync`; the webhook just tells it "something changed".

**MailboxSync**, started by the webhook (signal-with-start, signal `changed`) and by the
15-minute catch-up schedule:
1. `mail_list_new` → up to 100 new message ids after the saved cursor;
2. one `EmailIngest` child per id, **abandoned** (the sync is done once they exist);
3. `mail_save_cursor` → the next page; until the provider says there is no more;
4. a `changed` signal that came in meanwhile → once more from step 1, then finish;
5. after 500 children it continues as new (the next run starts from the saved cursor), so
   its history stays small however much mail arrives.

**Two syncs at once are harmless** (the schedule's run, `{t}:mailsync:{c}-<time>`, and the
webhook's, `{t}:mailsync:{c}`, can overlap): a child's id is the message's, so a second start
is refused (`WorkflowAlreadyStartedError`, suppressed; a finished child is not run again:
`ALLOW_DUPLICATE_FAILED_ONLY`), `fetch_email` returns the existing row, and the cursor
moves only forward. The worst case is a page listed twice.

Workflow code here is deterministic: no I/O, no clock, no random. Email content never enters
it: ids and positions only.
"""

from __future__ import annotations

import contextlib
import uuid

from temporalio import workflow
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ActivityError, WorkflowAlreadyStartedError
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from cashflow.mail.extract import EXTRACT_CLASSES
    from cashflow.mail.sender import ACTION_CLASSES
    from cashflow.workflows import policies as p
    from cashflow.workflows.disputes import DisputeTriage, dispute_workflow_id
    from cashflow.workflows.mail_activities import MailActivities, MailAiActivities
    from cashflow.workflows.types import (
        ClassifiedEmail,
        EmailRef,
        EmailReview,
        EmailToClassify,
        ExtractedEmail,
        FetchedEmail,
        MailCursor,
        MailRenewRef,
        MailSyncRef,
        MailSyncSummary,
        RenewedSubscription,
        SenderGate,
        TenantRef,
        TriageRef,
    )


# `workflow.patched` marker: EmailIngest runs started before 3.2 (fetch only) keep their path
# when replayed; new runs classify after the fetch (BLUEPRINT 9.4 versioning).
CLASSIFY_PATCH = "classify-3.2"
# The same for 3.3: runs started before it end after the classifier when replayed.
EXTRACT_PATCH = "extract-3.3"
# And for 3.4: runs started before it end after the extractor when replayed.
EMBED_PATCH = "embed-3.4"
# 3.6: a dispute email with valid facts starts its DisputeTriage child.
TRIAGE_PATCH = "triage-3.6"
# 3.8: an action-class email from a sender who is not a known contact stops for a person
# (`cashflow.mail.sender`); runs started before it keep their path when replayed.
SENDER_GATE_PATCH = "sender-gate-3.8"
# = cashflow.disputes.triage.DISPUTE_NAMESPACE (not imported: that module needs the database;
# a unit test pins the two equal). uuid5 is a pure function: safe in workflow code.
DISPUTE_NAMESPACE = uuid.UUID("3b6f0d52-3c1e-4f7a-9d0e-6b1f3a5c3606")


def mailsync_workflow_id(tenant_id: str, connection_id: str) -> str:
    return f"{tenant_id}:mailsync:{connection_id}"


def email_workflow_id(tenant_id: str, connection_id: str, message_id: str) -> str:
    return f"{tenant_id}:email:{connection_id}:{message_id}"


def email_recheck_workflow_id(tenant_id: str, connection_id: str, message_id: str) -> str:
    """P2-18: the second `EmailIngest` of an email the sender gate held, started by `ErpSync`
    once the ERP added its sender (the first run's id is finished: Temporal refuses it)."""
    return f"{email_workflow_id(tenant_id, connection_id, message_id)}:recheck"


@workflow.defn(name="EmailIngest")
class EmailIngest:
    """3.1: fetch and store the message. 3.2: classify it (`llm` queue, quarantined). 3.3:
    read its facts (`llm` queue, quarantined) when its class leads to work (dispute,
    remittance, promise to pay, query); spam and other stop here, visible to a person. 3.4:
    make it searchable (`llm` queue: the local embedding model), after the extractor, for
    the same four classes. 3.8: before that, a dispute / remittance / promise to pay from a
    sender who is not a known contact stops (`email_sender_gate`: `needs_review`, a task).
    3.6: a `dispute` whose facts are valid starts its
    `DisputeTriage` child (abandoned: the triage outlives this run); invalid facts or any
    other class → no dispute, the email stays for a person. Next: the payment-reply and
    remittance routes.

    A message too large to fetch is already `needs_review` and has no text: not classified.
    A duplicate (fetched by an earlier run) is passed on anyway: if that run died between
    two steps, this one finishes the job; if not, each activity leaves its finished row
    alone without a model call (the classifier answers `unchanged` with the stored class,
    so an email classified by the earlier run is still extracted)."""

    @workflow.run
    async def run(self, ref: EmailRef) -> FetchedEmail:
        fetched = await workflow.execute_activity_method(
            MailActivities.fetch_email,
            ref,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.CONNECTOR_TIMEOUT,
            retry_policy=p.MAIL_FETCH_RETRY,
        )
        if fetched.outcome != "too_large" and workflow.patched(CLASSIFY_PATCH):
            email = EmailToClassify(ref.tenant_id, fetched.email_id)
            sorted_as = await self._classify(email)
            if (
                sorted_as is not None
                and sorted_as.classification in ACTION_CLASSES
                and workflow.patched(SENDER_GATE_PATCH)
                and not (await self._sender_gate(email)).passed
            ):
                return fetched  # an unknown sender: needs_review + a task, for a person
            if (
                sorted_as is not None
                and sorted_as.classification in EXTRACT_CLASSES
                and workflow.patched(EXTRACT_PATCH)
            ):
                extracted = await self._extract(email)
                if workflow.patched(EMBED_PATCH):
                    await self._embed(email)
                if (
                    sorted_as.classification == "dispute"
                    and extracted is not None
                    and extracted.is_valid is True
                    and workflow.patched(TRIAGE_PATCH)
                ):
                    await self._triage(email)
        return fetched

    @staticmethod
    async def _sender_gate(email: EmailToClassify) -> SenderGate:
        return await workflow.execute_activity_method(
            MailActivities.email_sender_gate,
            email,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.IO_TIMEOUT,
            retry_policy=p.IO_RETRY,
        )

    @staticmethod
    async def _triage(email: EmailToClassify) -> None:
        dispute_id = str(uuid.uuid5(DISPUTE_NAMESPACE, f"{email.tenant_id}:{email.email_id}"))
        # Already running or done (a re-run of this email): the triage is idempotent anyway.
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await workflow.start_child_workflow(
                DisputeTriage.run,
                TriageRef(email.tenant_id, email.email_id, dispute_id),
                id=dispute_workflow_id(email.tenant_id, dispute_id),
                task_queue=p.WF_QUEUE,
                parent_close_policy=ParentClosePolicy.ABANDON,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
            )

    @staticmethod
    async def _embed(email: EmailToClassify) -> None:
        try:
            await workflow.execute_activity_method(
                MailAiActivities.embed_email,
                email,
                task_queue=p.LLM_QUEUE,
                start_to_close_timeout=p.LLM_TIMEOUT,
                retry_policy=p.LLM_RETRY,
            )
        except ActivityError:
            # Every retry failed: the email stays stored, classified and read, just not
            # searchable yet; `make embed-backfill` indexes it later. Nothing waits on it.
            workflow.logger.warning("email embedding failed; the email is not searchable yet")

    @staticmethod
    async def _classify(email: EmailToClassify) -> ClassifiedEmail | None:
        try:
            return await workflow.execute_activity_method(
                MailAiActivities.classify_email,
                email,
                task_queue=p.LLM_QUEUE,
                start_to_close_timeout=p.LLM_TIMEOUT,
                retry_policy=p.LLM_RETRY,
            )
        except ActivityError:
            # Every retry failed (the provider stayed down): a person sorts it, as the bank
            # line waits for a person when the 2.4 AI step fails.
            workflow.logger.warning("email classification failed; the email waits for a person")
            await workflow.execute_activity_method(
                MailActivities.email_needs_review,
                EmailReview(email.tenant_id, email.email_id, "classifier_unavailable"),
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.IO_TIMEOUT,
                retry_policy=p.IO_RETRY,
            )
            return None

    @staticmethod
    async def _extract(email: EmailToClassify) -> ExtractedEmail | None:
        try:
            return await workflow.execute_activity_method(
                MailAiActivities.extract_email_facts,
                email,
                task_queue=p.LLM_QUEUE,
                start_to_close_timeout=p.LLM_TIMEOUT,
                retry_policy=p.LLM_RETRY,
            )
        except ActivityError:
            # Every retry failed: the classified email waits for a person, as above.
            workflow.logger.warning("email extraction failed; the email waits for a person")
            await workflow.execute_activity_method(
                MailActivities.email_facts_needs_review,
                EmailReview(email.tenant_id, email.email_id, "extractor_unavailable"),
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.IO_TIMEOUT,
                retry_policy=p.IO_RETRY,
            )
            return None


@workflow.defn(name="MailboxSync")
class MailboxSync:
    def __init__(self) -> None:
        self._changed = False

    @workflow.signal(name="changed")
    def changed(self, history_id: str) -> None:
        """A push said the mailbox moved to `history_id`. Only a hint to look again: what
        arrived is read from the provider, after our own saved cursor."""
        self._changed = True

    @workflow.run
    async def run(self, ref: MailSyncRef) -> MailSyncSummary:
        limit = ref.continue_after or p.MAIL_CONTINUE_AS_NEW_AFTER
        pages = started = 0
        cursor: str | None = None
        while True:
            self._changed = False  # anything that arrived before this pass, it will see
            more = True
            while more:
                page = await workflow.execute_activity_method(
                    MailActivities.mail_list_new,
                    ref,
                    task_queue=p.IO_QUEUE,
                    start_to_close_timeout=p.CONNECTOR_TIMEOUT,
                    retry_policy=p.CONNECTOR_RETRY,
                )
                pages += 1
                for message_id in page.message_ids:
                    await self._start(ref, message_id)
                started += len(page.message_ids)
                if page.cursor is not None:
                    cursor = page.cursor
                    await workflow.execute_activity_method(
                        MailActivities.mail_save_cursor,
                        MailCursor(ref, page.cursor),
                        task_queue=p.IO_QUEUE,
                        start_to_close_timeout=p.IO_TIMEOUT,
                        retry_policy=p.IO_RETRY,
                    )
                more = page.more and bool(page.message_ids)
                if started >= limit and (more or self._changed):
                    # A fresh history; the next run resumes from the saved cursor.
                    workflow.continue_as_new(ref)
            if not self._changed:
                return MailSyncSummary(pages, started, cursor)

    @staticmethod
    async def _start(ref: MailSyncRef, message_id: str) -> None:
        # Already running or done: another sync (or a replay after a crash) started it.
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await workflow.start_child_workflow(
                EmailIngest.run,
                EmailRef(ref.tenant_id, ref.connection_id, message_id),
                id=email_workflow_id(ref.tenant_id, ref.connection_id, message_id),
                task_queue=p.WF_QUEUE,
                parent_close_policy=ParentClosePolicy.ABANDON,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
            )


@workflow.defn(name="MailSubscriptionRenew")
class MailSubscriptionRenew:
    """Renew the watch of one mailbox (the daily schedule passes it) or of every mailbox
    of the tenant (no connection given). A watch that can't be renewed fails this run
    visibly; the next day's run tries again, well inside the 7 days a watch lives."""

    @workflow.run
    async def run(self, ref: MailRenewRef) -> list[RenewedSubscription]:
        if ref.connection_id is not None:
            ids = [ref.connection_id]
        else:
            ids = await workflow.execute_activity_method(
                MailActivities.list_mail_connections,
                TenantRef(ref.tenant_id),
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.IO_TIMEOUT,
                retry_policy=p.IO_RETRY,
            )
        renewed = []
        for connection_id in ids:
            renewed.append(
                await workflow.execute_activity_method(
                    MailActivities.mail_renew,
                    MailSyncRef(ref.tenant_id, connection_id),
                    task_queue=p.IO_QUEUE,
                    start_to_close_timeout=p.CONNECTOR_TIMEOUT,
                    retry_policy=p.CONNECTOR_RETRY,
                )
            )
        return renewed
