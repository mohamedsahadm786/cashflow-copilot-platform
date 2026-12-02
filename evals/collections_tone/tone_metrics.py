"""Agreement metrics for the tone judge (phase 4.2, part 2). Pure code, no model, no I/O.

Two raters label the same items `good` / `bad`; here "rater a" is the reference (the
designed labels now, a person's labels after the spot check) and "rater b" is the judge.

- **Cohen's kappa**: `(p_o - p_e) / (1 - p_e)`, agreement beyond chance. `None` when it is
  undefined (`p_e == 1`: both raters put every item in the same one class).
- **Two 95% intervals** for kappa, both reported:
  - the **percentile bootstrap** (the primary one): `BOOTSTRAP` resamples of the items with
    replacement, a fixed seed, the 2.5th and 97.5th nearest-rank percentiles of the
    resampled kappas (resamples where kappa is undefined are skipped and counted). It makes
    no normal assumption, which matters at n = 50 and near kappa = 1.
  - the **large-sample standard error** `sqrt(p_o (1 - p_o) / (n (1 - p_e)^2))` (Cohen 1960),
    `kappa ± 1.96 SE` clipped to [-1, 1]: the textbook approximation, kept as a cross-check
    (it collapses to zero width when p_o = 1, which the bootstrap does not pretend).
- **Precision / recall for `bad`**: `bad` is the positive class (the judge's job is to
  catch bad drafts).
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

LABELS = ("good", "bad")
BOOTSTRAP = 2000
BOOTSTRAP_SEED = 20261202
Z95 = 1.96
DIGITS = 4


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, DIGITS)


@dataclass(frozen=True, slots=True)
class Confusion:
    """Counts with the reference label first: `good_bad` = reference good, judge bad."""

    good_good: int
    good_bad: int
    bad_good: int
    bad_bad: int

    @property
    def n(self) -> int:
        return self.good_good + self.good_bad + self.bad_good + self.bad_bad

    def as_dict(self) -> dict[str, dict[str, int]]:
        return {
            "reference_good": {"judge_good": self.good_good, "judge_bad": self.good_bad},
            "reference_bad": {"judge_good": self.bad_good, "judge_bad": self.bad_bad},
        }


def confusion(reference: Sequence[str], judge: Sequence[str]) -> Confusion:
    if len(reference) != len(judge):
        raise ValueError(f"{len(reference)} reference labels, {len(judge)} judge labels")
    for label in (*reference, *judge):
        if label not in LABELS:
            raise ValueError(f"label {label!r} must be good or bad")
    pairs = list(zip(reference, judge, strict=True))
    return Confusion(
        pairs.count(("good", "good")),
        pairs.count(("good", "bad")),
        pairs.count(("bad", "good")),
        pairs.count(("bad", "bad")),
    )


def _p_o_p_e(c: Confusion) -> tuple[float, float]:
    n = c.n
    p_o = (c.good_good + c.bad_bad) / n
    ref_good, judge_good = (c.good_good + c.good_bad) / n, (c.good_good + c.bad_good) / n
    p_e = ref_good * judge_good + (1 - ref_good) * (1 - judge_good)
    return p_o, p_e


def kappa_of(c: Confusion) -> float | None:
    if c.n == 0:
        return None
    p_o, p_e = _p_o_p_e(c)
    if math.isclose(p_e, 1.0):
        return None  # one class for both raters: agreement beyond chance is undefined
    return (p_o - p_e) / (1 - p_e)


def cohen_kappa(reference: Sequence[str], judge: Sequence[str]) -> float | None:
    return kappa_of(confusion(reference, judge))


def kappa_se_interval(c: Confusion) -> dict[str, float | None]:
    """`kappa ± 1.96 sqrt(p_o (1 - p_o) / (n (1 - p_e)^2))`, clipped to [-1, 1]."""
    k = kappa_of(c)
    if k is None:
        return {"low": None, "high": None, "se": None}
    p_o, p_e = _p_o_p_e(c)
    se = math.sqrt(p_o * (1 - p_o) / (c.n * (1 - p_e) ** 2))
    return {
        "low": _r(max(-1.0, k - Z95 * se)),
        "high": _r(min(1.0, k + Z95 * se)),
        "se": _r(se),
    }


def _nearest_rank(ordered: list[float], q: float) -> float:
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


def kappa_bootstrap_interval(
    reference: Sequence[str],
    judge: Sequence[str],
    resamples: int = BOOTSTRAP,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """The percentile bootstrap: the same seed and labels give the same interval."""
    n = len(reference)
    rng = random.Random(seed)  # noqa: S311  (a reproducible resample, not a secret)
    kappas: list[float] = []
    skipped = 0
    for _ in range(resamples):
        idx = [rng.randrange(n) for _ in range(n)]
        k = cohen_kappa([reference[i] for i in idx], [judge[i] for i in idx])
        if k is None:
            skipped += 1
        else:
            kappas.append(k)
    if not kappas:
        return {"low": None, "high": None, "resamples": resamples, "undefined": skipped}
    kappas.sort()
    return {
        "low": _r(_nearest_rank(kappas, 2.5)),
        "high": _r(_nearest_rank(kappas, 97.5)),
        "resamples": resamples,
        "undefined": skipped,
    }


def _rate(n: int, d: int) -> float | None:
    return _r(n / d) if d else None


def agreement_block(reference: Sequence[str], judge: Sequence[str]) -> dict[str, Any]:
    """Every number for one rater pair over one set of items."""
    c = confusion(reference, judge)
    tp, fp, fn = c.bad_bad, c.good_bad, c.bad_good
    return {
        "items": c.n,
        "agreement": _rate(c.good_good + c.bad_bad, c.n),
        "kappa": _r(kappa_of(c)),
        "bad_precision": _rate(tp, tp + fp),
        "bad_recall": _rate(tp, tp + fn),
        "confusion": c.as_dict(),
    }


def full_block(reference: Sequence[str], judge: Sequence[str]) -> dict[str, Any]:
    """`agreement_block` + both 95% intervals for kappa (the overall numbers)."""
    c = confusion(reference, judge)
    return agreement_block(reference, judge) | {
        "kappa_ci95_bootstrap": kappa_bootstrap_interval(reference, judge),
        "kappa_ci95_se": kappa_se_interval(c),
    }
