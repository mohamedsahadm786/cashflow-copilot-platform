"""Phase 2.4b: isotonic calibration, ECE, AUROC, the Clopper-Pearson bound, the auto-apply
gate, and the synthetic calibration set and its recorded eval."""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib.util
import json
import sys
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cashflow.config import REPO_ROOT
from cashflow.db.enums import InvoiceStatus, LlmMode
from cashflow.matching import calibration
from cashflow.matching.calibration import (
    Calibration,
    IsotonicMap,
    auroc,
    auto_apply_allowed,
    ece,
    fit_isotonic,
    lower_bound_95,
    needed_for,
    reliability,
)
from cashflow.matching.rules import Allocation, InvoiceFacts, NoMatch, Proposal, decide

# ------------------------------------------------------------------ isotonic (PAV)


def test_pav_pools_a_violation_into_its_mean() -> None:
    # 0.6: 1 of 1 right; 0.8: 0 of 1 right -> a dip: pooled to 0.5 from 0.6 on.
    m = fit_isotonic([(0.6, 1), (0.8, 0), (0.9, 1), (0.9, 1)])
    assert m.starts == (0.6, 0.9)
    assert m.values == (0.5, 1.0)
    assert m(0.1) == 0.5  # below the first start: the first (most cautious) value
    assert m(0.85) == 0.5
    assert m(0.95) == 1.0


def test_pav_keeps_already_increasing_data() -> None:
    m = fit_isotonic([(0.5, 0), (0.7, 0), (0.7, 1), (0.9, 1)])
    assert m.values == (0.0, 0.5, 1.0)


def test_pav_merges_backwards_more_than_one_block() -> None:
    # 1, 1, then a run of zeros at a higher score pulls everything into one block.
    m = fit_isotonic([(0.1, 1), (0.2, 1), (0.3, 0), (0.3, 0), (0.3, 0), (0.3, 0)])
    assert m.starts == (0.1,)
    assert m.values == pytest.approx((2 / 6,))


def test_pav_refuses_nothing() -> None:
    with pytest.raises(ValueError, match="nothing"):
        fit_isotonic([])


points = st.lists(
    st.tuples(st.sampled_from([i / 20 for i in range(21)]), st.integers(0, 1)),
    min_size=1,
    max_size=60,
)


@given(points)
def test_pav_never_goes_down_and_keeps_the_mean(data: list[tuple[float, int]]) -> None:
    m = fit_isotonic(data)
    assert list(m.values) == sorted(m.values)
    assert all(0 <= v <= 1 for v in m.values)
    fitted = [m(s) for s, _ in data]
    # Least squares under a monotone constraint keeps the overall share of right answers.
    assert sum(fitted) == pytest.approx(sum(y for _, y in data))


# ------------------------------------------------------------------ ECE, reliability, AUROC


def test_ece_known_value() -> None:
    # Bin 0.9-1.0: 4 answers at 0.95, 2 right (0.5) -> gap 0.45, weight 4/5.
    # Bin 0.5-0.6: 1 answer at 0.5, wrong -> gap 0.5, weight 1/5.
    probs = [0.95, 0.95, 0.95, 0.95, 0.5]
    labels = [1, 1, 0, 0, 0]
    assert ece(probs, labels) == pytest.approx(0.8 * 0.45 + 0.2 * 0.5)
    assert ece([], []) == 0.0


def test_reliability_puts_one_in_the_last_bin_and_skips_empty_bins() -> None:
    bins = reliability([1.0, 0.05], [1, 0])
    assert [(b.low, b.high, b.count) for b in bins] == [(0.0, 0.1, 1), (0.9, 1.0, 1)]


def test_a_perfectly_calibrated_score_has_zero_ece() -> None:
    assert ece([0.5, 0.5, 1.0], [1, 0, 1]) == pytest.approx(0.0)


def test_auroc() -> None:
    assert auroc([0.9, 0.8, 0.3], [1, 1, 0]) == 1.0
    assert auroc([0.85, 0.85], [1, 0]) == 0.5  # 2.4a: the trap at a right answer's 0.85
    assert auroc([0.2, 0.9], [1, 0]) == 0.0
    assert auroc([0.9, 0.8], [1, 1]) is None


# ------------------------------------------------------------------ Clopper-Pearson


def test_clopper_pearson_known_values() -> None:
    assert lower_bound_95(12, 12) == pytest.approx(0.7791, abs=1e-4)
    assert lower_bound_95(299, 299) == pytest.approx(0.99, abs=1e-4)
    assert lower_bound_95(298, 298) < 0.99 <= lower_bound_95(299, 299)
    assert lower_bound_95(9, 10) == pytest.approx(0.6058, abs=1e-4)
    assert lower_bound_95(0, 10) == 0.0
    assert lower_bound_95(0, 0) == 0.0
    assert needed_for(0.99) == 299
    assert needed_for(0.95) == 59


def test_120_test_lines_can_never_prove_099() -> None:
    """The arithmetic behind option A (21 Nov 2026): even 120 out of 120 right proves 0.975."""
    assert lower_bound_95(120, 120) == pytest.approx(0.9753, abs=1e-4)


# ------------------------------------------------------------------ the gate


INV = InvoiceFacts(
    uuid.uuid4(),
    "INV-2026-0042",
    uuid.uuid4(),
    "AED",
    dt.date(2026, 9, 1),
    Decimal("78500.00"),
    InvoiceStatus.OPEN,
)
METHOD = "ai:match_ambiguous@v2"


def _proposal(confidence: str, model: str | None = "model-x") -> Proposal:
    return Proposal(
        Decimal(confidence), METHOD, (Allocation(INV, Decimal("78500.00")),), "test", model
    )


@pytest.fixture
def calibrations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(calibration, "CALIBRATIONS", tmp_path)
    calibration.load.cache_clear()
    yield tmp_path
    calibration.load.cache_clear()


def _write(evidence: str, auto_from: float | None, model: str = "model-x") -> None:
    cal = Calibration(METHOD, model, evidence, IsotonicMap((0.5, 0.9), (0.4, 0.995)), auto_from)
    calibration.file_for(METHOD, model).write_text(json.dumps(cal.to_json({})))


def test_gate_closed_without_a_model_or_a_file(calibrations: Path) -> None:
    assert not auto_apply_allowed(_proposal("0.99", model=None), Decimal("0.98"))
    assert not auto_apply_allowed(_proposal("0.99"), Decimal("0.98"))


def test_gate_closed_when_no_threshold_was_proved(calibrations: Path) -> None:
    _write("real", None)
    assert not auto_apply_allowed(_proposal("0.99"), Decimal("0.98"))


def test_gate_closed_on_synthetic_evidence_even_with_a_threshold(calibrations: Path) -> None:
    _write("synthetic", 0.99)
    assert not auto_apply_allowed(_proposal("0.99"), Decimal("0.98"))


def test_gate_open_only_above_both_thresholds_on_real_evidence(calibrations: Path) -> None:
    _write("real", 0.99)
    assert auto_apply_allowed(_proposal("0.95"), Decimal("0.98"))  # calibrated 0.995
    assert not auto_apply_allowed(_proposal("0.80"), Decimal("0.98"))  # calibrated 0.4
    assert not auto_apply_allowed(_proposal("0.95"), Decimal("0.999"))  # the tenant is stricter


def test_gate_closed_for_another_model_of_the_same_prompt(calibrations: Path) -> None:
    _write("real", 0.99, model="model-x")
    assert not auto_apply_allowed(_proposal("0.95", model="model-y"), Decimal("0.98"))


def test_a_file_for_another_method_is_refused(calibrations: Path) -> None:
    cal = Calibration("ai:other@v1", "model-x", "real", IsotonicMap((0.5,), (1.0,)), 0.99)
    calibration.file_for(METHOD, "model-x").write_text(json.dumps(cal.to_json({})))
    with pytest.raises(ValueError, match="is for"):
        calibration.load(METHOD, "model-x")


def test_the_committed_maps_never_open_the_gate() -> None:
    """2.4b's maps are measured on synthetic lines: review-only, whatever the score."""
    calibration.load.cache_clear()
    files = sorted(calibration.CALIBRATIONS.glob("*.json"))
    assert files, "2.4b writes one map per model"
    for path in files:
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw["evidence"] == "synthetic"
        assert raw["auto_apply_from"] is None
        assert not auto_apply_allowed(_proposal("1.0", model=raw["model"]), Decimal("0"))


# ------------------------------------------------------------------ the calibration set


def _load(name: str, path: Path) -> Any:
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CALIBRATE = REPO_ROOT / "evals" / "cash" / "calibrate.py"


def test_every_synthetic_line_is_labelled_and_undecided_by_the_rules() -> None:
    cal = _load("cash_calibrate", CALIBRATE)
    lines = cal.load_lines()
    assert len(lines) == 300
    assert all(ln["synthetic"] for ln in lines)
    book = cal.rules_eval.Book.load()
    for ln in lines:
        facts = book.facts(Decimal(ln["amount"]), "AED", ln["reference_text"], ln["payer_name"])
        assert isinstance(decide(facts), NoMatch), ln["id"]
        for number, amount in ln["expect"].items():  # the truth only pays open invoices
            inv = book.invoices[number]
            assert inv.is_open and Decimal(amount) <= inv.open_amount, ln["id"]


def test_the_split_is_60_40_within_every_pattern_and_fixed() -> None:
    cal = _load("cash_calibrate", CALIBRATE)
    lines = cal.load_lines()
    fit, test = cal.split(lines)
    assert (len(fit), len(test)) == (180, 120)
    assert not fit & test
    assert (fit, test) == cal.split(lines)
    for pattern in {ln["pattern"] for ln in lines}:
        ids = {ln["id"] for ln in lines if ln["pattern"] == pattern}
        assert ids & test and ids & fit, pattern


def test_the_recorded_calibration_replays_and_matches_its_baseline() -> None:
    """Both models' 300 answers, replayed from the committed recordings ($0, offline). A
    change to the prompt, the candidates or the checks that changes an answer fails here:
    re-record on purpose (`calibrate.py --mode record`, then `--write`)."""
    cal = _load("cash_calibrate", CALIBRATE)
    report, costs = asyncio.run(cal.evaluate(LlmMode.REPLAY, list(cal.MODELS)))
    assert costs == {}
    committed = json.loads(
        (REPO_ROOT / "evals" / "baselines" / "cash_calibration.json").read_text()
    )
    assert report == committed["details"]
    for run in report["models"].values():
        assert run["auto_apply_from"] is None  # review-only: the 2.4b verdict
        assert run["right_in_a_row_needed"] == 299


def test_pav_never_splits_equal_scores() -> None:
    """Found by the property test: a merge followed by a tie used to start a new block."""
    m = fit_isotonic([(0.0, 1), (0.05, 0), (0.05, 1)])
    assert m.starts == (0.0,)
    assert m.values == pytest.approx((2 / 3,))
