"""Demo 4 finding 2 (2 Dec 2026): an MCP answer about a collection case names the last step
and the next action, never a bare date.

In the walkthrough `customer_overview` said "next action 2026-11-30" for Al Noor's
INV-2026-0076; Claude then claimed "the final notice is late" although it had been sent on
15 Nov and the next move (30 Nov, +45 days) was the call task. Values: due 16 Oct 2026, the
default cadence (friendly +1, firm +15, final +30, call +45).
"""

from __future__ import annotations

import datetime as dt

from cashflow.collections.cadence import Cadence
from cashflow.db.enums import (
    CollectionDraftStatus,
    CollectionOutcome,
    CollectionPause,
    CollectionStatus,
)
from cashflow.db.models.collections import CollectionCase
from cashflow.mcp.queries import McpCaseLine, case_line, case_summary, describe_case

DUE = dt.date(2026, 10, 16)
TODAY = dt.date(2026, 12, 2)
D = CollectionDraftStatus
SENT_15_NOV = dt.datetime(2026, 11, 15, 6, 0, tzinfo=dt.UTC)  # 10:00 in Dubai


def case(**kw: object) -> CollectionCase:
    base: dict[str, object] = {
        "status": CollectionStatus.ACTIVE,
        "step": None,
        "paused_reason": None,
        "next_action_on": None,
        "last_sent_at": None,
        "outcome": None,
    }
    return CollectionCase(**(base | kw))


def test_the_walkthrough_case_final_notice_sent_next_is_the_call() -> None:
    c = case(step=3, last_sent_at=SENT_15_NOV, next_action_on=dt.date(2026, 11, 30))
    last, action, stop = describe_case(c, {1: D.SENT, 2: D.SENT, 3: D.SENT}, DUE, Cadence(), TODAY)
    assert last is not None
    assert (last.number, last.name, last.status, last.sent_on) == (
        3,
        "final_notice",
        "sent",
        dt.date(2026, 11, 15),
    )
    assert (action.kind, action.on) == ("call_customer", dt.date(2026, 11, 30))
    assert "call the customer" in action.label
    assert stop is None
    text = case_summary(case_line(c, {3: D.SENT}, DUE, Cadence(), TODAY))
    assert "last step 3 (final_notice) sent on 2026-11-15" in text
    assert "next action call_customer on 2026-11-30" in text


def test_waiting_for_a_person_says_approve_not_a_date() -> None:
    c = case(status=CollectionStatus.WAITING_APPROVAL, step=2)
    last, action, _ = describe_case(c, {2: D.REJECTED, 3: D.PENDING}, DUE, Cadence(), TODAY)
    assert last is not None and last.status == "rejected" and last.sent_on is None
    assert (action.kind, action.on) == ("approve_step_3", None)
    assert "final_notice" in action.label and "nothing is sent" in action.label


def test_an_approved_draft_is_the_send_and_a_coming_step_is_named() -> None:
    approved = case(step=1, last_sent_at=SENT_15_NOV)
    _, action, _ = describe_case(approved, {1: D.SENT, 2: D.APPROVED}, DUE, Cadence(), TODAY)
    assert (action.kind, action.on) == ("send_step_2", TODAY)

    # Friendly sent on day +1; the firm step is due on day +15 (31 Oct).
    early = case(step=1, last_sent_at=dt.datetime(2026, 10, 17, 6, tzinfo=dt.UTC),
                 next_action_on=dt.date(2026, 10, 31))  # fmt: skip
    _, action, _ = describe_case(early, {1: D.SENT}, DUE, Cadence(), dt.date(2026, 10, 20))
    assert (action.kind, action.on) == ("send_step_2", dt.date(2026, 10, 31))
    assert "firm" in action.label and "a person approves it" in action.label


def test_a_skipped_step_and_no_step_yet() -> None:
    last, action, _ = describe_case(case(step=2), {}, DUE, Cadence(), TODAY)
    assert last is not None and last.status == "skipped"
    none_yet, action, _ = describe_case(case(), {}, DUE, Cadence(), dt.date(2026, 10, 10))
    assert none_yet is None
    assert (action.kind, action.on) == ("send_step_1", dt.date(2026, 10, 17))


def test_paused_says_why_and_resume() -> None:
    c = case(
        status=CollectionStatus.PAUSED,
        step=1,
        paused_reason=CollectionPause.PROMISE_TO_PAY,
        next_action_on=dt.date(2026, 12, 10),
    )
    _, action, stop = describe_case(c, {1: D.SENT}, DUE, Cadence(), TODAY)
    assert (action.kind, action.on, stop) == ("resume", dt.date(2026, 12, 10), None)
    assert "a promise to pay" in action.label


def test_a_stopped_case_gives_the_stop_reason_and_no_next_action() -> None:
    call = case(status=CollectionStatus.STOPPED, step=4, outcome=CollectionOutcome.CALL_CUSTOMER)
    last, action, stop = describe_case(call, {3: D.SENT}, DUE, Cadence(), TODAY)
    assert last is not None and (last.name, last.status) == ("call", "call_task_opened")
    assert (action.kind, action.on, stop) == ("none", None, "call_customer")
    assert "call the customer" in action.label

    person = case(
        status=CollectionStatus.STOPPED, step=1, outcome=CollectionOutcome.STOPPED_BY_PERSON
    )
    _, action, stop = describe_case(person, {1: D.SENT}, DUE, Cadence(), TODAY)
    assert (action.kind, stop) == ("none", "stopped_by_person")
    assert "a person stopped" in action.label


def test_the_output_schema_has_the_explicit_fields_and_no_bare_date() -> None:
    fields = McpCaseLine.model_json_schema()["properties"]
    assert {"last_step", "next_action", "stop_reason"} <= set(fields)
    assert "next_action_on" not in fields and "step" not in fields
