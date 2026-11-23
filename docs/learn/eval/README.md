# docs/learn/eval: the 2.4b learning set (calibrating the AI matcher)

Files 1–7 use the **v1** recording (21 Nov); `V2_RESULTS.md` has the v2 results (22 Nov). Taught 21–22 Nov 2026, one topic at a time, in the HOW_TO_TEACH_ME style, with the **real** numbers of the 2.4b recording (Sonnet 5.5 and Haiku 5.5 on 300 synthetic hard bank lines, $1.07). The user's corrections ("your version | the real version") are folded into each file.

## Read in this order
| # | File | Question it answers |
|---|---|---|
| 1 | [BANK_FILE.md](BANK_FILE.md) | What arrives in a day's bank file, where the payer's note comes from, what the "300 lines" are, how a shared worker knows the tenant, and the 2.4c gap |
| 2 | [MATCHING_FLOW.md](MATCHING_FLOW.md) | The rules, Haiku (reader), Sonnet (chooser), how one tenant's invoices are found, every edge case, the trap's root cause |
| 3 | [SPLIT.md](SPLIT.md) | The eval flow with one real line, and why practice/exam (60/40) when nothing is "trained" |
| 4 | [ECE.md](ECE.md) | Expected Calibration Error: the lookup table (stages A–B) and the from/to values (stages C–D), worked out in full |
| 5 | [AUROC.md](AUROC.md) | Does a higher confidence mean "more likely right"? The 276 pairs |
| 6 | [LOWER_BOUND.md](LOWER_BOUND.md) | Clopper–Pearson: why 40/40 proves only 93% and 299 in a row are needed for 99% |
| 7 | [CI.md](CI.md) | What CI checks, "replayed free in CI", and how each phase reaches `main` |
| 8 | [V2_RESULTS.md](V2_RESULTS.md) | Phase 2.4d: Haiku reports the kind of money; wrong answers 12 → 0; the extractor measured |
| 9 | [INTERVIEW_ANSWER.md](INTERVIEW_ANSWER.md) | The interview answer, sentence by sentence, with follow-ups |
| 10 | [GATE.md](GATE.md) | Phase 2.6: the eval gate, traced through proof PR #39; the prompt lock |

Related: Doubt 49 in `../DOUBTS.md` (the first, shorter explanation), exam `../exams/2.4b_CALIBRATION.md`, report `evals/reports/2.4b_calibration.md`, BUILD_LOG #029.
