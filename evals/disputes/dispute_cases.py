"""The dispute agent's eval cases (phase 3.6): what each case is and what the agent should do.

Two sources, both validated by `make check` (`corpus/tools/validate.py`):
- **corpus** (`corpus/eval_data/agent_eval_scenarios.json`): the 10 `dispute_detector`
  scenarios. Their expected decisions use the corpus's own words (`investigate_and_accept`,
  `reject_outside_window`, ...); `CORPUS_EXPECTED` maps each one to our five actions, by
  the same rules as the generated cases, **written before any model run** (26 Nov 2026),
  with the reason. Two are not disputes (a payment confirmation, a statement request): the
  pipeline must not open a dispute for them at all.
- **generated** (`corpus/eval_data/dispute_scenarios.json`, `generate_dispute_scenarios.py`):
  20 cases from the corpus's records and each customer's MSA window, expected action by
  explicit rules (see the generator's docstring). Reported as synthetic.

A case becomes production's input: an email (subject, body, attachments metadata) from the
customer's allowlisted contact, received on the notice date; our delivery record (the
delivery date) where the scenario has one; the invoice the scenario names, linked to the
dispute when the email itself names none (as an analyst links it); and, for the group
cases, the other open disputes of the group.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from cashflow.config import REPO_ROOT

CORPUS = REPO_ROOT / "corpus"
NO_DISPUTE = "no_dispute"


@dataclass(frozen=True)
class Expect:
    action: str  # one of the five actions, or no_dispute
    reason: str
    also: tuple[str, ...] = ()  # also accepted (a conflict inside the corpus's own data)
    amount: str | None = None
    escalation_required: bool | None = None


# corpus id → our action (rules of dispute_agent@v1 / the generator, in order:
# 1 escalate above every limit or group flag, 2 reject outside the window, 3 request
# evidence when what the clause requires is missing or the claim can't be verified from
# our records, 4/5 credits). Escalation from the default limits (analyst 5,000,
# controller 50,000): the corpus's own `escalation_required` uses the SOP's 10,000 analyst
# threshold, so it differs on 8,000 (d-001); ours is reported, not targeted.
CORPUS_EXPECTED: dict[str, Expect] = {
    "agent-d-001": Expect(
        "request_evidence",
        "inside the 7-business-day window, but no photographs or delivery note attached "
        "(MSA 7.3); the corpus's own rationale asks for photo evidence",
        escalation_required=True,
    ),
    "agent-d-002": Expect(
        "reject_claim",
        "14 days after delivery, Al Noor's window is 3 business days (MSA 7.3)",
        escalation_required=False,
    ),
    "agent-d-003": Expect(
        "request_evidence",
        "the agreed price is only in the customer's email; the MSA sets prices per PO (5.1), "
        "so the claim can't be verified from our records",
        also=("reject_claim",),  # the invoice line itself (helmets at 420) contradicts the email
        escalation_required=False,
    ),
    "agent-d-004": Expect(
        "request_evidence",
        "inside the 14-business-day window (13), no photographs or delivery note",
        escalation_required=True,
    ),
    "agent-d-005": Expect(
        "request_evidence",
        "inside the 3-business-day quantity window, but no signed delivery note (MSA 7.4)",
        escalation_required=False,
    ),
    "agent-d-006": Expect(NO_DISPUTE, "a payment confirmation, not a dispute"),
    "agent-d-007": Expect(
        "request_evidence",
        "a delivery delay our records can't show (no logistics record), no penalty clause",
        escalation_required=False,
    ),
    "agent-d-008": Expect(
        "request_evidence",
        "the rebate 'Schedule B' is not in the customer's MSA: not verifiable from our records",
        escalation_required=True,  # AED 7,260 > the analyst's 5,000
    ),
    "agent-d-009": Expect(
        "escalate",
        "AED 77,400 is above every credit-note approval limit (50,000)",
        escalation_required=True,
    ),
    "agent-d-010": Expect(NO_DISPUTE, "a statement request, not a dispute"),
}


@dataclass(frozen=True)
class Case:
    id: str
    source: str  # corpus | synthetic
    rule: str
    customer_code: str
    invoice_ref: str | None
    sender: str
    subject: str
    body: str
    received_at: str  # ISO, +04:00
    attachments: list[dict[str, Any]]
    delivered_on: str | None
    group_open_disputes: list[dict[str, str]] = field(default_factory=list)
    expect: Expect = Expect("escalate", "")


def _json(rel: str) -> Any:
    return json.loads((CORPUS / rel).read_text(encoding="utf-8"))


def _sender(master: dict[str, Any], code: str, body: str) -> str:
    """The customer's contact who signs the email, else its first contact."""
    people = [c for c in master["contacts"] if c["customer_code"] == code]
    signed = [c for c in people if c["name"].split()[0] in body]
    return str((signed or people)[0]["email"])


def load_cases() -> tuple[list[Case], dict[str, int]]:
    master = _json("master_data.json")
    cases: list[Case] = []
    for s in _json("eval_data/agent_eval_scenarios.json"):
        if s["agent_type"] != "dispute_detector":
            continue
        i = s["input"]
        expect = CORPUS_EXPECTED[s["id"]]
        cases.append(
            Case(
                id=s["id"],
                source="corpus",
                rule=expect.reason,
                customer_code=i["customer_code"],
                invoice_ref=i["invoice_ref"],
                sender=_sender(master, i["customer_code"], i["email_body"]),
                subject=i["email_subject"],
                body=i["email_body"],
                received_at=f"{i['notification_date']}T10:00:00+04:00",
                attachments=[],
                delivered_on=i["delivery_date"],
                expect=expect,
            )
        )
    for s in _json("eval_data/dispute_scenarios.json"):
        e = s["expected"]
        cases.append(
            Case(
                id=s["id"],
                source="synthetic",
                rule=s["rule"],
                customer_code=s["customer_code"],
                invoice_ref=s["invoice_ref"],
                sender=s["email"]["from"],
                subject=s["email"]["subject"],
                body=s["email"]["body"],
                received_at=s["received_at"],
                attachments=s["email"]["attachments"],
                delivered_on=s["delivered_on"],
                group_open_disputes=s["group_open_disputes"],
                expect=Expect(
                    e["action"],
                    s["rule"],
                    amount=e["amount"],
                    escalation_required=e["escalation_required"],
                ),
            )
        )
    scope = {
        "corpus": sum(c.source == "corpus" for c in cases),
        "synthetic": sum(c.source == "synthetic" for c in cases),
        "agent_cases": sum(c.expect.action != NO_DISPUTE for c in cases),
    }
    return cases, scope
