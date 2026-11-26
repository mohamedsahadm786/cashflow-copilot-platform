"""Phase 2.6: the eval gate (rules, comparison, waivers, report), the golden-set format, and
the committed config against the committed baselines."""

from __future__ import annotations

import json
import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cashflow.config import REPO_ROOT
from cashflow.db.enums import LlmTask
from cashflow.evals import gate, golden, markdown, report
from cashflow.evals.gate import Gate, Rule, Verdict, Waiver
from cashflow.llm.catalog import load_catalog
from cashflow.llm.types import Usage

EVALS = REPO_ROOT / "evals"
SUITES = ("cash", "cash_ai", "cash_calibration")


# ------------------------------------------------------------------ the rules


@pytest.mark.parametrize(
    ("rule", "base", "now", "verdict"),
    [
        (Rule.ZERO, 0, 0, Verdict.SAME),
        (Rule.ZERO, 1, 0, Verdict.IMPROVED),
        (Rule.ZERO, 0, 1, Verdict.FAILED),
        (Rule.NO_DROP, 0.8788, 0.8788, Verdict.SAME),
        (Rule.NO_DROP, 0.8788, 0.9091, Verdict.IMPROVED),
        (Rule.NO_DROP, 0.8788, 0.8485, Verdict.FAILED),  # one line fewer: any drop fails
        (Rule.NO_DROP, 1.0, None, Verdict.FAILED),  # precision undefined: nothing auto-applied
        (Rule.NO_DROP, None, 0.879, Verdict.IMPROVED),  # AUROC newly measurable
        (Rule.NO_DROP, None, None, Verdict.SAME),
        (Rule.NO_RISE, 1, 0, Verdict.IMPROVED),
        (Rule.NO_RISE, 1, 2, Verdict.FAILED),
        (Rule.EQUAL, None, None, Verdict.SAME),
        (Rule.EQUAL, None, 0.9, Verdict.FAILED),  # auto_apply_from opening = a change on purpose
        (Rule.EQUAL, "match_ambiguous@v2", "match_ambiguous@v3", Verdict.FAILED),
    ],
)
def test_each_rule(rule: Rule, base: Any, now: Any, verdict: Verdict) -> None:
    assert gate.judge(rule, base, now)[0] is verdict


@pytest.mark.parametrize(
    ("base", "now", "verdict"),
    [
        ("0.002573", "0.002573", Verdict.SAME),
        ("0.002573", "0.002830", Verdict.SAME),  # +10.0%: allowed
        ("0.002573", "0.002831", Verdict.FAILED),  # +10.03%
        ("0.002573", "0.001000", Verdict.IMPROVED),
        ("0", "0.000001", Verdict.FAILED),  # a suite that made no LLM call now does
    ],
)
def test_cost_may_rise_up_to_ten_percent(base: str, now: str, verdict: Verdict) -> None:
    assert gate.judge(Rule.MAX_RISE_PCT, base, now, Decimal(10))[0] is verdict


# ------------------------------------------------------------------ the comparison


def _suite(**details: Any) -> dict[str, Any]:
    return {"suite": "s", "cases": {"total": 10}, "llm": {"calls": 0}, "details": details}


def test_a_regression_fails_and_says_why() -> None:
    base = _suite(found=3, wrong=0, outcome_by_line={"a#1": "found", "a#2": "found"})
    now = _suite(found=2, wrong=1, outcome_by_line={"a#1": "found", "a#2": "wrong"})
    rules = [Gate("details.wrong", Rule.ZERO), Gate("details.found", Rule.NO_DROP)]
    result = gate.compare("s", base, now, rules)
    assert not result.passed
    assert {(c.metric, c.why) for c in result.failed} == {
        ("details.wrong", "must be 0"),
        ("details.found", "dropped"),
    }
    # The case that changed is named: where error analysis starts.
    assert [(c.path, c.baseline, c.now) for c in result.cases_changed] == [
        ("details.outcome_by_line.a#2", "found", "wrong")
    ]


def test_the_first_matching_rule_decides_so_exceptions_go_first() -> None:
    base = _suite(models={"ablation": {"wrong": 8}, "sonnet": {"wrong": 0}})
    now = _suite(models={"ablation": {"wrong": 7}, "sonnet": {"wrong": 0}})
    rules = [
        Gate("details.models.ablation.wrong", Rule.NO_RISE),
        Gate("details.models.*.wrong", Rule.ZERO),
    ]
    result = gate.compare("s", base, now, rules)
    assert result.passed
    assert {c.metric: c.verdict for c in result.checks} == {
        "details.models.ablation.wrong": Verdict.IMPROVED,
        "details.models.sonnet.wrong": Verdict.SAME,
    }


def test_a_rule_that_matches_nothing_fails() -> None:
    result = gate.compare(
        "s", _suite(found=3), _suite(found=3), [Gate("details.fuond", Rule.NO_DROP)]
    )
    assert [c.why for c in result.failed] == ["rule matches nothing"]


def test_a_gated_metric_that_disappears_fails() -> None:
    result = gate.compare(
        "s", _suite(found=3, missed=1), _suite(found=3), [Gate("details.*", Rule.NO_DROP)]
    )
    assert [(c.metric, c.why) for c in result.failed] == [
        ("details.missed", "gated metric disappeared")
    ]


def test_a_waiver_needs_its_suite_and_shows_its_reason() -> None:
    base, now = _suite(missed=1), _suite(missed=2)
    rules = [Gate("details.missed", Rule.NO_RISE)]
    other = Waiver("other_suite", "details.missed", "not this suite")
    assert not gate.compare("s", base, now, rules, [other]).passed
    mine = Waiver("s", "details.mis*", "Haiku: 1 more missed line for 80% less cost")
    result = gate.compare("s", base, now, rules, [other, mine])
    assert result.passed
    [check] = result.checks
    assert check.verdict is Verdict.WAIVED and "80% less cost" in check.why


def test_a_new_suite_has_nothing_to_regress_from() -> None:
    result = gate.compare("s", None, _suite(found=1), [Gate("details.found", Rule.NO_DROP)])
    assert result.passed and result.new_suite


def test_ungated_numbers_are_reported_not_failed() -> None:
    result = gate.compare(
        "s",
        _suite(found=3, ece=0.25),
        _suite(found=3, ece=0.2),
        [Gate("details.found", Rule.NO_DROP)],
    )
    assert result.passed
    assert [c.path for c in result.ungated_changed] == ["details.ece"]


def test_bad_config_is_refused() -> None:
    with pytest.raises(ValueError, match="only max_rise_pct takes a limit"):
        gate.parse_gates({"s": {"rules": {"x": ["no_drop", 5]}}}, "s")
    with pytest.raises(ValueError, match=r"no \[s\.rules\]"):
        gate.parse_gates({}, "s")
    with pytest.raises(ValueError, match="needs a reason"):
        gate.parse_waivers({"waiver": [{"suite": "s", "metric": "x", "reason": " "}]})


# ------------------------------------------------------------------ the report


def test_percentile_is_nearest_rank() -> None:
    values = [2310, 2456, 1800, 2900, 2100]
    assert report.percentile(values, 50) == 2310
    assert report.percentile(values, 95) == 2900
    assert report.percentile([], 50) is None


def test_live_cost_prices_recorded_tokens_and_refuses_unknown_models() -> None:
    catalog = load_catalog()
    spec = next(iter(catalog.models.values()))
    usage = Usage(input_tokens=1000, output_tokens=100, cache_write_tokens=2000)

    class Call:
        model = spec.model
        task = LlmTask.REASON

        def __init__(self) -> None:
            self.usage = usage

    assert report.live_cost([Call()], catalog) == spec.cost(usage)  # type: ignore[list-item]
    Call.model = "gpt-0"
    with pytest.raises(ValueError, match="not in the price table"):
        report.live_cost([Call()], catalog)  # type: ignore[list-item]
    # 3.4: an embedding runs on the local model: $0, whatever its model id.
    Call.model, Call.task = catalog.embedding.model, LlmTask.EMBED
    assert report.live_cost([Call()], catalog) == 0  # type: ignore[list-item]


def test_flatten_counts_lists_and_keeps_paths() -> None:
    assert report.flatten({"a": {"0.85": {"recall": 0.9}}, "wrong": [], "w2": ["x#1"]}) == {
        "a.0.85.recall": 0.9,
        "wrong": 0,
        "w2": 1,
    }


def test_the_markdown_names_the_failure_and_the_stale_baseline() -> None:
    base, now = _suite(found=3), _suite(found=2)
    now["llm"] = base["llm"] = {
        "calls": 2,
        "cost_usd_live": "0.01",
        "cost_per_case_usd": "0.001",
        "latency_ms": {"p50": None, "p95": None, "recorded": 0},
    }
    result = gate.compare("s", base, now, [Gate("details.found", Rule.NO_DROP)])
    text = markdown.render({"s": now}, {"s": result}, "origin/main", stale=["t"])
    assert text.startswith("# Eval gate: ❌ FAIL")
    assert "| ❌ | `details.found` | no_drop | 3 | 2 | dropped |" in text
    assert "not recorded" in text  # never an invented latency
    assert "`evals/baselines/t.json`" in text


# ------------------------------------------------------------------ the golden-set format


def test_a_golden_file_loads_and_counts_sources(tmp_path: Path) -> None:
    path = tmp_path / "set.jsonl"
    rows = [
        {"id": "d-1", "input": {"q": "x"}, "expected": "a", "source": "corpus", "added_in": "3.2"},
        {"id": "d-2", "input": {}, "expected": None, "source": "synthetic", "added_in": "3.2"},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n\n", encoding="utf-8")
    cases = golden.load(path)
    assert [c.id for c in cases] == ["d-1", "d-2"]
    assert golden.counts(cases) == {"corpus": 1, "synthetic": 1, "production": 0}


def test_every_bad_golden_line_is_named(tmp_path: Path) -> None:
    good = {"id": "d-1", "input": {}, "expected": 1, "source": "corpus", "added_in": "3.2"}
    path = tmp_path / "set.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps(good),
                json.dumps(good),  # duplicate id
                json.dumps(good | {"id": "d-3", "source": "made_up"}),
                "{not json",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as caught:
        golden.load(path)
    message = str(caught.value)
    assert "set.jsonl:2: duplicate id d-1" in message
    assert "set.jsonl:3:" in message and "set.jsonl:4:" in message


def test_every_committed_golden_file_is_valid() -> None:
    for path in EVALS.rglob("*.jsonl"):
        golden.load(path)


# ------------------------------------------------------------------ the committed config


@pytest.mark.parametrize("suite", SUITES)
def test_every_rule_in_gates_toml_matches_the_committed_baseline(suite: str) -> None:
    """A typo'd rule would switch a check off; comparing a baseline with itself finds it."""
    config = tomllib.loads((EVALS / "gates.toml").read_text(encoding="utf-8"))
    baseline = json.loads((EVALS / "baselines" / f"{suite}.json").read_text(encoding="utf-8"))
    result = gate.compare(suite, baseline, baseline, gate.parse_gates(config, suite))
    assert result.passed, [c.metric for c in result.failed]
    assert {c.verdict for c in result.checks} == {Verdict.SAME}


def test_no_waiver_is_committed_without_a_reason() -> None:
    waivers = gate.parse_waivers(tomllib.loads((EVALS / "waivers.toml").read_text("utf-8")))
    assert all(w.reason for w in waivers)


def test_a_suite_that_crashes_fails_with_its_reason() -> None:
    """The usual LLM regression: a prompt edited but not re-recorded."""
    why = "FixtureMissing: no recording for match_ambiguous@v2 (key 3f2a91c0b7aa…)"
    result = gate.crashed("cash_ai", why)
    assert not result.passed
    text = markdown.render({}, {"cash_ai": result}, "origin/main", stale=[])
    assert "| `cash_ai` | — | ❌ crashed |" in text
    assert why in text
