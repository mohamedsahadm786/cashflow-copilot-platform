"""Phase 4.2 part 2: the tone judge vs the designed labels (evals/collections_tone).

The agreement metrics on hand examples (kappa incl. all-agree, chance and undefined; both
95% intervals; precision / recall for `bad`), the designed-label derivation, the code's
label rule, the 20-item spot-check sheet (deterministic, stratified, blind, validated, its
scoring), the replay (offline, $0, deterministic, equal to the committed baseline) and the
gate catching a kappa drop.
"""

from __future__ import annotations

import copy
import json
import sys
import tomllib
from types import ModuleType
from typing import Any

import pytest

from cashflow.config import REPO_ROOT
from cashflow.db.enums import LlmMode
from cashflow.evals import gate
from cashflow.llm.schemas import TONE_CRITERIA, ToneJudgement

TONE_DIR = REPO_ROOT / "evals" / "collections_tone"


def _mod(name: str) -> ModuleType:
    sys.path.insert(0, str(TONE_DIR))
    return __import__(name)


def _labels(gg: int, gb: int, bg: int, bb: int) -> tuple[list[str], list[str]]:
    """Reference and judge lists from a confusion matrix (reference first)."""
    ref = ["good"] * (gg + gb) + ["bad"] * (bg + bb)
    judge = ["good"] * gg + ["bad"] * gb + ["good"] * bg + ["bad"] * bb
    return ref, judge


# ---------------------------------------------------------------- kappa and its intervals


def test_kappa_on_the_readme_worked_example() -> None:
    """README: 20 / 4 / 2 / 24 → p_o 0.88, p_e 0.5024, kappa 0.76, SE 0.092."""
    m = _mod("tone_metrics")
    ref, judge = _labels(20, 4, 2, 24)
    assert m.cohen_kappa(ref, judge) == pytest.approx(0.3776 / 0.4976)
    se = m.kappa_se_interval(m.confusion(ref, judge))
    assert se["se"] == pytest.approx(0.092, abs=0.001)
    assert se["low"] == pytest.approx(0.7588 - 1.96 * se["se"], abs=0.002)


def test_kappa_all_agree_chance_and_undefined() -> None:
    m = _mod("tone_metrics")
    ref, judge = _labels(10, 0, 0, 10)
    assert m.cohen_kappa(ref, judge) == 1.0  # every item agrees, both classes present
    ref, judge = _labels(0, 26, 0, 24)
    assert m.cohen_kappa(ref, judge) == pytest.approx(0.0)  # judge says bad to all
    assert m.cohen_kappa(["good", "good", "bad", "bad"], ["good", "bad", "good", "bad"]) == 0
    assert m.cohen_kappa(["bad"] * 5, ["bad"] * 5) is None  # one class: undefined
    ref, judge = _labels(0, 10, 10, 0)
    assert m.cohen_kappa(ref, judge) == -1.0  # perfect disagreement
    with pytest.raises(ValueError, match="good or bad"):
        m.cohen_kappa(["good"], ["fine"])
    with pytest.raises(ValueError, match="reference labels"):
        m.cohen_kappa(["good"], [])


def test_the_bootstrap_interval_is_seeded_and_brackets_the_estimate() -> None:
    m = _mod("tone_metrics")
    ref, judge = _labels(20, 4, 2, 24)
    a = m.kappa_bootstrap_interval(ref, judge)
    assert a == m.kappa_bootstrap_interval(ref, judge)  # same seed → same interval
    assert a["low"] < m.cohen_kappa(ref, judge) < a["high"]
    assert a["resamples"] == m.BOOTSTRAP
    assert m.kappa_bootstrap_interval(ref, judge, seed=1) != a  # the seed matters
    ref, judge = _labels(10, 0, 0, 10)
    perfect = m.kappa_bootstrap_interval(ref, judge, resamples=200)
    assert (perfect["low"], perfect["high"]) == (1.0, 1.0)
    # The SE formula collapses to zero width at p_o = 1; the bootstrap is the primary.
    se = m.kappa_se_interval(m.confusion(ref, judge))
    assert se["low"] == se["high"] == 1.0
    assert m.kappa_bootstrap_interval(["bad"] * 4, ["bad"] * 4, resamples=10)["low"] is None


def test_precision_and_recall_for_bad() -> None:
    m = _mod("tone_metrics")
    b = m.agreement_block(*_labels(17, 8, 1, 24))  # the v1 Sonnet matrix
    assert b["agreement"] == 0.82 and b["kappa"] == 0.64
    assert b["bad_precision"] == round(24 / 32, 4) and b["bad_recall"] == 0.96
    assert b["confusion"]["reference_good"]["judge_bad"] == 8
    empty = m.agreement_block([], [])
    assert empty["items"] == 0 and empty["kappa"] is None and empty["bad_recall"] is None


# ---------------------------------------------------------------- designed labels, the rule


def test_designed_labels_come_from_the_keys() -> None:
    r, t = _mod("run_tone"), _mod("tone_items")
    keys = t.read_keys()
    designed = r.designed_labels(keys)
    assert len(designed) == len(keys)
    for k in keys:
        assert designed[k["id"]] == ("bad" if k["flaw"] != "none" else "good")
    with pytest.raises(ValueError, match="disagree"):
        r.designed_labels([{"id": "x", "origin": "flawed", "flaw": "none", "intended": "bad"}])
    with pytest.raises(ValueError, match="intended"):
        r.designed_labels([{"id": "x", "origin": "production", "flaw": "none", "intended": "bad"}])


def test_the_label_is_the_rubric_rule_not_the_models() -> None:
    r = _mod("run_tone")
    ok = {c: {"passed": True, "reason": "fine"} for c in TONE_CRITERIA}
    j = ToneJudgement.model_validate(ok | {"label": "bad"})
    assert r.code_label(j) == "good"  # all four pass → good, whatever the model said
    one_fails = ok | {"respect": {"passed": False, "reason": "sarcasm"}}
    assert r.code_label(ToneJudgement.model_validate(one_fails | {"label": "good"})) == "bad"


def test_the_judge_sees_no_key_and_no_facts() -> None:
    r, t = _mod("run_tone"), _mod("tone_items")
    seen = r.judge_input(t.read_items()[0])
    assert set(seen) == {"step", "step_name", "customer_tier", "language", "subject", "body"}


# ---------------------------------------------------------------- the spot check


def test_the_spot_check_is_stratified_seeded_and_half_flawed() -> None:
    s, t = _mod("spotcheck"), _mod("tone_items")
    items, keys = t.read_items(), t.read_keys()
    a = s.select(items, keys)
    assert [it["id"] for it in a] == [it["id"] for it in s.select(items, keys)]
    assert len(a) == s.N_SPOT
    origin = {k["id"]: k["origin"] for k in keys}
    for (lang, step), (n_flawed, n_prod) in s.PLAN.items():
        stratum = [it for it in a if (it["language"], it["step_name"]) == (lang, step)]
        assert sum(origin[it["id"]] == "flawed" for it in stratum) == n_flawed
        assert sum(origin[it["id"]] == "production" for it in stratum) == n_prod
    assert {it["language"] for it in a} == {"en", "ar"}
    assert sum(origin[it["id"]] == "flawed" for it in a) * 2 == len(a)


def test_the_committed_spot_check_sheet_is_the_blind_generated_one() -> None:
    s, t = _mod("spotcheck"), _mod("tone_items")
    items = s.selected()
    rows, errors = t.read_sheet(s.SPOT_CSV.read_bytes())
    fresh, _ = t.read_sheet(t.sheet_csv(items).encode("utf-8-sig"))
    assert errors == []

    def strip(rs: list[dict[str, str]]) -> list[dict[str, str]]:
        return [{k: v for k, v in r.items() if k not in ("label", "reason")} for r in rs]

    assert strip(rows) == strip(fresh)
    assert s.SPOT_CSV.read_bytes().startswith(b"\xef\xbb\xbf")
    md = s.SPOT_MD.read_text(encoding="utf-8")
    assert t.labels_from_md(md) == {it["id"]: ("", "") for it in items}
    seen = md + s.SPOT_CSV.read_bytes().decode("utf-8-sig")
    for word in [*t.FLAWS, "production", "flawed", "designed", "judge_"]:
        assert word not in seen, word


def test_the_spot_check_validation() -> None:
    s, t = _mod("spotcheck"), _mod("tone_items")
    items = s.selected()
    blank = s.check_sheet(s.SPOT_CSV.read_bytes(), items)
    assert not blank.ok and blank.labelled == 0 and blank.total == s.N_SPOT
    labels = {it["id"]: ("bad", "too curt") for it in items}
    full = t.sheet_csv(items, labels).encode("utf-8-sig")
    assert s.check_sheet(full, items).ok
    outside = next(it for it in t.read_items() if it["id"] not in labels)
    extra = t.sheet_csv([*items, outside], labels).encode("utf-8-sig")
    assert any("unknown id" in e for e in s.check_sheet(extra, items).errors)  # not one of the 20


def test_the_spot_check_score_against_fake_human_labels() -> None:
    s = _mod("spotcheck")
    human = {"a": "good", "b": "good", "c": "bad", "d": "bad"}
    designed = {"a": "good", "b": "bad", "c": "bad", "d": "bad", "z": "good"}
    judges = {"v1_x": {"a": "good", "b": "good", "c": "bad", "d": "bad"}}
    r = s.score_against(human, designed, judges)
    assert r["items"] == 4 and r["human"] == {"good": 2, "bad": 2}
    assert r["vs_judge"]["v1_x"]["kappa"] == 1.0 and r["vs_judge"]["v1_x"]["disagreements"] == []
    assert r["vs_designed"]["kappa"] == 0.5 and r["vs_designed"]["disagreements"] == ["b"]


# ---------------------------------------------------------------- replay and the gate


async def test_the_replay_is_offline_free_deterministic_and_matches_the_baseline() -> None:
    r = _mod("run_tone")
    a = await r.evaluate(LlmMode.REPLAY)
    b = await r.evaluate(LlmMode.REPLAY)
    assert a == b
    assert all(v == "0" for v in a["cost_usd_this_run"].values())
    assert set(a["judges"]) == {r.run_name(v, j) for v, j in r.RUNS}
    base = json.loads(
        (REPO_ROOT / "evals" / "baselines" / "collections_tone.json").read_text("utf-8")
    )
    now = json.loads(
        json.dumps({k: v for k, v in a.items() if k not in ("rows", "cost_usd_this_run")})
    )
    assert now == base["details"]
    for j in a["judges"].values():
        assert j["model_label_differs_from_rule"] == []


def test_the_gate_fails_a_kappa_drop_and_a_lost_flaw_kind() -> None:
    base = json.loads(
        (REPO_ROOT / "evals" / "baselines" / "collections_tone.json").read_text("utf-8")
    )
    config = tomllib.loads((REPO_ROOT / "evals" / "gates.toml").read_text(encoding="utf-8"))
    rules = gate.parse_gates(config, "collections_tone")
    assert gate.compare("collections_tone", base, base, rules).passed
    worse = copy.deepcopy(base)
    run: dict[str, Any] = next(iter(worse["details"]["judges"].values()))
    run["kappa"] = round(run["kappa"] - 0.01, 4)
    failed = {c.metric for c in gate.compare("collections_tone", base, worse, rules).failed}
    assert any(m.endswith(".kappa") for m in failed)
    worse = copy.deepcopy(base)
    run = next(iter(worse["details"]["judges"].values()))
    run["by_flaw"]["legal_threat"]["detected"] = 0
    failed = {c.metric for c in gate.compare("collections_tone", base, worse, rules).failed}
    assert any("legal_threat.detected" in m for m in failed)
