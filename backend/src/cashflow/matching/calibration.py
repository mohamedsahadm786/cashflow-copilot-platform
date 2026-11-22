"""Calibrating the AI matcher's confidence, and the gate on auto-applying it (BLUEPRINT 8.4;
phase 2.4b, agreed with the user 20-21 Nov 2026).

A model's stated confidence is a claim, not a probability: in 2.4a a wrong answer said 0.85,
like a right one. Calibration maps the claim to "how often answers like this were right",
measured on labelled lines. Pure functions, no dependencies (no scikit-learn, no SciPy):

    fit_isotonic([(0.85, 1), (0.85, 0), (0.95, 1)])  -> IsotonicMap (pool adjacent violators)
    ece(probabilities, labels)                       -> expected calibration error, 10 bins
    auroc(scores, labels)                            -> does the score rank right above wrong?
    lower_bound_95(correct, total)                   -> exact one-sided Clopper-Pearson bound

**The gate** (`auto_apply_allowed`): an AI proposal may be auto-applied only when a
calibration file exists for exactly its prompt version and model, that file names an
`auto_apply_from` (some threshold proved precision >= 0.99 by the lower bound, on held-out
lines), the evidence is **real** labelled lines (synthetic evidence never unlocks autonomy on
real money), and the calibrated score reaches both that threshold and the tenant's own.
A new prompt version or a model change has no file, so it goes back to review by itself.
"""

from __future__ import annotations

import bisect
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

from cashflow.matching.rules import Proposal

CALIBRATIONS = Path(__file__).with_name("calibrations")
TARGET_PRECISION = 0.99  # BLUEPRINT 8.4: auto-apply precision, proved by the lower bound
BINS = 10


@dataclass(frozen=True, slots=True)
class IsotonicMap:
    """A non-decreasing step function: score >= starts[i] (and below starts[i+1]) maps to
    values[i]. Below the first start, the first value (the most cautious one)."""

    starts: tuple[float, ...]
    values: tuple[float, ...]

    def __call__(self, score: float) -> float:
        i = bisect.bisect_right(self.starts, score) - 1
        return self.values[max(i, 0)]


def fit_isotonic(points: Sequence[tuple[float, int]]) -> IsotonicMap:
    """Pool adjacent violators: sort by score, start with one block per distinct score
    (its share of right answers), and merge a block into the one before it while that one's
    share is higher. The result never goes down as the score goes up, and is the closest
    such function to the data (least squares)."""
    if not points:
        raise ValueError("nothing to calibrate on")
    # Ties first: one start block per distinct score, so a merge can't split equal scores.
    tied: dict[float, list[float]] = {}
    for score, label in points:
        right_count = tied.setdefault(score, [0.0, 0.0])
        right_count[0] += label
        right_count[1] += 1
    blocks: list[list[float]] = []  # [first score, right answers, count]
    for score in sorted(tied):
        blocks.append([score, *tied[score]])
        while len(blocks) > 1 and blocks[-2][1] / blocks[-2][2] > blocks[-1][1] / blocks[-1][2]:
            last = blocks.pop()
            blocks[-1][1] += last[1]
            blocks[-1][2] += last[2]
    return IsotonicMap(tuple(b[0] for b in blocks), tuple(b[1] / b[2] for b in blocks))


@dataclass(frozen=True, slots=True)
class Bin:
    low: float
    high: float
    count: int
    mean_confidence: float
    accuracy: float


def reliability(probabilities: Sequence[float], labels: Sequence[int]) -> list[Bin]:
    """Ten equal-width bins over [0, 1] (1.0 falls in the last); empty bins left out."""
    groups: list[list[tuple[float, int]]] = [[] for _ in range(BINS)]
    for p, y in zip(probabilities, labels, strict=True):
        groups[min(int(p * BINS), BINS - 1)].append((p, y))
    return [
        Bin(
            i / BINS,
            (i + 1) / BINS,
            len(g),
            sum(p for p, _ in g) / len(g),
            sum(y for _, y in g) / len(g),
        )
        for i, g in enumerate(groups)
        if g
    ]


def ece(probabilities: Sequence[float], labels: Sequence[int]) -> float:
    """Expected calibration error: the bins' |accuracy - confidence|, weighted by size."""
    total = len(labels)
    if total == 0:
        return 0.0
    bins = reliability(probabilities, labels)
    return sum(b.count / total * abs(b.accuracy - b.mean_confidence) for b in bins)


def auroc(scores: Sequence[float], labels: Sequence[int]) -> float | None:
    """The chance a random right answer scores above a random wrong one (ties count half).
    0.5 = the score can't tell them apart; None when one side is empty."""
    right = [s for s, y in zip(scores, labels, strict=True) if y]
    wrong = [s for s, y in zip(scores, labels, strict=True) if not y]
    if not right or not wrong:
        return None
    wins = sum((r > w) + 0.5 * (r == w) for r in right for w in wrong)
    return wins / (len(right) * len(wrong))


def lower_bound_95(correct: int, total: int) -> float:
    """Exact one-sided 95% Clopper-Pearson lower bound for a proportion correct/total.
    12/12 right only proves 0.78; 299/299 is the first to prove 0.99."""
    if total == 0 or correct == 0:
        return 0.0
    if correct == total:
        return float(0.05 ** (1 / total))

    def tail(p: float) -> float:  # P(X >= correct) for X ~ Binomial(total, p)
        return sum(
            math.comb(total, k) * p**k * (1 - p) ** (total - k) for k in range(correct, total + 1)
        )

    lo, hi = 0.0, 1.0
    for _ in range(60):  # bisection: tail() grows with p
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if tail(mid) < 0.05 else (lo, mid)
    return lo


def needed_for(target: float = TARGET_PRECISION) -> int:
    """How many right answers in a row prove `target`: the smallest n with 0.05^(1/n) >= it."""
    return math.ceil(math.log(0.05) / math.log(target))


# ------------------------------------------------------------------ the production gate


@dataclass(frozen=True, slots=True)
class Calibration:
    method: str
    model: str
    evidence: str  # "real" or "synthetic"
    mapping: IsotonicMap
    auto_apply_from: float | None  # None: no threshold proved TARGET_PRECISION

    def to_json(self, extra: dict[str, Any]) -> dict[str, Any]:
        return {
            "method": self.method,
            "model": self.model,
            "evidence": self.evidence,
            "starts": list(self.mapping.starts),
            "values": [round(v, 6) for v in self.mapping.values],
            "auto_apply_from": self.auto_apply_from,
            **extra,
        }


def file_for(method: str, model: str) -> Path:
    return CALIBRATIONS / f"{method.removeprefix('ai:')}__{model}.json"


@cache
def load(method: str, model: str) -> Calibration | None:
    path = file_for(method, model)
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw["method"] != method or raw["model"] != model:
        raise ValueError(f"{path.name} is for {raw['method']} on {raw['model']}")
    return Calibration(
        method=method,
        model=model,
        evidence=raw["evidence"],
        mapping=IsotonicMap(tuple(raw["starts"]), tuple(raw["values"])),
        auto_apply_from=raw["auto_apply_from"],
    )


def auto_apply_allowed(proposal: Proposal, tenant_threshold: Decimal) -> bool:
    """May this AI proposal be applied without a person? See the module docstring."""
    if proposal.model is None:
        return False
    cal = load(proposal.method, proposal.model)
    if cal is None or cal.auto_apply_from is None or cal.evidence != "real":
        return False
    score = cal.mapping(float(proposal.confidence))
    return score >= max(cal.auto_apply_from, float(tenant_threshold))
