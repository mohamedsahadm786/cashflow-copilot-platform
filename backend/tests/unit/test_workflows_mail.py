"""The mailbox workflows (phase 3.1a) on the time-skipping server with fake activities:
pages and children, children deduped, a push during a run, continue-as-new, the watch
renewal, the webhook's signal-with-start, and the schedules' values. 3.2: EmailIngest
classifies after the fetch (llm queue), skips a message too large to read, and sends the
email to a person when the classifier fails for good. 3.3: the extractor runs after the
classifier only for dispute / remittance / promise_to_pay / query (also when the class was
stored by an earlier run), never for spam or other, and an extractor that stays down sends
the classified email to a person. 3.6: a dispute with valid facts starts its DisputeTriage
child (tests/unit/test_workflows_disputes.py); here a fake triage keeps the children quiet."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from temporalio import activity
from temporalio.client import ScheduleOverlapPolicy
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.workflows import policies as p
from cashflow.workflows.disputes import DisputeTriage, dispute_workflow_id
from cashflow.workflows.mail import (
    DISPUTE_NAMESPACE,
    EmailIngest,
    MailboxSync,
    MailSubscriptionRenew,
    email_recheck_workflow_id,
    email_workflow_id,
    mailsync_workflow_id,
)
from cashflow.workflows.runner import TemporalMailSyncStarter
from cashflow.workflows.schedules import mail_renew_schedule, mail_sync_schedule
from cashflow.workflows.types import (
    ClassifiedEmail,
    DecisionReminder,
    DisputeOpened,
    DisputeRecommended,
    DisputeRef,
    DisputeState,
    EmailRef,
    EmailReview,
    EmailToClassify,
    EmbeddedDispute,
    ExtractedEmail,
    FetchedEmail,
    MailCursor,
    MailPage,
    MailRenewRef,
    MailSyncRef,
    MailSyncSummary,
    RenewedSubscription,
    SenderGate,
    TenantRef,
    TriageRef,
)
from tests.unit.test_workflows_bank import TENANT

CONNECTION = "0c0c0c0c-0000-4000-8000-000000000002"
REF = MailSyncRef(TENANT, CONNECTION)


class FakeMail:
    """The five mail activities by their real names, over an in-memory mailbox."""

    def __init__(self, messages: int, page: int = 3) -> None:
        self.mailbox = [f"m{i:04d}" for i in range(1, messages + 1)]
        self.page = page
        self.cursor = 0
        self.lists = 0
        self.fetched: list[str] = []
        self.renewed: list[str] = []
        self.on_list: Callable[[int], Any] | None = None  # runs inside the n-th list call
        self.too_large: set[str] = set()
        self.unverified: set[str] = set()  # email ids whose sender is not a known contact
        self.log: list[str] = []  # fetch / classify / review, in the order they ran

    @activity.defn(name="mail_list_new")
    async def mail_list_new(self, ref: MailSyncRef) -> MailPage:
        self.lists += 1
        if self.on_list is not None:
            await self.on_list(self.lists)
        ids = self.mailbox[self.cursor : self.cursor + self.page]
        end = self.cursor + len(ids)
        return MailPage(ids, str(end) if ids else None, end < len(self.mailbox))

    @activity.defn(name="mail_save_cursor")
    async def mail_save_cursor(self, cursor: MailCursor) -> bool:
        moved = int(cursor.history_id) > self.cursor
        self.cursor = max(self.cursor, int(cursor.history_id))  # forward only, like the real one
        return moved

    @activity.defn(name="fetch_email")
    async def fetch_email(self, ref: EmailRef) -> FetchedEmail:
        self.fetched.append(ref.message_id)
        self.log.append(f"fetch:{ref.message_id}")
        outcome = "too_large" if ref.message_id in self.too_large else "stored"
        return FetchedEmail(f"id-{ref.message_id}", outcome)

    @activity.defn(name="list_mail_connections")
    async def list_mail_connections(self, ref: TenantRef) -> list[str]:
        return ["c1", "c2"]

    @activity.defn(name="mail_renew")
    async def mail_renew(self, ref: MailSyncRef) -> RenewedSubscription:
        self.renewed.append(ref.connection_id)
        return RenewedSubscription(ref.connection_id, "2026-12-02T09:00:00+00:00")

    @activity.defn(name="email_needs_review")
    async def email_needs_review(self, review: EmailReview) -> bool:
        self.log.append(f"review:{review.email_id}:{review.reason}")
        return True

    @activity.defn(name="email_facts_needs_review")
    async def email_facts_needs_review(self, review: EmailReview) -> bool:
        self.log.append(f"facts-review:{review.email_id}:{review.reason}")
        return True

    @activity.defn(name="email_sender_gate")
    async def email_sender_gate(self, email: EmailToClassify) -> SenderGate:
        self.log.append(f"gate:{email.email_id}")
        if email.email_id in self.unverified:
            return SenderGate(email.email_id, "blocked", False)
        return SenderGate(email.email_id, "passed", True)

    def all(self) -> list[Callable[..., Any]]:
        return [
            self.mail_list_new,
            self.mail_save_cursor,
            self.fetch_email,
            self.list_mail_connections,
            self.mail_renew,
            self.email_needs_review,
            self.email_facts_needs_review,
            self.email_sender_gate,
        ]


class FakeClassifier:
    """`classify_email` by its real name, on the llm queue; `down` makes it fail for good."""

    def __init__(self, mail: FakeMail) -> None:
        self.mail, self.down = mail, False
        self.classes: dict[str, str] = {}  # email id → class (default: query)
        self.before: set[str] = set()  # classified by an earlier run: answers `unchanged`

    @activity.defn(name="classify_email")
    async def classify_email(self, email: EmailToClassify) -> ClassifiedEmail:
        if self.down:
            raise ApplicationError("every provider in the tier is failing", non_retryable=True)
        self.mail.log.append(f"classify:{email.email_id}")
        cls = self.classes.get(email.email_id, "query")
        outcome = "unchanged" if email.email_id in self.before else "classified"
        return ClassifiedEmail(email.email_id, outcome, cls, "en")


class FakeExtractor:
    """`extract_email_facts` by its real name, on the llm queue; `down` = fails for good;
    `invalid` = emails whose facts fail the grounding check."""

    def __init__(self, mail: FakeMail) -> None:
        self.mail, self.down = mail, False
        self.invalid: set[str] = set()

    @activity.defn(name="extract_email_facts")
    async def extract_email_facts(self, email: EmailToClassify) -> ExtractedEmail:
        if self.down:
            raise ApplicationError("every provider in the tier is failing", non_retryable=True)
        self.mail.log.append(f"extract:{email.email_id}")
        if email.email_id in self.invalid:
            return ExtractedEmail(email.email_id, "needs_review", False)
        return ExtractedEmail(email.email_id, "extracted", True)


class FakeTriage:
    """The triage's activities by their real names (3.6; 3.7 adds the decision wait: the
    fake dispute is already decided, `closed_no_action`, unless a test says otherwise)."""

    def __init__(self, mail: FakeMail) -> None:
        self.mail = mail
        self.not_opened: set[str] = set()  # email ids whose dispute can't be opened
        self.agent_down = False
        self.state = DisputeState("closed_no_action", waiting=False)

    @activity.defn(name="dispute_state")
    async def dispute_state(self, ref: DisputeRef) -> DisputeState:
        return self.state

    @activity.defn(name="remind_decision")
    async def remind_decision(self, reminder: DecisionReminder) -> bool:
        self.mail.log.append(f"remind:{reminder.subject_id}:{reminder.number}")
        return True

    @activity.defn(name="embed_dispute")
    async def embed_dispute(self, ref: DisputeRef) -> EmbeddedDispute:
        return EmbeddedDispute(ref.dispute_id, "embedded")

    @activity.defn(name="open_dispute")
    async def open_dispute(self, ref: TriageRef) -> DisputeOpened:
        self.mail.log.append(f"open:{ref.email_id}:{ref.dispute_id}")
        if ref.email_id in self.not_opened:
            return DisputeOpened(ref.dispute_id, "not_opened", "customer_unknown")
        return DisputeOpened(ref.dispute_id, "opened")

    @activity.defn(name="recommend_dispute")
    async def recommend_dispute(self, ref: DisputeRef) -> DisputeRecommended:
        if self.agent_down:
            raise ApplicationError("every provider in the tier is failing", non_retryable=True)
        self.mail.log.append(f"recommend:{ref.dispute_id}")
        return DisputeRecommended(ref.dispute_id, "recommended", "request_evidence", False)

    @activity.defn(name="escalate_dispute")
    async def escalate_dispute(self, ref: DisputeRef) -> DisputeRecommended:
        self.mail.log.append(f"escalate:{ref.dispute_id}")
        return DisputeRecommended(ref.dispute_id, "recommended", "escalate", True)


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    async with await WorkflowEnvironment.start_time_skipping() as e:
        yield e


@asynccontextmanager
async def workers(
    env: WorkflowEnvironment,
    mail: FakeMail,
    classifier: FakeClassifier | None = None,
    extractor: FakeExtractor | None = None,
    triage: FakeTriage | None = None,
) -> AsyncIterator[None]:
    classifier = classifier or FakeClassifier(mail)
    extractor = extractor or FakeExtractor(mail)
    triage = triage or FakeTriage(mail)
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.WF_QUEUE,
                workflows=[MailboxSync, EmailIngest, MailSubscriptionRenew, DisputeTriage],
            )
        )
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.IO_QUEUE,
                activities=[
                    *mail.all(),
                    triage.open_dispute,
                    triage.escalate_dispute,
                    triage.dispute_state,
                    triage.remind_decision,
                ],
            )
        )
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.LLM_QUEUE,
                activities=[
                    classifier.classify_email,
                    extractor.extract_email_facts,
                    triage.recommend_dispute,
                    triage.embed_dispute,
                ],
            )
        )
        yield


async def _sync(env: WorkflowEnvironment, workflow_id: str | None = None) -> Any:
    return await env.client.execute_workflow(
        MailboxSync.run,
        REF,
        id=workflow_id or mailsync_workflow_id(TENANT, CONNECTION),
        task_queue=p.WF_QUEUE,
    )


async def _children_done(env: WorkflowEnvironment, ids: list[str]) -> None:
    for message_id in ids:
        handle = env.client.get_workflow_handle(
            email_workflow_id(TENANT, CONNECTION, message_id), result_type=FetchedEmail
        )
        assert await handle.result() == FetchedEmail(f"id-{message_id}", "stored")


async def test_a_sync_pages_through_and_starts_one_ingest_per_message(
    env: WorkflowEnvironment,
) -> None:
    mail = FakeMail(messages=7, page=3)
    async with workers(env, mail):
        summary = await _sync(env)
        await _children_done(env, mail.mailbox)
    assert (summary.pages, summary.children_started, summary.cursor) == (3, 7, "7")
    assert mail.cursor == 7
    assert sorted(mail.fetched) == mail.mailbox


async def test_each_email_is_classified_after_its_fetch(env: WorkflowEnvironment) -> None:
    mail = FakeMail(messages=3, page=10)
    mail.too_large = {"m0002"}
    async with workers(env, mail):
        await _sync(env)
        for message_id in mail.mailbox:
            await env.client.get_workflow_handle(
                email_workflow_id(TENANT, CONNECTION, message_id)
            ).result()
    for message_id in ("m0001", "m0003"):
        fetched = mail.log.index(f"fetch:{message_id}")
        assert mail.log.index(f"classify:id-{message_id}") > fetched
    assert "classify:id-m0002" not in mail.log  # too large: no text, a person already has it
    assert not any(e.startswith("review:") for e in mail.log)


async def _ingest_all(env: WorkflowEnvironment, mail: FakeMail) -> None:
    await _sync(env)
    for message_id in mail.mailbox:
        await env.client.get_workflow_handle(
            email_workflow_id(TENANT, CONNECTION, message_id)
        ).result()


async def test_only_the_four_work_classes_are_extracted_after_the_classifier(
    env: WorkflowEnvironment,
) -> None:
    mail = FakeMail(messages=7, page=10)
    classifier = FakeClassifier(mail)
    classes = ["dispute", "remittance", "promise_to_pay", "query", "spam", "other"]
    classifier.classes = {f"id-m{i:04d}": c for i, c in enumerate(classes, start=1)}
    classifier.before = {"id-m0007"}  # classified (query) by a run that died before extracting
    async with workers(env, mail, classifier):
        await _ingest_all(env, mail)
    extracted = {e.removeprefix("extract:") for e in mail.log if e.startswith("extract:")}
    assert extracted == {"id-m0001", "id-m0002", "id-m0003", "id-m0004", "id-m0007"}
    for email_id in extracted:  # always after its own classification
        assert mail.log.index(f"extract:{email_id}") > mail.log.index(f"classify:{email_id}")
    assert not any("review:" in e for e in mail.log)


async def test_an_action_class_from_an_unknown_sender_stops_at_the_sender_gate(
    env: WorkflowEnvironment,
) -> None:
    """3.8: dispute / remittance / promise_to_pay go through the gate; an unknown sender
    stops there (no extraction, no triage: the activity left it for a person); a known
    sender goes on; query, spam and other never meet the gate."""
    mail = FakeMail(messages=6, page=10)
    classifier = FakeClassifier(mail)
    classes = ["dispute", "remittance", "promise_to_pay", "dispute", "query", "spam"]
    classifier.classes = {f"id-m{i:04d}": c for i, c in enumerate(classes, start=1)}
    mail.unverified = {"id-m0001", "id-m0002", "id-m0003", "id-m0005"}
    async with workers(env, mail, classifier):
        await _ingest_all(env, mail)
    gated = {e.removeprefix("gate:") for e in mail.log if e.startswith("gate:")}
    assert gated == {"id-m0001", "id-m0002", "id-m0003", "id-m0004"}
    extracted = {e.removeprefix("extract:") for e in mail.log if e.startswith("extract:")}
    assert extracted == {"id-m0004", "id-m0005"}  # the known disputer; the query (not gated)
    opened = [e for e in mail.log if e.startswith("open:")]
    assert len(opened) == 1 and opened[0].startswith("open:id-m0004:")
    for email_id in gated:
        assert mail.log.index(f"gate:{email_id}") > mail.log.index(f"classify:{email_id}")


async def test_a_released_email_runs_the_same_pipeline_from_the_gate(
    env: WorkflowEnvironment,
) -> None:
    """P2-18: a dispute held at the gate; the ERP adds its sender; `ErpSync` starts
    `EmailIngest` again under the recheck id. The fetch finds the stored row, the classifier
    answers `unchanged` (the stored class: no model call), the same gate passes now, and
    the extractor and the triage run as for a fresh email."""
    mail = FakeMail(messages=1, page=10)
    classifier = FakeClassifier(mail)
    classifier.classes = {"id-m0001": "dispute"}
    mail.unverified = {"id-m0001"}
    async with workers(env, mail, classifier):
        await _ingest_all(env, mail)
        assert [e for e in mail.log if e.startswith(("extract:", "open:"))] == []
        mail.unverified.clear()  # the ERP sync added the sender as a contact
        classifier.before = {"id-m0001"}  # classified by the first run
        mail.log.clear()
        await env.client.execute_workflow(
            EmailIngest.run,
            EmailRef(TENANT, CONNECTION, "m0001"),
            id=email_recheck_workflow_id(TENANT, CONNECTION, "m0001"),
            task_queue=p.WF_QUEUE,
        )
        dispute_id = uuid.uuid5(DISPUTE_NAMESPACE, f"{TENANT}:id-m0001")
        await env.client.get_workflow_handle(  # the abandoned triage child
            dispute_workflow_id(TENANT, str(dispute_id))
        ).result()
    steps = [e.split(":")[0] for e in mail.log]
    assert steps[:4] == ["fetch", "classify", "gate", "extract"]
    assert len([s for s in steps if s == "open"]) == 1


async def test_no_class_no_extraction(env: WorkflowEnvironment) -> None:
    """The classifier failed (no class): the email went to a person, nothing is extracted."""
    mail = FakeMail(messages=1, page=10)
    classifier = FakeClassifier(mail)
    classifier.down = True
    async with workers(env, mail, classifier):
        await _ingest_all(env, mail)
    assert not any(e.startswith("extract:") for e in mail.log)


async def test_an_extractor_that_stays_down_sends_the_email_to_a_person(
    env: WorkflowEnvironment,
) -> None:
    mail = FakeMail(messages=1, page=10)
    extractor = FakeExtractor(mail)
    extractor.down = True
    async with workers(env, mail, extractor=extractor):
        await _sync(env)
        result = await env.client.get_workflow_handle(
            email_workflow_id(TENANT, CONNECTION, "m0001"), result_type=FetchedEmail
        ).result()
    assert result == FetchedEmail("id-m0001", "stored")
    assert mail.log == [
        "fetch:m0001",
        "classify:id-m0001",
        "facts-review:id-m0001:extractor_unavailable",
    ]


async def test_a_classifier_that_stays_down_sends_the_email_to_a_person(
    env: WorkflowEnvironment,
) -> None:
    mail = FakeMail(messages=1, page=10)
    classifier = FakeClassifier(mail)
    classifier.down = True
    async with workers(env, mail, classifier):
        await _sync(env)
        result = await env.client.get_workflow_handle(
            email_workflow_id(TENANT, CONNECTION, "m0001"), result_type=FetchedEmail
        ).result()
    assert result == FetchedEmail("id-m0001", "stored")  # the ingest itself completes
    assert mail.log == ["fetch:m0001", "review:id-m0001:classifier_unavailable"]


async def test_children_are_deduped_when_two_syncs_list_the_same_mail(
    env: WorkflowEnvironment,
) -> None:
    mail = FakeMail(messages=4, page=10)
    async with workers(env, mail):
        await _sync(env)
        await _children_done(env, mail.mailbox)
        mail.cursor = 0  # a second sync (the schedule's) that saw the same page
        again = await _sync(env, f"{mailsync_workflow_id(TENANT, CONNECTION)}-scheduled")
    assert again.children_started == 4  # it tried...
    assert sorted(mail.fetched) == mail.mailbox  # ...but no message was fetched twice


async def test_a_push_during_the_run_makes_it_look_again(env: WorkflowEnvironment) -> None:
    mail = FakeMail(messages=3, page=10)
    workflow_id = mailsync_workflow_id(TENANT, CONNECTION)

    async def push_on_first_list(n: int) -> None:
        if n == 1:  # a new email arrives and its push lands while the first page is listed
            mail.mailbox.append("m9999")
            await env.client.get_workflow_handle(workflow_id).signal(MailboxSync.changed, "77")

    mail.on_list = push_on_first_list
    async with workers(env, mail):
        summary = await _sync(env)
        await _children_done(env, mail.mailbox)
    assert summary.children_started == 4 and summary.cursor == "4"
    assert mail.lists >= 2  # looked again after the signal
    assert sorted(mail.fetched) == mail.mailbox


async def test_it_continues_as_new_after_enough_children(env: WorkflowEnvironment) -> None:
    mail = FakeMail(messages=7, page=2)
    async with workers(env, mail):
        handle = await env.client.start_workflow(
            MailboxSync.run,
            MailSyncRef(TENANT, CONNECTION, continue_after=5),  # 500 in production
            id=mailsync_workflow_id(TENANT, CONNECTION),
            task_queue=p.WF_QUEUE,
        )
        last = await handle.result()  # follows the continued runs to the last one
        await _children_done(env, mail.mailbox)
    assert handle.result_run_id != handle.run_id  # the result came from a later run
    assert (last.children_started, last.cursor) == (1, "7")  # which did the rest
    assert sorted(mail.fetched) == mail.mailbox and mail.cursor == 7


async def test_the_webhook_starter_signals_with_start(env: WorkflowEnvironment) -> None:
    mail = FakeMail(messages=2, page=10)
    async with workers(env, mail):
        starter = TemporalMailSyncStarter(env.client)
        await starter.changed(uuid.UUID(TENANT), uuid.UUID(CONNECTION), "123")
        handle = env.client.get_workflow_handle(
            mailsync_workflow_id(TENANT, CONNECTION), result_type=MailSyncSummary
        )
        assert (await handle.result()).children_started == 2
        await _children_done(env, mail.mailbox)


async def test_the_renewal_renews_one_mailbox_or_all_of_them(env: WorkflowEnvironment) -> None:
    mail = FakeMail(messages=0)
    async with workers(env, mail):
        one = await env.client.execute_workflow(
            MailSubscriptionRenew.run,
            MailRenewRef(TENANT, "c9"),
            id=f"{TENANT}:mail-renew:c9",
            task_queue=p.WF_QUEUE,
        )
        every = await env.client.execute_workflow(
            MailSubscriptionRenew.run,
            MailRenewRef(TENANT),
            id=f"{TENANT}:mail-renew:all",
            task_queue=p.WF_QUEUE,
        )
    assert [r.connection_id for r in one] == ["c9"]
    assert [r.connection_id for r in every] == ["c1", "c2"]
    assert mail.renewed == ["c9", "c1", "c2"]


# ------------------------------------------------------------------ the schedules' values


def test_the_mail_sync_schedule() -> None:
    tenant, connection = uuid.UUID(TENANT), uuid.UUID(CONNECTION)
    schedule_id, schedule = mail_sync_schedule(tenant, connection)
    assert schedule_id == f"{TENANT}:sched:mail-sync:{CONNECTION}"
    assert [i.every for i in schedule.spec.intervals] == [timedelta(minutes=15)]
    assert schedule.spec.jitter == timedelta(seconds=60)
    assert schedule.policy.overlap is ScheduleOverlapPolicy.SKIP
    assert schedule.policy.catchup_window == timedelta(minutes=10)
    assert schedule.action.args == [REF]  # type: ignore[attr-defined]


def test_the_mail_renew_schedule() -> None:
    tenant, connection = uuid.UUID(TENANT), uuid.UUID(CONNECTION)
    schedule_id, schedule = mail_renew_schedule(tenant, connection)
    assert schedule_id == f"{TENANT}:sched:mail-renew:{CONNECTION}"
    assert [i.every for i in schedule.spec.intervals] == [timedelta(hours=24)]
    assert schedule.policy.overlap is ScheduleOverlapPolicy.SKIP
    assert schedule.action.args == [MailRenewRef(TENANT, CONNECTION)]  # type: ignore[attr-defined]


def test_the_approved_values() -> None:
    assert p.MAIL_PAGE_SIZE == 100
    assert p.MAIL_CONTINUE_AS_NEW_AFTER == 500
    assert p.MAIL_SYNC_EVERY.total_seconds() == 15 * 60
    assert p.MAIL_RENEW_EVERY.total_seconds() == 24 * 3600
