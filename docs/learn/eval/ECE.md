# ECE: Expected Calibration Error

> **These are the v1 numbers** (recorded 21 Nov 2026). Phase 2.4d fixed the refund trap with v2 prompts: see `V2_RESULTS.md` for the new results (0 wrong answers).

> Part of the 2.4b learning set (`docs/learn/eval/`). Every number here is **real**, from the 2.4b recording (21 Nov 2026, Sonnet 5.5 on 300 synthetic hard bank lines). Code: `backend/src/cashflow/matching/calibration.py` (`fit_isotonic`, `reliability`, `ece`). Results: `evals/baselines/cash_calibration.json`, report `evals/reports/2.4b_calibration.md`.

## What it is, in one line
**ECE (Expected Calibration Error)** = how far a model's confidence numbers are from reality, on average. 0 = perfectly honest.

## Where the confidence number comes from
Our prompt (`backend/src/cashflow/llm/prompts/match_ambiguous/v1.md`) asks the model for it:

> **Confidence:** A number between 0 and 1: how likely it is that your allocations are exactly right (the same invoices and the same amounts). Be honest and conservative.

So every answer Sonnet gives has: **which invoice**, **"how sure I am"** (a number it picks itself), and **why**. ECE checks whether that number is honest.

## Why we need groups at all
One answer can't be checked: it's either right (1) or wrong (0), never "0.6". A percentage can only be checked against **many** answers: "of all the times it said about 0.6, was it right about 60% of the time?"

## Two different groupings (don't mix them up)
| | 1. The lookup table's **steps** | 2. ECE's **measuring boxes** |
|---|---|---|
| What it's for | **Translating** Sonnet's number into an honest one | **Measuring** how honest a set of numbers is |
| How it's made | From the practice data, by **joining dips** → uneven ranges (0.60–0.71, 0.72–0.77…) | **Fixed in advance, always the same:** 0.0–0.1, 0.1–0.2, … 0.9–1.0 |
| Depends on the data? | Yes | **No.** It's like a ruler with fixed cm marks |
| Used in | Stage B (build) and Stage D (translate) | Stage C and Stage D (measure) |

Why a fixed ruler? We measure **twice** (before and after), and a fair comparison needs **the same ruler both times**. If the boxes came from the table's own steps, the table would be marking its own homework.

## Common mix-ups
| Wrong idea | The real version |
|---|---|
| The ECE boxes come from the dips | The **table's** steps come from the dips. The ECE boxes are a **fixed** ruler |
| The "from" value (0.138) compares the exam results with the lookup table | The "from" value **doesn't use the table at all**. It measures **Sonnet's own numbers** |
| The "to" value creates another table | No new table. It's the **same 52 exam answers** with Sonnet's numbers **swapped** for the table's numbers, then measured with the **same ruler** |

---

# The whole flow from scratch

## Stage A: ask once, mark once
1. All **300** synthetic lines → each sent once: Haiku reads the note, Sonnet chooses and says how sure it is.
2. Sonnet suggested an invoice on **123** lines (said "none" on the rest).
3. Each suggestion is marked against the right answer (we know it, because we built the line): ✅ or ❌.
4. Each line was already in a half (60/40 within each kind of line, seed 2026): **71** suggestions in practice, **52** in exam.

## Stage B: build the lookup table (practice, 71 answers)
**Step B1:** group by the **exact** number Sonnet said, then count:
| Sonnet said | Answers | Right | Share right (right ÷ answers) |
|---|---|---|---|
| 0.55 | 1 | 0 | 0.00 |
| 0.60 | 5 | 4 | 0.80 |
| 0.70 | 5 | 3 | 0.60 ← dip |
| 0.72 | 2 | 2 | 1.00 |
| 0.75 | 4 | 3 | 0.75 ← dip |
| 0.78 | 1 | 1 | 1.00 |
| 0.80 | 22 | 21 | 0.955 ← dip |
| 0.85 | 10 | 10 | 1.00 |
| 0.88–0.97 | 21 | 21 | 1.00 |

A **dip** = "more sure" but **less** often right (0.70 is right less often than 0.60). In groups this small it's just luck, so we don't believe it.

**Step B2:** join each dip with the group before it (this method is called **PAV**, pool adjacent violators; a table that never goes down is called **isotonic**):
- 0.60 + 0.70 → (4 + 3) ÷ (5 + 5) = **0.70**
- 0.72 + 0.75 → (2 + 3) ÷ (2 + 4) = **0.833**
- 0.78 + 0.80 → (1 + 21) ÷ (1 + 22) = **0.957**

**Step B3: the finished lookup table** (it only goes up), saved in `backend/src/cashflow/matching/calibrations/match_ambiguous@v1__claude-sonnet-5-5.json`:
| If Sonnet says | Translate to |
|---|---|
| 0.55–0.59 | 0.00 |
| 0.60–0.71 | 0.70 |
| 0.72–0.77 | 0.833 |
| 0.78–0.84 | 0.957 |
| 0.85 and above | 1.00 |

The exam answers play **no part** in this stage.

## Stage C: the "FROM" value, 0.138 (exam, Sonnet's own numbers, the table NOT used)
Question: **"How honest were Sonnet's own numbers on lines it hadn't been calibrated on?"**

**Step C1:** the 52 exam answers, grouped by Sonnet's exact number:
| Sonnet said | Answers | Right |
|---|---|---|
| 0.60 | 6 | 3 |
| 0.65 | 2 | 1 |
| 0.70 | 5 | 4 |
| 0.72 | 3 | 3 |
| 0.75 | 3 | 3 |
| 0.80 | 12 | 11 |
| 0.82 | 1 | 1 |
| 0.85 | 11 | 11 |
| 0.88 | 4 | 4 |
| 0.90 | 4 | 4 |
| 0.92 | 1 | 1 |

**Step C2:** put them on the **fixed ruler**:
| Ruler box | Answers in it | Count | Right |
|---|---|---|---|
| 0.6–0.7 | 0.60 ×6, 0.65 ×2 | 8 | 3 + 1 = 4 |
| 0.7–0.8 | 0.70 ×5, 0.72 ×3, 0.75 ×3 | 11 | 4 + 3 + 3 = 10 |
| 0.8–0.9 | 0.80 ×12, 0.82 ×1, 0.85 ×11, 0.88 ×4 | 28 | 11 + 1 + 11 + 4 = 27 |
| 0.9–1.0 | 0.90 ×4, 0.92 ×1 | 5 | 5 |

**Step C3:** in each box, **what it claimed** (the average of Sonnet's numbers) vs **what really happened** (right ÷ count):
| Box | Claimed | Really right | Gap |
|---|---|---|---|
| 0.6–0.7 | (6×0.60 + 2×0.65) ÷ 8 = 4.90 ÷ 8 = 0.613 | 4 ÷ 8 = 0.500 | 0.113 |
| 0.7–0.8 | (5×0.70 + 3×0.72 + 3×0.75) ÷ 11 = 7.91 ÷ 11 = 0.719 | 10 ÷ 11 = 0.909 | 0.190 |
| 0.8–0.9 | (12×0.80 + 1×0.82 + 11×0.85 + 4×0.88) ÷ 28 = 23.29 ÷ 28 = 0.832 | 27 ÷ 28 = 0.964 | 0.132 |
| 0.9–1.0 | (4×0.90 + 1×0.92) ÷ 5 = 4.52 ÷ 5 = 0.904 | 5 ÷ 5 = 1.000 | 0.096 |

**Step C4:** the weighted average of the gaps (a box with more answers counts more):
```
(8×0.113 + 11×0.190 + 28×0.132 + 5×0.096) ÷ 52 = 7.170 ÷ 52 = 0.138   ← FROM
```
In plain words: Sonnet's own numbers are off by about **14 percentage points** on average. Here it was mostly **too modest** (in the 0.7–0.8 box it said ~72% but was right 91% of the time).

## Stage D: the "TO" value, 0.049 (the same exam answers, the table's numbers)
Question: **"If we use the table's translation instead, how honest are the numbers?"**

**Step D1:** translate each exam answer with the Stage B table. The ✅/❌ marks don't change:
| Sonnet said | Answers | Right | The table translates to |
|---|---|---|---|
| 0.60 | 6 | 3 | 0.70 |
| 0.65 | 2 | 1 | 0.70 |
| 0.70 | 5 | 4 | 0.70 |
| 0.72 | 3 | 3 | 0.833 |
| 0.75 | 3 | 3 | 0.833 |
| 0.80 | 12 | 11 | 0.957 |
| 0.82 | 1 | 1 | 0.957 |
| 0.85, 0.88, 0.90, 0.92 | 20 | 20 | 1.00 |

**Step D2:** put the **translated** numbers on the **same fixed ruler**:
| Ruler box | Answers in it | Count | Right |
|---|---|---|---|
| 0.7–0.8 | those translated to 0.70 (6 + 2 + 5) | 13 | 3 + 1 + 4 = 8 |
| 0.8–0.9 | those translated to 0.833 (3 + 3) | 6 | 6 |
| 0.9–1.0 | those translated to 0.957 (12 + 1) and to 1.00 (20) | 33 | 11 + 1 + 20 = 32 |

**Step D3:** claimed (the average of the **translated** numbers) vs really right:
| Box | Claimed | Really right | Gap |
|---|---|---|---|
| 0.7–0.8 | 0.700 | 8 ÷ 13 = 0.615 | 0.085 |
| 0.8–0.9 | 0.833 | 6 ÷ 6 = 1.000 | 0.167 |
| 0.9–1.0 | (13×0.957 + 20×1.00) ÷ 33 = 32.43 ÷ 33 = 0.983 | 32 ÷ 33 = 0.970 | 0.013 |

**Step D4:** the weighted average:
```
(13×0.085 + 6×0.167 + 33×0.013) ÷ 52 = (1.10 + 1.00 + 0.43) ÷ 52 = 2.53 ÷ 52 = 0.049   ← TO
```

## Before and after, side by side
| | Stage C (FROM) | Stage D (TO) |
|---|---|---|
| Which answers | the 52 exam answers | **the same** 52 exam answers |
| The ✅/❌ marks | the same | the same |
| Which number each answer carries | **Sonnet's own** | **the table's translation** |
| Ruler | fixed boxes | **the same** fixed boxes |
| ECE | **0.138** | **0.049** |

**Conclusion:** using the table, the numbers are about **3 times more honest** on lines the table had never seen. For Haiku: 0.206 → 0.017, same method.

## The formula, for reference
```
ECE = Σ over boxes ( answers in box ÷ all answers ) × | average confidence in box − share right in box |
```

## What if…
| Case | ECE | Meaning |
|---|---|---|
| It says 0.8 and is right exactly 80% of the time, in every box | 0 | Perfectly honest |
| It always says 0.95 but is right only 60% of the time | 0.35 | Badly over-confident |
| It says 0.6 but is right 95% of the time | 0.35 | Badly too modest (also dishonest) |
| A box holds only 1 answer | It counts very little | That's why we weight by box size |
| ECE is low | Honest numbers, but **not proof it's safe** | ECE says nothing about telling right from wrong (AUROC) or about proving 0.99 (the lower bound) |

## Mind map
```
300 lines asked once → 123 suggestions (71 practice / 52 exam), each marked ✅/❌
practice → group by exact number → join dips → lookup table (translator)
exam + Sonnet's own numbers → fixed ruler → gaps → weighted average = 0.138 (FROM)
exam + table's numbers → same fixed ruler → gaps → weighted average = 0.049 (TO)
```

## Interview line
"ECE, expected calibration error, measures how far a model's stated confidence is from how often it's actually right: you group answers into fixed confidence bins, compare each bin's average confidence with its accuracy, and take the size-weighted average of the gaps. On held-out lines Sonnet's own confidence had an ECE of 0.14; after an isotonic calibration fitted on a separate practice split it dropped to 0.05. That makes the numbers honest, but not safe: honesty is ECE, ranking is AUROC, and safety needs a lower confidence bound on precision."
