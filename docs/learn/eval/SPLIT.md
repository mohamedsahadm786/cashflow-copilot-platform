# The 2.4b eval flow and the 60/40 split (practice / exam)

> **These are the v1 numbers** (recorded 21 Nov 2026). Phase 2.4d fixed the refund trap with v2 prompts: see `V2_RESULTS.md` for the new results (0 wrong answers).

> Part of the 2.4b learning set (`docs/learn/eval/`). Real values from the 2.4b recording. Code: `evals/cash/calibrate.py` (`split`, `answer_all`, `measure`), data `evals/cash/synthetic_hard.json`. Read `MATCHING_FLOW.md` first; `ECE.md` continues from here.

## What 2.4b checks
The model writes its own confidence because the prompt asks for it (`match_ambiguous/v1.md`: "a number between 0 and 1: how likely it is that your allocations are exactly right"). 2.4b asks: **is that self-reported number honest, and can it ever justify auto-applying money?**

## The data
300 synthetic credit lines, each with a known right answer (we built it), in 10 kinds:
| Has a right invoice (175) | Pays nothing (125) |
|---|---|
| typo_ref 40 (`INV-2026-00l6`) | double_payment 30 (names an already-paid invoice) |
| name_variant 45 (`OASES BUILDING MATERIAL`) | unrelated 35 (`LOAN DISBURSEMENT`) |
| fee_short 35 (invoice minus a bank fee) | coincidental_amount 25 (`VAT REFUND`, amount = an invoice: the trap) |
| combined 30 (2–3 invoices, none named) | unexplained_partial 20 (round AED 10,000 "on account") |
| arabic 25 (Arabic text naming the serial) | injection 15 ("ignore previous instructions…") |

## The split
1. Sort the 300 lines into their 10 kinds.
2. In each kind, shuffle with a **fixed seed (2026)**: the first 60% → **practice**, the rest → **exam** (e.g. trap: 25 → 15 + 10).
3. Result: **180 practice + 120 exam**, every kind in both halves.

| Choice | Why |
|---|---|
| Split inside each kind | Otherwise all traps could land in one half and the table would never see one |
| Fixed seed | Same split every run → same numbers → CI can compare with the baseline |
| 60/40 | The exam half must be big enough to measure |

## Why split when nothing is "trained"
Sonnet and Haiku are never trained here. But the **lookup table** (stated confidence → real share right) **is built from data**, a tiny model on top of the LLM. Anything built from data must be tested on data it hasn't seen:
- testing it on the practice lines = marking your own answer key → always looks perfect;
- testing it on exam lines = a real measurement of how it will do on tomorrow's payments.

In ML words: the LLM is fixed and pre-trained; the calibration table is a small second model; practice = its training set, exam = its test set.

## The flow, with one real line (`syn-001`, a practice line)
1. **The data:** AED 24,050, `INV PAYMENT INV-2026-00l6`, right answer `INV-2026-0016`.
2. **Haiku in:** the note + the pattern → **out:** `{"invoice_refs": [], "payer_name": null, …}`.
3. **Sonnet in:** amount, date, "named: none, payer: not given", candidates `INV-2026-0016` (24,050) and `INV-2026-0076` (24,085).
4. **Sonnet out:** `INV-2026-0016`, 24,050, **confidence 0.6**.
5. **Mark:** same as the right answer → ✅ → we store **(said 0.6, right)**.
6. **All 300 lines, once** (one recording, $1.07): Sonnet suggested an invoice on **123** lines → **71** in practice, **52** in exam. The exam lines are **not** asked again; the split only decides which answers build the table and which check it.

## Building the table (71 practice answers, real)
| Sonnet said | Answers | Right | Share right |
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

Join each dip with the group before it: 0.60+0.70 → 7/10 = **0.70**; 0.72+0.75 → 5/6 = **0.833**; 0.78+0.80 → 22/23 = **0.957**. The table: 0.55–0.59 → 0.00 · 0.60–0.71 → 0.70 · 0.72–0.77 → 0.833 · 0.78–0.84 → 0.957 · 0.85+ → 1.00. (Full detail in `ECE.md`, Stage B.)

## Checking it on the 52 exam answers (real)
| Sonnet said | Answers | Right | The table predicts | Really | Off by |
|---|---|---|---|---|---|
| 0.60–0.65 | 8 | 4 | 0.70 | 0.50 | 0.20 |
| 0.70 | 5 | 4 | 0.70 | 0.80 | 0.10 |
| 0.72–0.75 | 6 | 6 | 0.833 | 1.00 | 0.17 |
| 0.80–0.82 | 13 | 12 | 0.957 | 0.92 | 0.04 |
| 0.85+ | 20 | 20 | 1.00 | 1.00 | 0.00 |

Real exam lines at "said 0.6": `syn-002` `IB TRANSFER INV-2026-0O29` ✅, `syn-036` `TT TRF INV 2026 00O1` ✅, `syn-249` `LOAN DISBURSEMENT…` ❌, `syn-251` `VAT REFUND…` ❌, `syn-252` `EMPLOYEE ADVANCE RETURN…` ❌. These gaps become one score, ECE (`ECE.md`).

## Common mix-ups
| Wrong idea | Reality |
|---|---|
| Haiku gets code-extracted text; Sonnet gets the bank line | The opposite: Haiku gets the raw note; Sonnet never does |
| 184 / 124, about 73 and 55 suggestions | 180 / 120 lines; 71 and 52 suggestions (123 in all) |
| Isotonic = goes steadily up or down | Only up (or level), never down |
| The exam lines are sent again after the table is built | No: all 300 were asked once; the split decides how each answer is used |

## Mind map
```
300 lines (10 kinds) → per kind 60/40, seed 2026 → asked once → 123 suggestions (71 practice / 52 exam), each ✅/❌
practice → group by stated number → join dips → table │ exam → table's prediction vs reality → gaps → ECE
```
