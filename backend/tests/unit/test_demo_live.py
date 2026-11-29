"""Phase 3.10 (Demo 3 tooling) without a database: the demo contact's address rules and
masking, the send-only mailbox rule, the replay-only prep, the agents worker's embedding
switch and the cost report's table. (The trace from a Gmail push to the AI worker is in
`test_tracing.py`, which owns the process's tracer provider.)"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from pathlib import Path

import pytest

from cashflow.db.enums import LlmMode
from cashflow.demo.contact import MASTER_DATA, ContactError, clean_address, customer_name
from cashflow.demo.contact import mask_address as mask
from cashflow.demo.cost import CostLine, CostReport, render
from cashflow.demo.live import DEMO_CUSTOMER, DEMO_INVOICES, replay_settings
from cashflow.mail.sender import normalise_address
from cashflow.sync.connections import receives_mail
from cashflow.workflows.agents_worker import embedder_for
from tests.conftest import make_settings

CORPUS_INVOICES = Path(__file__).resolve().parents[3] / "corpus" / "odoo_seeds" / "invoices.json"


# ------------------------------------------------------------------ the demo contact
@pytest.mark.parametrize(
    ("address", "masked"),
    [
        ("sam.demo@example.com", "s***@example.com"),
        ("  Sam.Demo@EXAMPLE.com ", "s***@example.com"),
        ("a@b.co", "a***@b.co"),
        ("not-an-address", "***"),
    ],
)
def test_an_address_is_shown_masked_only(address: str, masked: str) -> None:
    assert mask(address) == masked


def test_the_demo_address_is_normalised_as_the_sender_gate_normalises() -> None:
    raw = "  Presenter.Demo@Example.ORG "
    assert clean_address(raw) == normalise_address(raw) == "presenter.demo@example.org"


@pytest.mark.parametrize(
    "bad", [None, "", "   ", "no-at-sign", "two@@example.org", "a b@example.org", "a@nodot"]
)
def test_a_missing_or_malformed_demo_address_is_refused(bad: str | None) -> None:
    with pytest.raises(ContactError) as caught:
        clean_address(bad)
    if bad and "@" in bad:
        assert bad.strip().lower() not in str(caught.value)  # the refusal is masked too


def test_the_customer_code_is_looked_up_in_the_master_data_never_changed() -> None:
    before = MASTER_DATA.read_bytes()
    assert customer_name("alnoormedical") == DEMO_CUSTOMER == "Al Noor Medical Supplies"
    assert customer_name(" AlNoorMedical ") == DEMO_CUSTOMER
    with pytest.raises(ContactError, match="known: "):
        customer_name("nosuchcustomer")
    assert MASTER_DATA.read_bytes() == before


def test_the_demo_invoices_are_open_al_noor_invoices_in_the_corpus() -> None:
    """The three Demo 3 emails name these (docs/demo/DEMO_M3.md); `make demo-live` checks
    them in the database too."""
    rows = {r["invoice_number"]: r for r in json.loads(CORPUS_INVOICES.read_text("utf-8"))}
    for number in DEMO_INVOICES:
        assert rows[number]["customer_name"] == DEMO_CUSTOMER
        assert rows[number]["paid_date"] is None
    lines = {
        (line["description"], line["unit_price_aed"])
        for line in rows["INV-2026-0080"]["line_items"]
    }
    assert lines == {("Cotton Wool Roll 500g (20-carton)", 165.0)}  # email 1's product


# ------------------------------------------------------------------ the send-only mailbox
@pytest.mark.parametrize(
    ("config", "receives"),
    [
        ({"url": "fake://corpus", "mailbox": "ar@x.example"}, True),
        ({"inbound": True}, True),
        ({"inbound": False}, False),
        ({"inbound": "false"}, True),  # only the JSON value false makes it send-only
    ],
)
def test_only_an_explicit_inbound_false_makes_a_mailbox_send_only(
    config: dict[str, object], receives: bool
) -> None:
    assert receives_mail(config) is receives


# ------------------------------------------------------------------ the prep and the workers
def test_the_prep_never_calls_a_model_whatever_the_environment_says() -> None:
    live = make_settings(llm_mode=LlmMode.LIVE)
    assert replay_settings(live).llm_mode is LlmMode.REPLAY
    assert live.llm_mode is LlmMode.LIVE  # the original is left alone


def test_the_agents_worker_can_run_live_without_the_local_embedding_model() -> None:
    assert embedder_for(make_settings(llm_mode=LlmMode.REPLAY)) is None
    assert embedder_for(make_settings(llm_mode=LlmMode.LIVE, local_embeddings=False)) is None
    assert embedder_for(make_settings(llm_mode=LlmMode.LIVE)) is not None  # lazy: nothing loaded
    assert make_settings().local_embeddings is True  # the default is unchanged


def test_the_demo_sender_address_is_a_secret_setting() -> None:
    s = make_settings(demo_sender_email="presenter.demo@example.org")
    assert "presenter.demo" not in repr(s)
    assert s.demo_sender_email is not None
    assert s.demo_sender_email.get_secret_value() == "presenter.demo@example.org"


# ------------------------------------------------------------------ the cost report
def test_the_cost_report_lists_each_call_and_the_total() -> None:
    def line(prompt: str, cost: str, workflow: str, mode: str = "live") -> CostLine:
        return CostLine(
            "09:15:02", "classify", "claude-haiku-5-5", prompt, 900, 40, 1800, 0,
            Decimal(cost), mode, "ok", workflow,
        )  # fmt: skip

    report = CostReport(
        uuid.UUID(int=1),
        "D-2026-0001",
        [
            line("classify_email@v1", "0.000300", "email"),
            line("extract_email_facts@v1", "0.000200", "email"),
            line("dispute_agent@v1", "0.012000", "dispute"),
        ],
    )
    out = render(report)
    assert report.total == Decimal("0.012500")
    assert "-> dispute D-2026-0001" in out and "dispute_agent@v1" in out
    assert out.splitlines()[-1] == "total: 3 call(s), 3 live, cost USD 0.012500"
    empty = render(CostReport(uuid.UUID(int=2), None, []))
    assert "(no dispute)" in empty and "no model calls" in empty
