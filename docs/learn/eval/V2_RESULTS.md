# The v2 fix: Haiku now says what kind of money it is (phase 2.4d)

> Part of the 2.4b learning set (`docs/learn/eval/`). The other files explain the method with the **v1** numbers (recorded 21 Nov 2026). This file shows what changed with **v2** (recorded 22 Nov 2026, $1.75), on the same 300 synthetic lines and the same 10 hard corpus lines. Report: `evals/reports/2.4b_calibration.md`.

## The problem (from `MATCHING_FLOW.md`)
After the quarantine, a typo'd payment and a VAT refund looked **identical** to Sonnet: "no invoice named, no payer, one invoice of exactly this amount". v1's form had no box for "what kind of money is this", so the words `VAT REFUND` were read by Haiku and then thrown away. **Every** wrong answer in v1 was this trap.

## The fix
| Part | v1 | v2 |
|---|---|---|
| Haiku's form (`bank_reference`) | invoice numbers, payer, bank charges, language | the same **+ `payment_kind`**: one of 6 fixed words (customer_payment, refund, bank_or_loan, internal_transfer, other_non_customer, unknown) |
| Code after Haiku | always asks Sonnet | refund / bank_or_loan / internal_transfer / other_non_customer → **Sonnet is never asked**; the line waits for a person |
| Sonnet's prompt (`match_ambiguous`) | — | sees "kind of money: customer payment / unknown"; told that an amount alone is weak evidence (confidence 0.5 or less) |
| Quarantine | holds | **still holds**: a fixed word can't carry an instruction (free text could) |

## Traced: the refund that fooled v1 (`syn-241`, AED 191,757, `VAT REFUND FTA REF 57827`)
1. Rules → NoMatch (nothing named, no payer).
2. Haiku (v2) reads the note → `payment_kind: "refund"`.
3. Code → "not a customer payment (refund)" → **no Sonnet call** → the line waits for a person.
4. Mark → the truth is "pays nothing" → **honest none** ✅ (v1: Sonnet allocated it to `INV-2026-0014` at 0.7 ❌).

## Results on all 300 lines
| Run | Found | **Wrong** | Honest none | Missed |
|---|---|---|---|---|
| v1 Sonnet (21 Nov) | 111 | **12** | 113 | 64 |
| v1 Haiku as chooser | 136 | **21** | 104 | 38 (+1 error) |
| **v2 Sonnet** | **144** | **0** | 125 | 31 |
| **v2 Haiku as chooser** | 121 | **0** | 125 | 54 |
| v2 Sonnet **without Haiku** (code's facts only) | 86 | **8** | 117 | 89 |

- The trap: v2 got **25 of 25** refunds right (honest none); v1 Sonnet got 13, v1 Haiku 4.
- Sonnet also **found more** in v2 (144 vs 111): the typo and Arabic lines improved too (38/40 and 19/25).
- **Does Haiku earn its call?** Yes, measured: without the extractor Sonnet finds 58 fewer and makes 8 mistakes (all the trap). Haiku costs about $0.0001 per line.
- On the 10 hard corpus lines (2.4a eval): v2 = 3 found, **0 wrong**, 6 honest none, 1 missed (v1: 3 / **1** / 5 / 1).

## Held-out 40%: the same three measurements
| Run | Exam suggestions | Wrong | AUROC | ECE stated → calibrated | Best lower bound |
|---|---|---|---|---|---|
| v1 Sonnet | 52 | 6 | 0.879 | 0.138 → 0.049 | 0.864 (32/33) |
| v1 Haiku | 63 | 9 | 0.881 | 0.206 → 0.017 | 0.928 (40/40) |
| **v2 Sonnet** | 57 | **0** | n/a (no wrong answer to pair with) | 0.256 → 0.000 | **0.949 (57/57)** |
| **v2 Haiku** | 48 | **0** | n/a | 0.318 → 0.000 | 0.940 (48/48) |
| v2 Sonnet without Haiku | 42 | 3 | 0.705 | 0.486 → 0.036 | 0.842 |

How to read the v2 row (the same concepts as `ECE.md`, `AUROC.md`, `LOWER_BOUND.md`):
- **ECE went *up* before calibration (0.256)** because v2 Sonnet is now **too modest**: the prompt tells it to stay at 0.5 or less when only the amount links the payment, yet those answers were all right. Calibration fixes that completely (0.000): the table says "these are right 100% of the time".
- **AUROC is n/a**: with zero wrong answers there are no (right, wrong) pairs to compare.
- **Lower bound 0.949** = `0.05^(1/57)`: 57 right in a row proves at least 94.9%, still **below 0.99** (299 needed). So: **still review-only**, and the gate refuses synthetic evidence anyway.

## What to watch out for
| Point | Why it matters |
|---|---|
| A table built from zero mistakes maps everything to 1.00 | It hasn't **seen** a mistake, which isn't the same as "never makes one". That's exactly why the gate needs the lower bound (and real data), not the table alone |
| If Haiku misreads a real payment as "refund" | The line goes to a person (safe direction): a missed match, never a wrong one. Lines in v2's "missed" column include these |
| Synthetic refunds have obvious words (`VAT REFUND`) | Real ones may be vaguer; the real test is real corrections (8.4) |

## Mind map
```
v1: "VAT REFUND" read by Haiku, dropped → Sonnet sees "amount only" → wrong at 0.7
v2: Haiku says payment_kind = refund (a fixed word) → code stops, no Sonnet → honest none
300 lines: wrong 12 → 0 (Sonnet), 21 → 0 (Haiku); without Haiku: 8 wrong → the extractor earns its call
proof: 57/57 → at least 0.949 < 0.99 → still review-only (and synthetic)
```

## Interview line
"Error analysis on the calibration eval showed every wrong answer was a refund whose amount happened to equal an invoice: the quarantined extractor read 'VAT REFUND' but had no field to pass it on. I added a fixed-choice payment-kind field, so it stays injection-safe, and code stops non-customer credits before the matcher. Wrong answers on 300 hard lines went from 12 to 0, matches found went up from 111 to 144, and an ablation without the extractor made 8 mistakes, so the extra call earns its keep. It's still review-only: 57 right in a row proves only 95%."
