# The lower bound: one-sided 95% Clopper–Pearson, and why "299 in a row"

> **These are the v1 numbers** (recorded 21 Nov 2026). Phase 2.4d fixed the refund trap with v2 prompts: see `V2_RESULTS.md` for the new results (0 wrong answers).

> Part of the 2.4b learning set (`docs/learn/eval/`). Every number here is **real**, from the 2.4b recording. Code: `lower_bound_95()` and `needed_for()` in `backend/src/cashflow/matching/calibration.py`. Results: `evals/baselines/cash_calibration.json` → `at_threshold`. Read `ECE.md` and `AUROC.md` first.

## What it is, in one line
> **"With 95% certainty, the true share of right answers is AT LEAST this much."**

## The question it answers
On the exam lines, auto-applying every answer where Sonnet said **0.85 or more** would have applied **20, all right**. Is Sonnet then 100% right above 0.85? **No.** 20 out of 20 is a **small sample**: a coin can land heads 5 times in a row and still land tails tomorrow.

## The cast (real values)
| Name | Real value | What it is |
|---|---|---|
| Precision | right ÷ applied | The share of auto-applied answers that were right |
| Haiku, best threshold | **40 applied, 40 right** | Precision 1.000 on exam lines (calibrated ≥ 0.80) |
| Sonnet, best threshold | **33 applied, 32 right** | Precision 0.970 (calibrated ≥ 0.85) |
| True precision | unknown, called **p** | What we'd see after millions of payments |
| 5% | 0.05 | "Too unlikely to believe" (the standard 95% level) |
| Target | **0.99** | Our rule (BLUEPRINT 8.4): auto-apply only if we can **prove** at least 0.99 |

## Part 1: Haiku, 40 out of 40. What does it prove?
Ask: **"If Haiku's true precision were p, how likely is 40 right in a row?"** Each answer is right with chance p, so 40 in a row = **p⁴⁰**.

| If the true precision were… | Chance of 40 in a row = p⁴⁰ | Believable? |
|---|---|---|
| 0.99 | 0.99⁴⁰ = **0.669** (67%) | Yes, easily |
| 0.95 | 0.95⁴⁰ = **0.129** (13%) | Yes |
| 0.93 | 0.93⁴⁰ = **0.055** (5.5%) | Just about (above 5%) |
| **0.928** | 0.928⁴⁰ = **0.050** (5%) | **The edge** |
| 0.92 | 0.92⁴⁰ = **0.036** (3.6%) | No: below 5%, too lucky to believe |
| 0.80 | 0.80⁴⁰ = **0.0001** | Definitely not |

**Conclusion:** we can rule out "p is below 0.928", but not "p is 0.93". So 40 out of 40 proves **p ≥ 0.928**, not p ≥ 0.99.

The shortcut when all answers are right: `lower bound = 0.05^(1/n)`, so `0.05^(1/40) = 0.928`.

## Part 2: How many in a row prove 0.99?
We need n where even p = 0.99 would make "n in a row" a 5% fluke: **0.99ⁿ = 0.05**.
```
n = ln(0.05) ÷ ln(0.99) = −2.996 ÷ −0.01005 = 298.1  → round up → 299
check: 0.99^298 = 0.0500 (just above 5%: not enough) │ 0.99^299 = 0.0495 (below 5%: proven)
```
| All right, in a row | Proves at least |
|---|---|
| 12 (the 1.8 rules eval) | 0.779 |
| 20 (Sonnet ≥ 0.85, stated) | 0.861 |
| 40 (Haiku) | 0.928 |
| 120 (the whole exam half, if every line were applied and right) | 0.975 |
| **299** | **0.990** ✅ |
| 600 | 0.995 |

So with 120 exam lines, proving 0.99 was **impossible from the start**. That was known before building (option A, 21 Nov 2026).

## Part 3: Sonnet, 33 applied with 1 wrong
With one mistake the question becomes: "if the true precision were p, how likely is **32 or more** right out of 33?" That equals the chance of all 33 right, plus the chance of exactly 1 wrong (it could be any of the 33):
```
P = p³³ + 33 × p³² × (1 − p)
```
Find the p where P = 0.05. The code does this by bisection, halving the search range 60 times:
| If the true precision were… | p³³ | 33 × p³² × (1−p) | Total | Believable? |
|---|---|---|---|---|
| 0.90 | 0.031 | 0.114 | 0.145 | Yes |
| **0.864** | 0.008 | 0.042 | **0.050** | **The edge** |
| 0.84 | 0.003 | 0.019 | 0.022 | No |

So 32 out of 33 proves **p ≥ 0.864**. One mistake costs a lot: with one wrong answer allowed, proving 0.99 needs about **474** applied answers instead of 299.

The general rule (what `lower_bound_95()` computes): the lowest p for which "k or more right out of n" still has at least a 5% chance.

## Part 4: The verdict
| Model | Best threshold (exam) | Precision seen | **Proven at least** | ≥ 0.99? |
|---|---|---|---|---|
| Haiku | calibrated ≥ 0.80 | 40/40 = 1.000 | **0.928** | ❌ |
| Sonnet | calibrated ≥ 0.85 | 32/33 = 0.970 | **0.864** | ❌ |

→ `auto_apply_from = null` → **review-only**. And the evidence is synthetic, which the gate refuses anyway.

## Why the target is 0.99 and why "at least"
| Question | Answer |
|---|---|
| Why 0.99? | At most 1 wrong posting in 100. A tenant with 1,000 hard lines a month at 0.97 would get **30 wrong postings a month**: wrong books, customers not chased, payments posted into their ERP |
| Why the **lower** end, not the 97% we saw? | Money: we must be safe even if we were **lucky** in the test. The pessimistic side is the one that protects the books |
| Why "one-sided"? | We only worry about precision being too **low**; being higher is never a problem |
| Why 95%? | The usual standard in statistics and engineering: we accept a 5% chance of being fooled by luck |

## What's stored
| Where | Value |
|---|---|
| `evals/baselines/cash_calibration.json` → `details.models.haiku.at_threshold["0.80"]` (v1 numbers; the file now holds v2) | `auto_applied 40, correct 40, precision 1.0, precision_lower_95 0.928` |
| `models.sonnet.at_threshold["0.85"]` | `33, 32, 0.9697, 0.8636` |
| `right_in_a_row_needed` | 299 |
| `backend/src/cashflow/matching/calibrations/*.json` → `auto_apply_from` | `null` |

## What if…
| Case | Proven at least | Auto-apply? |
|---|---|---|
| 299 / 299 right on **real** corrections, for this prompt + model | 0.990 | ✅ The gate can open at that threshold |
| 299 / 300 (one wrong) | ~0.984 | ❌ Need ~474 with one mistake |
| 1,000 / 1,000 | 0.997 | ✅ |
| 299 / 299, but synthetic | 0.990 | ❌ The gate refuses synthetic evidence |
| The prompt changes to v2 | — | ❌ Back to review until v2 is measured again |

## Mind map
```
seen 40/40 → "if true were p, chance of this = p^40" → the p where that's 5% = 0.928 = proven at least
need 0.99 → 0.99^n = 0.05 → n = 299 in a row │ one mistake → ~474
Haiku 0.928, Sonnet 0.864 < 0.99 → review-only
```

## Interview line
"A precision of 40 out of 40 sounds perfect, but it only proves 93% with 95% confidence: if the true rate were 92%, forty in a row would happen less than 5% of the time, so we can rule that out, but not 93%. To prove 99% you need 299 correct in a row, so our gate uses the lower confidence bound, not the point estimate. That's why the AI stays review-only until real corrections build that evidence."
