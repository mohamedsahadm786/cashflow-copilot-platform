"""Cash matching v1 without a database (BUILD_GUIDE 1.8 step 6): cleaning, subset-sum, R1-R6.

The worked example in most tests is the 7 Nov Al Noor-style bulk payment: one bank line,
two invoices, and a reference that is sometimes clean and sometimes not.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import itertools
import json
import sys
import uuid
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cashflow.config import REPO_ROOT
from cashflow.db.enums import InvoiceStatus
from cashflow.matching.clean import (
    CustomerNames,
    find_invoice_refs,
    find_payer,
    normalise_name,
    similarity,
)
from cashflow.matching.rules import InvoiceFacts, MatchFacts, NoMatch, Proposal, decide
from cashflow.matching.subset_sum import exact_combinations

PATTERN = r"INV-\d{4}-\d{4}"
AL_NOOR = uuid.UUID(int=8)
OASIS = uuid.UUID(int=9)
CUSTOMERS = [
    CustomerNames.of(AL_NOOR, "Al Noor Medical Supplies", []),
    CustomerNames.of(OASIS, "Oasis Building Materials", ["Oasis Bldg"]),
    CustomerNames.of(uuid.UUID(int=2), "Gulf Stars Trading Co.", ["Gulf Stars Trading"]),
    CustomerNames.of(uuid.UUID(int=3), "Al Rahma Foodstuff LLC", []),
]


def inv(
    number: str,
    amount: str,
    customer: uuid.UUID = AL_NOOR,
    *,
    issued: str = "2026-09-01",
    status: InvoiceStatus = InvoiceStatus.OPEN,
    currency: str = "AED",
) -> InvoiceFacts:
    is_open = status in {InvoiceStatus.OPEN, InvoiceStatus.PARTIALLY_PAID}
    return InvoiceFacts(
        id=uuid.uuid5(uuid.NAMESPACE_OID, number),
        number=number,
        customer_id=customer,
        currency=currency,
        issue_date=dt.date.fromisoformat(issued),
        open_amount=Decimal(amount) if is_open else Decimal(0),
        status=status,
    )


A = inv("INV-2026-0081", "36680.00")
B = inv("INV-2026-0082", "53270.00")


def facts(amount: str, *referenced: InvoiceFacts, **kw: Any) -> MatchFacts:
    return MatchFacts(
        amount=Decimal(amount),
        currency=kw.pop("currency", "AED"),
        tenant_currency="AED",
        fee_tolerance=Decimal(kw.pop("fee_tolerance", "0.00")),
        referenced=referenced,
        payer=kw.pop("payer", None),
        **kw,
    )


def allocations(d: Proposal | NoMatch) -> dict[str, Decimal]:
    assert isinstance(d, Proposal), d
    return {a.invoice.number: a.amount for a in d.allocations}


# ================================================================== 8.1 cleaning


@pytest.mark.parametrize(
    ("text", "numbers", "shorts"),
    [
        ("TT TRF - Al Noor - INV-2026-0077", ["INV-2026-0077"], []),
        ("ADHG PART PMT INV 2026 0073", ["INV-2026-0073"], []),
        ("inv20260042 thanks", ["INV-2026-0042"], []),
        ("inv/2026/0042", ["INV-2026-0042"], []),
        ("EMIRATES RETAIL HLDG INV-2026-0053/0054", ["INV-2026-0053", "INV-2026-0054"], []),
        ("PAYMENT FOR 2026-0042", ["INV-2026-0042"], []),
        ("OASIS BLDG MAT INV0094", [], ["0094"]),
        ("TT TRF INV-2026-0100 - INV-2026-0100", ["INV-2026-0100"], []),  # once
        (
            "BULK INV-2026-0044 INV-2026-0046 INV-2026-0048",
            ["INV-2026-0044", "INV-2026-0046", "INV-2026-0048"],
            [],
        ),
        ("INTNL TRF FROM TREASURY AE070330000110123456003", [], []),  # digits in an IBAN
        ("VALUE DATE 2026-11-04", [], []),  # a date is not an invoice
        ("INV-2026-00421", [], []),  # one digit too many
        (None, [], []),
    ],
)
def test_invoice_numbers_in_every_form(
    text: str | None, numbers: list[str], shorts: list[str]
) -> None:
    refs = find_invoice_refs(text, PATTERN)
    assert list(refs.numbers) == numbers
    assert list(refs.short_serials) == shorts


def test_another_pattern_shape_gets_exact_matches_only() -> None:
    refs = find_invoice_refs("PAID SO/24/117 AND SO 24 118", r"SO/\d{2}/\d{3}")
    assert refs.numbers == ("SO/24/117",)
    assert refs.short_serials == ()


def test_long_text_is_cut_before_the_tenant_regex_runs() -> None:
    assert find_invoice_refs("X" * 5000 + " INV-2026-0001", PATTERN).numbers == ()


@pytest.mark.parametrize(
    ("name", "normalised"),
    [
        ("Al Noor Medical Supplies L.L.C.", "al noor medical supplies"),
        ("Gulf Stars Trading Co.", "gulf stars"),
        ("Nova Logistics FZE", "nova logistics"),
        ("Smith & Sons Est.", "smith and sons"),
        ("LLC", "llc"),
    ],
)
def test_normalise_name(name: str, normalised: str) -> None:
    assert normalise_name(name) == normalised


@pytest.mark.parametrize(
    ("text", "exact"),
    [
        ("TT TRF - Al Noor Medical Supplies - INV-2026-0077", AL_NOOR),
        ("TT TRF - Gulf Stars Trading - INV-2026-0015", uuid.UUID(int=2)),
        ("ALRAHMA FOODSTUFF", uuid.UUID(int=3)),  # spacing doesn't matter
        ("BULK PYMT OASIS BLDG", OASIS),  # an alias
        ("OASIS BUILDING REMITTANCE", None),  # only a look-alike
        ("TRF FROM CUSTOMER", None),
    ],
)
def test_payer_found_in_the_reference(text: str, exact: uuid.UUID | None) -> None:
    assert find_payer(text, None, CUSTOMERS).exact == exact


def test_a_look_alike_is_a_candidate_never_the_payer() -> None:
    m = find_payer("OASIS BUILDING REMITTANCE", None, CUSTOMERS)
    assert m.exact is None
    assert m.candidates == (OASIS,)


def test_two_customers_named_means_no_payer() -> None:
    m = find_payer("AL NOOR MEDICAL SUPPLIES FOR OASIS BLDG", None, CUSTOMERS)
    assert m.exact is None
    assert set(m.candidates) == {AL_NOOR, OASIS}


def test_the_payer_field_counts_when_there_is_one() -> None:
    assert find_payer("INV-2026-0081", "AL NOOR MEDICAL SUPPLIES LLC", CUSTOMERS).exact == AL_NOOR


def test_similarity_is_pg_trgm() -> None:
    # The same values Postgres gives: SELECT similarity('word', 'two words') = 0.36363637
    assert similarity("word", "two words") == pytest.approx(4 / 11)
    assert similarity("abc", "abc") == 1.0
    assert similarity("", "abc") == 0.0


# ================================================================== subset-sum


def test_subset_sum_finds_the_one_pair() -> None:
    items = [("A", 100), ("B", 250), ("C", 150), ("D", 999)]
    assert exact_combinations(items, 250) == [("A", "C")]  # B alone is size 1: not R6


def test_subset_sum_stops_at_two() -> None:
    items = [(i, 10) for i in range(10)]  # C(10,2) = 45 pairs make 20
    assert len(exact_combinations(items, 20)) == 2


def test_subset_sum_respects_the_sizes() -> None:
    items = [(i, 1) for i in range(10)]
    assert exact_combinations(items, 6) == []  # 6 invoices: more than 5
    assert exact_combinations(items, 5, max_found=1) == [(0, 1, 2, 3, 4)]


def _brute(items: list[tuple[int, int]], target: int) -> set[frozenset[int]]:
    return {
        frozenset(k for k, _ in combo)
        for size in range(2, 6)
        for combo in itertools.combinations(items, size)
        if sum(a for _, a in combo) == target
    }


@settings(max_examples=300, deadline=None)
@given(
    amounts=st.lists(st.integers(min_value=1, max_value=60), min_size=0, max_size=12),
    target=st.integers(min_value=1, max_value=200),
)
def test_subset_sum_agrees_with_brute_force(amounts: list[int], target: int) -> None:
    items = list(enumerate(amounts))
    want = _brute(items, target)
    got = exact_combinations(items, target, max_found=len(want) + 1)
    assert {frozenset(g) for g in got} == want
    # every group really sums to the target, in the size range
    assert all(2 <= len(g) <= 5 and sum(amounts[k] for k in g) == target for g in got)


def test_subset_sum_on_30_invoices_is_fast() -> None:
    items = [(i, 1_000_00 + i * 37_11) for i in range(30)]  # no group hits the target
    assert exact_combinations(items, 1) == []
    assert len(exact_combinations(items, items[3][1] + items[17][1])) >= 1


# ================================================================== 8.2 the rules


def test_r1_number_amount_payer() -> None:
    d = decide(facts("36680.00", A, payer=AL_NOOR))
    assert isinstance(d, Proposal)
    assert (d.method, d.confidence) == ("rule:reference+amount+payer", Decimal("0.99"))
    assert allocations(d) == {"INV-2026-0081": Decimal("36680.00")}


def test_r2_number_amount_payer_unknown() -> None:
    d = decide(facts("36680.00", A))
    assert isinstance(d, Proposal)
    assert (d.method, d.confidence) == ("rule:reference+amount", Decimal("0.95"))


def test_r1_r2_refuse_a_payer_who_is_someone_else() -> None:
    d = decide(facts("36680.00", A, payer=OASIS, same_amount=(A,)))
    assert isinstance(d, NoMatch)
    assert "different customers" in d.reason
    assert d.candidates == (A,)


def test_r3_several_numbers_sum_exactly() -> None:
    d = decide(facts("89950.00", A, B))
    assert isinstance(d, Proposal)
    assert (d.method, d.confidence) == ("rule:multi_reference", Decimal("0.97"))
    assert allocations(d) == {A.number: Decimal("36680.00"), B.number: Decimal("53270.00")}


def test_r3_doesnt_fire_when_the_sum_is_short() -> None:
    d = decide(facts("80000.00", A, B))  # less than both: which one is short? a human says
    assert isinstance(d, NoMatch)
    assert {i.number for i in d.candidates} == {A.number, B.number}


def test_r4_partial_payment() -> None:
    big = inv("INV-2026-0073", "274400.00")
    d = decide(facts("200000.00", big))
    assert isinstance(d, Proposal)
    assert (d.method, d.confidence) == ("rule:reference_partial", Decimal("0.85"))
    assert allocations(d) == {"INV-2026-0073": Decimal("200000.00")}


def test_r5_payer_and_one_invoice_of_that_amount() -> None:
    d = decide(facts("36680.00", payer=AL_NOOR, payer_open=(A, B)))
    assert isinstance(d, Proposal)
    assert (d.method, d.confidence) == ("rule:payer+amount", Decimal("0.93"))
    assert allocations(d) == {"INV-2026-0081": Decimal("36680.00")}


def test_r5_two_invoices_of_that_amount_is_ambiguous() -> None:
    twin = inv("INV-2026-0083", "36680.00")
    d = decide(facts("36680.00", payer=AL_NOOR, payer_open=(A, twin)))
    assert isinstance(d, NoMatch)
    assert "Several" in d.reason
    assert {i.number for i in d.candidates} == {A.number, twin.number}


def test_r6_payer_and_one_group_that_sums() -> None:
    c = inv("INV-2026-0090", "10000.00")
    d = decide(facts("89950.00", payer=AL_NOOR, payer_open=(A, B, c)))
    assert isinstance(d, Proposal)
    assert (d.method, d.confidence) == ("rule:payer+subset_sum", Decimal("0.90"))
    assert set(allocations(d)) == {A.number, B.number}


def test_r6_two_groups_go_to_a_human() -> None:
    c, e = inv("INV-2026-0090", "30000.00"), inv("INV-2026-0091", "59950.00")
    d = decide(facts("89950.00", payer=AL_NOOR, payer_open=(A, B, c, e)))  # A+B or c+e
    assert isinstance(d, NoMatch)
    assert {i.number for i in d.candidates} == {A.number, B.number, c.number, e.number}


def test_r6_only_searches_the_oldest_30() -> None:
    old = [inv(f"INV-2025-{n:04d}", "1.00", issued="2025-01-01") for n in range(30)]
    late = (inv("INV-2026-0001", "500.00"), inv("INV-2026-0002", "500.00"))
    d = decide(facts("1000.00", payer=AL_NOOR, payer_open=(*old, *late)))
    assert isinstance(d, NoMatch)  # the pair that fits is invoice 31 and 32


def test_r5_r6_need_an_exact_payer() -> None:
    d = decide(facts("36680.00", payer_candidates=(AL_NOOR,), same_amount=(A,)))
    assert isinstance(d, NoMatch)
    assert d.candidates == (A,)


def test_overpayment_allocates_the_invoice_and_leaves_the_rest() -> None:
    d = decide(facts("45000.00", A))
    assert isinstance(d, Proposal)
    assert (d.method, d.confidence) == ("rule:reference_overpayment", Decimal("0.85"))
    assert allocations(d) == {A.number: Decimal("36680.00")}
    assert d.total < Decimal("45000.00")


def test_a_paid_invoice_is_never_allocated() -> None:
    paid = inv("INV-2026-0033", "149760.00", status=InvoiceStatus.PAID)
    open_ = inv("INV-2026-0039", "108000.00")
    d = decide(facts("257760.00", paid, open_))
    assert allocations(d) == {"INV-2026-0039": Decimal("108000.00")}
    assert "INV-2026-0033 already paid" in d.reason

    only_paid = decide(facts("149760.00", paid))
    assert isinstance(only_paid, NoMatch)
    assert "double payment" in only_paid.reason


def test_fee_tolerance_lets_a_short_payment_match() -> None:
    d = decide(facts("36655.00", A, payer=AL_NOOR, fee_tolerance="25.00"))
    assert isinstance(d, Proposal)
    assert d.method == "rule:reference+amount+payer"
    assert allocations(d) == {A.number: Decimal("36655.00")}  # never more than was paid
    assert "within the bank-fee tolerance" in d.reason
    # 30 short with a 25 tolerance is a partial payment, not a match
    short = decide(facts("36650.00", A, payer=AL_NOOR, fee_tolerance="25.00"))
    assert isinstance(short, Proposal)
    assert short.method == "rule:reference_partial"


def test_fee_on_several_invoices_comes_off_the_last() -> None:
    d = decide(facts("89940.00", A, B, fee_tolerance="25.00"))
    assert allocations(d) == {A.number: Decimal("36680.00"), B.number: Decimal("53260.00")}


def test_another_currency_goes_to_a_human() -> None:
    d = decide(facts("36680.00", A, currency="USD", payer=AL_NOOR))
    assert isinstance(d, NoMatch)
    assert "USD" in d.reason


def test_an_unknown_number_blocks_r5() -> None:
    unknown = ("INV-2026-9999",)
    d = decide(facts("36680.00", payer=AL_NOOR, payer_open=(A,), unresolved_refs=unknown))
    assert isinstance(d, NoMatch)
    assert "INV-2026-9999" in d.reason


def test_nothing_at_all() -> None:
    d = decide(facts("95000.00"))
    assert isinstance(d, NoMatch)
    assert d.candidates == ()


# ------------------------------------------------------------------ the safety properties

money = st.integers(min_value=1, max_value=10**8).map(lambda c: Decimal(c) / 100)


@settings(max_examples=400, deadline=None)
@given(
    amount=money,
    opens=st.lists(money, min_size=0, max_size=6),
    named=st.integers(min_value=0, max_value=6),
    payer_known=st.booleans(),
)
def test_no_rule_ever_over_allocates(
    amount: Decimal, opens: list[Decimal], named: int, payer_known: bool
) -> None:
    invoices = [inv(f"INV-2026-{n:04d}", f"{a}") for n, a in enumerate(opens, start=1)]
    d = decide(
        facts(
            f"{amount}",
            *invoices[:named],
            payer=AL_NOOR if payer_known else None,
            payer_open=tuple(invoices) if payer_known else (),
        )
    )
    if isinstance(d, Proposal):
        assert d.total <= amount  # invariant 1
        assert all(0 < a.amount <= a.invoice.open_amount for a in d.allocations)  # invariant 2
        assert len({a.invoice.id for a in d.allocations}) == len(d.allocations)


# ================================================================== the eval does not regress


def _load_eval() -> Any:
    spec = importlib.util.spec_from_file_location("cash_eval", REPO_ROOT / "evals/cash/run.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while being built
    spec.loader.exec_module(module)
    return module


def test_cash_eval_equals_its_baseline() -> None:
    """The rules are deterministic: the eval must score exactly the committed baseline. A
    change that moves a number goes through the gate (`make eval`, 2.6), which says whether
    it is a regression (fails) or an improvement (re-baseline with `make eval w=1`)."""
    run = _load_eval()
    now = run.summary(run.evaluate())
    base = json.loads((REPO_ROOT / "evals/baselines/cash.json").read_text(encoding="utf-8"))
    assert now == base["details"]
    assert now["wrong_proposals"] == [], now["wrong_proposals"]


def test_lower_bound() -> None:
    run = _load_eval()
    assert run.lower_bound_95(12, 12) == pytest.approx(0.7791, abs=1e-4)
    assert run.lower_bound_95(299, 299) == pytest.approx(0.99, abs=1e-3)  # the ~300 rule
    assert run.lower_bound_95(0, 10) == 0.0
    # 9/10: the exact Clopper-Pearson one-sided 95% bound is 0.6058
    assert run.lower_bound_95(9, 10) == pytest.approx(0.6058, abs=1e-4)
