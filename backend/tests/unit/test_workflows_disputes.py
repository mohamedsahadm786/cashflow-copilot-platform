"""DisputeTriage and its start from EmailIngest (phase 3.6), on the time-skipping server with
fake activities: EmailIngest starts a triage only for a `dispute` email whose facts are
valid, with the id derived from the email; the triage opens → recommends → stops; an email
that opens no dispute stops after `open_dispute`; an agent that stays down ends in
`escalate_dispute` (a person decides); a second run of the same email starts no second
triage."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from temporalio.client import WorkflowExecutionStatus
from temporalio.testing import WorkflowEnvironment

from cashflow.disputes.triage import dispute_id_for
from cashflow.workflows import policies as p
from cashflow.workflows.disputes import DisputeTriage, dispute_workflow_id
from cashflow.workflows.mail import email_workflow_id
from cashflow.workflows.types import DisputeRecommended, EmailRef, TriageRef
from tests.unit.test_workflows_bank import TENANT
from tests.unit.test_workflows_mail import (
    CONNECTION,
    FakeClassifier,
    FakeExtractor,
    FakeMail,
    FakeTriage,
    _sync,
    workers,
)


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    async with await WorkflowEnvironment.start_time_skipping() as e:
        yield e


async def _done(env: WorkflowEnvironment, mail: FakeMail) -> None:
    for message_id in mail.mailbox:
        await env.client.get_workflow_handle(
            email_workflow_id(TENANT, CONNECTION, message_id)
        ).result()


async def test_only_a_dispute_with_valid_facts_starts_a_triage(env: WorkflowEnvironment) -> None:
    mail = FakeMail(messages=4, page=10)
    classifier, extractor, triage = FakeClassifier(mail), FakeExtractor(mail), FakeTriage(mail)
    classifier.classes = {
        "id-m0001": "dispute",  # valid facts → triage
        "id-m0002": "dispute",  # facts failed the grounding check → a person, no dispute
        "id-m0003": "remittance",  # valid, but not a dispute
        "id-m0004": "spam",
    }
    extractor.invalid = {"id-m0002"}
    async with workers(env, mail, classifier, extractor, triage):
        await _sync(env)
        await _done(env, mail)
        dispute_id = str(dispute_id_for(TENANT, "id-m0001"))
        handle = env.client.get_workflow_handle(
            dispute_workflow_id(TENANT, dispute_id), result_type=DisputeRecommended
        )
        result = await handle.result()
    assert result == DisputeRecommended(dispute_id, "recommended", "request_evidence", False)
    opened = [e for e in mail.log if e.startswith("open:")]
    assert opened == [f"open:id-m0001:{dispute_id}"]
    assert mail.log.index(f"recommend:{dispute_id}") > mail.log.index(opened[0])


async def _triage(env: WorkflowEnvironment, triage: FakeTriage, email_id: str) -> object:
    dispute_id = str(dispute_id_for(TENANT, email_id))
    async with workers(env, triage.mail, triage=triage):
        return await env.client.execute_workflow(
            DisputeTriage.run,
            TriageRef(TENANT, email_id, dispute_id),
            id=dispute_workflow_id(TENANT, dispute_id),
            task_queue=p.WF_QUEUE,
        )


async def test_no_dispute_opened_means_no_agent(env: WorkflowEnvironment) -> None:
    triage = FakeTriage(FakeMail(messages=0))
    triage.not_opened = {"e1"}
    assert await _triage(env, triage, "e1") is None
    assert not any(e.startswith(("recommend:", "escalate:")) for e in triage.mail.log)


async def test_an_agent_that_stays_down_escalates_to_a_person(env: WorkflowEnvironment) -> None:
    triage = FakeTriage(FakeMail(messages=0))
    triage.agent_down = True
    result = await _triage(env, triage, "e2")
    assert isinstance(result, DisputeRecommended) and result.action == "escalate"
    dispute_id = str(dispute_id_for(TENANT, "e2"))
    assert f"escalate:{dispute_id}" in triage.mail.log


async def test_a_second_run_of_the_email_starts_no_second_triage(env: WorkflowEnvironment) -> None:
    mail = FakeMail(messages=1, page=10)
    classifier = FakeClassifier(mail)
    classifier.classes = {"id-m0001": "dispute"}
    triage = FakeTriage(mail)
    async with workers(env, mail, classifier, triage=triage):
        await _sync(env)
        await _done(env, mail)
        dispute_id = str(dispute_id_for(TENANT, "id-m0001"))
        handle = env.client.get_workflow_handle(dispute_workflow_id(TENANT, dispute_id))
        await handle.result()
        # The same email ingested again (a re-sync from zero): the triage is not run again.
        await env.client.execute_workflow(
            "EmailIngest",
            EmailRef(TENANT, CONNECTION, "m0001"),
            id=f"{email_workflow_id(TENANT, CONNECTION, 'm0001')}-again",
            task_queue=p.WF_QUEUE,
        )
        assert (await handle.describe()).status is WorkflowExecutionStatus.COMPLETED
    assert sum(e.startswith("open:") for e in mail.log) == 1
    assert uuid.UUID(dispute_id)  # a real uuid, derived from the email
