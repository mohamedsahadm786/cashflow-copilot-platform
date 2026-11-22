# AUROC: Area Under the ROC Curve (ROC = Receiver Operating Characteristic)

> **These are the v1 numbers** (recorded 21 Nov 2026). Phase 2.4d fixed the refund trap with v2 prompts: see `V2_RESULTS.md` for the new results (0 wrong answers).

> Part of the 2.4b learning set (`docs/learn/eval/`). Every number here is **real**, from the 2.4b recording (Sonnet 5.5, the 52 exam suggestions). Code: `auroc()` in `backend/src/cashflow/matching/calibration.py`. Result: `evals/baselines/cash_calibration.json` → `models.sonnet.auroc_stated` = 0.8786 (Haiku 0.8807). Read `ECE.md` first.

## What it is, in one line
> **Pick one right answer and one wrong answer at random. How often does the right one carry the higher confidence?**

## Why we need it on top of ECE
- **ECE** asks: are the numbers **honest on average**?
- **AUROC** asks: do the numbers **put right answers above wrong ones**?

For auto-apply the second question matters most: we want to draw a line, "above this number, apply automatically", with the wrong answers **below** it.

## The cast (real values, Sonnet, the 52 exam answers)
| Name | Real value | What it is |
|---|---|---|
| Right answers | 46 | ✅ exam suggestions |
| Wrong answers | 6 | ❌ exam suggestions (e.g. `syn-249` LOAN DISBURSEMENT, `syn-251` VAT REFUND, `syn-252` EMPLOYEE ADVANCE RETURN) |
| Pairs | 46 × 6 = **276** | Every right answer paired with every wrong one |
| Win | the right answer's number > the wrong one's | The confidence ordered them correctly |
| Tie | the two numbers are exactly equal | Counts as **half** a win: from the number alone you can't tell which is right |

## Step 1: line up the two groups
**The 46 right answers**, low to high:
```
0.60 ×3 | 0.65 ×1 | 0.70 ×4 | 0.72 ×3 | 0.75 ×3 | 0.80 ×11 | 0.82 ×1 | 0.85 ×11 | 0.88 ×4 | 0.90 ×4 | 0.92 ×1   = 46
```
**The 6 wrong answers:** 0.60 ×3, 0.65 ×1, 0.70 ×1, 0.80 ×1.

**Important:** 46 counts the **right answers only**. The wrong answers are not inside it, so we never subtract wrong answers from 46.

## Step 2: hold each wrong answer against the line of 46 right answers
| Wrong answer said | Right answers **below** it | Right answers **equal** (tie) | Right answers **above** it | Wins = above + ½ × tied | × how many such wrong answers |
|---|---|---|---|---|---|
| 0.60 | none | 3 (at 0.60) | 46 − 3 = 43 | 43 + 1.5 = 44.5 | × 3 = **133.5** |
| 0.65 | 3 (at 0.60) | 1 (at 0.65) | 46 − 3 − 1 = 42 | 42 + 0.5 = 42.5 | × 1 = **42.5** |
| 0.70 | 3 + 1 = 4 | 4 (at 0.70) | 46 − 4 − 4 = 38 | 38 + 2 = 40.0 | × 1 = **40.0** |
| 0.80 | 3+1+4+3+3 = 14 | 11 (at 0.80) | 46 − 14 − 11 = 21 | 21 + 5.5 = 26.5 | × 1 = **26.5** |
| | | | | **Total wins** | **242.5** |

Check for the 0.80 row, counting the right answers above it directly: 0.82 (1) + 0.85 (11) + 0.88 (4) + 0.90 (4) + 0.92 (1) = 21 ✅.

A tie example: the VAT refund `syn-251` (wrong) said **0.60**, and the typo `syn-002` (right) also said **0.60**.

## Step 3: divide
```
AUROC = wins ÷ pairs = 242.5 ÷ 276 = 0.879
```
In about **88 pairs out of 100**, Sonnet gave the right answer the higher number. In the other 12, a wrong answer scored the same or higher.

## What the scale means
| AUROC | Meaning |
|---|---|
| 1.0 | Every right answer scores above every wrong one: a perfect line can be drawn |
| **0.879 (Sonnet), 0.881 (Haiku)** | Mostly ordered well; some wrong answers mix in with the right ones |
| 0.5 | A coin toss: the number says nothing about right vs wrong |
| below 0.5 | Backwards: wrong answers score higher |

## What AUROC is NOT
| Wrong idea | The real version |
|---|---|
| AUROC 0.88 = "if Sonnet says 0.88 or more, it's always right" | AUROC is **not** a confidence level and **not** a threshold. It's **one score for the whole set of answers** |
| Sonnet saying 0.88 and AUROC 0.88 are the same kind of thing | Sonnet's 0.88 is about **one answer** ("88% sure about this"). AUROC 0.88 is about **all pairs** ("right sits above wrong 88% of the time") |
| AUROC tells us where it's safe to auto-apply | That's **precision at a threshold + its lower bound** (see `LOWER_BOUND.md`) |

## Why the lookup table can't improve AUROC
The table only **renames** numbers and keeps their **order** (it never goes down). Before: 0.60 < 0.65 < 0.70; after: 0.70 = 0.70 = 0.70. A right answer below a wrong one stays below or level, and joining groups can create **more ties**, so AUROC can only stay the same or drop a little.

So the table fixed honesty (ECE 0.138 → 0.049) but **not** ordering (AUROC stays ~0.88). Better ordering needs **better input**: the `payment_kind` fix (the extractor tells Sonnet "this is a refund"), so refunds get low numbers.

## What if…
| Case | AUROC | What it means for auto-apply |
|---|---|---|
| All wrong answers said 0.30, all right ones 0.60 or more | 1.0 | Draw the line at 0.5: no wrong answer gets through |
| Right and wrong both always say 0.85 (the 2.4a trap) | 0.5 | No line works; the number is useless |
| ECE = 0 but AUROC = 0.5 | — | Honest on average, but can't separate right from wrong |
| AUROC = 1.0 but ECE large | — | Orders well but the numbers are off: calibration fixes that part |

## The formula, for reference
```
AUROC = ( Σ over all (right, wrong) pairs: 1 if right > wrong, 0.5 if equal, 0 if lower ) ÷ (right count × wrong count)
```

## Mind map
```
46 right × 6 wrong = 276 pairs → right's number higher? win │ equal? half │ lower? 0 → 242.5 wins
AUROC = 242.5 ÷ 276 = 0.879 = one score for the whole set: "how often right sits above wrong"
the table fixes honesty (ECE), not ordering (AUROC) → better ordering needs better input (payment_kind)
```

## Interview line
"AUROC is the chance that a random correct answer gets a higher confidence than a random wrong one. Ours was 0.88 on held-out lines. Calibration can't raise it because it keeps the order; you need better signal. Our error analysis showed what was missing: the extractor dropped the words that say a credit is a refund."
