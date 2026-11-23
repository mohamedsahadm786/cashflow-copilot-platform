# The eval gate (phase 2.6): how one small edit was stopped before `main`

> Part of `docs/learn/eval/`. Every number here is **real**, from proof PR #39 (23 Nov 2026), except where marked *fake*. Code: `evals/gate.py`, `backend/src/cashflow/evals/` (`report.py`, `gate.py`, `markdown.py`, `golden.py`), `evals/gates.toml`, `.github/workflows/evals.yml`, `backend/src/cashflow/llm/prompt_lock.py`.

**The question this answers:** someone changes one number in the matching rules. It looks harmless, the code still runs, the unit tests of that function pass. How does the system notice that the product got worse, *before* it reaches `main`, without spending a cent on AI calls?

---

## 1. The cast

| Name | Example value | What it is | Where it lives |
|---|---|---|---|
| The edit | R1 confidence `0.99` → `0.97` | A plausible "0.99 feels overconfident" tweak | `matching/rules.py`, PR #39 |
| Rule R1 | invoice named + amount = open amount + payer = its customer | The strongest matching rule | `rules.py` `r1_reference_amount_payer` |
| Auto-apply threshold | `0.98` | A proposal at or above it would be applied without a person | tenant setting (BLUEPRINT §8.4) |
| Suite | `cash` (39 corpus lines), `cash_ai` (10), `cash_calibration` (300 synthetic) | One eval: a golden set + a scorer | `evals/cash/` |
| Recording (fixture) | `match_ambiguous/v2/<sha256>.json` | A real model answer, saved once, replayed forever | `backend/tests/fixtures/llm/` |
| Result | `{suite, cases, llm, details}` | One suite's numbers, cost, latency, each case's outcome | made by `report.result()` |
| Baseline | `evals/baselines/cash.json` **on `main`** | What `main` really scores | committed |
| Rule (gate) | `"details.at_threshold.*.recall" = "no_drop"` | Which number may not move which way | `evals/gates.toml` |
| Waiver | *(fake)* `suite="cash_ai", metric="details.missed", reason="Haiku: 80% cheaper"` | A reviewed, visible exception | `evals/waivers.toml` (empty) |
| Prompt lock | `match_ambiguous@v2 → 722b5cdd…` | The SHA-256 of a released prompt file | `llm/prompts/LOCK.json` |

---

## 2. The story

### Part 1: on `main`, before the edit
1. `INPUT: 39 corpus bank lines + golden.json → OPERATION: rules.decide() line by line → OUTPUT: 29 proposals, 29 right`.
2. At threshold 0.98: `12 auto-applied, 12 right → precision 1.0, lower bound 0.7791, recall 12/33 = 0.3636`.
3. These numbers are committed in `evals/baselines/cash.json` under `details.at_threshold."0.98"`.

### Part 2: the PR
4. The edit: R1 now returns confidence `0.97`. All 12 lines it decides are still **right**, just less confident.
5. The PR touches `matching/**`, so GitHub starts `evals.yml` (path filter).
6. `git fetch origin main` → the job can read **main's** baseline, not the PR's own copy.
7. `make eval-gate BASE=origin/main`: every suite is replayed from the recordings → **no API key, no network, $0**, ~18 s.
8. `INPUT: the cash result → OPERATION: report.flatten() → OUTPUT: "details.at_threshold.0.98.recall": 0.0` (and 105 other paths).
9. Each rule in `gates.toml` is a glob over those paths. `no_drop` on recall: `0.0 < 0.3636` → **❌ dropped**.
10. Precision at 0.98: nothing is auto-applied any more, so it is `None` (undefined) → **❌**. The lower bound `0.7791 → 0.0` → **❌**. Same at 0.99. **6 checks fail.**
11. `cash_ai` (7 checks) and `cash_calibration` (121 checks) still pass: the report points straight at the rules.
12. The Markdown report goes to the job summary; the job exits 1 → the PR shows **"evals / eval gate (replay)" ❌**. The unit tests and the integration tests also fail (they use R1's 0.99): three nets.

### Part 3: what a real author would do next
13. A bug → revert. A deliberate trade-off → a waiver entry with a reason, reviewed in the PR. An improvement → `make eval w=1`, commit the new baseline in the same PR (the "ratchet"), so the reviewer sees the new numbers in the diff.

---

## 3. What's stored

**`evals/baselines/cash.json` on `main`** (shortened):

| path | value |
|---|---|
| `suite` | `cash` |
| `format` | `1` |
| `cases` | `{total 39, corpus 39, synthetic 0, production 0}` |
| `llm.cost_per_case_usd` | `0.000000` (rules: no LLM) |
| `details.at_threshold.0.98` | `auto_applied 12, correct 12, precision 1.0, precision_lower_95 0.7791, recall 0.3636` |
| `details.outcome_by_line.bank_export_2026-10-27.csv#2` | `found` |

**`evals/baselines/cash_ai.json`:** `llm.calls 16 · cost_usd_live 0.025729 · cost_per_case_usd 0.002573 · latency "not recorded"` (recordings made before 2.6 have no latency).

---

## 4. What if

| Something happens | Result | Why |
|---|---|---|
| R1 0.99 → 0.97 (PR #39) | ❌ 6 checks in `cash` | recall, precision, lower bound at 0.98/0.99 dropped |
| The PR also rewrites `baselines/cash.json` to the worse numbers | ❌ still | CI compares with **main's** baseline, not the PR's |
| A change makes recall **better** but the baseline isn't updated | ❌ "baseline not updated" | So `main`'s baseline always equals what `main` scores; otherwise a later drop back to the old level would pass |
| A prompt file `match_ambiguous/v2.md` is edited in place | ❌ in the unit tests (prompt lock) | Recordings are keyed by name@version, not words: the eval would replay old answers and **pass**. Found while proving the gate |
| A new prompt `v3` without recordings | ❌ "crashed: FixtureMissing…" | A suite that can't run fails with its reason |
| The prompt grows and each call costs 15% more | ❌ `max_rise_pct` 10 | cost per case is gated; latency is only reported in replay |
| `gates.toml` has a typo: `details.fuond` | ❌ "rule matches nothing" | a typo must not switch a check off |
| The ablation run (Sonnet without extractor) has 8 wrong | ✅ | an earlier, specific rule (`no_rise`) wins over the general `zero` |

---

## 5. Why this design (short)
- **No tolerance on quality:** a replay is deterministic, so any movement is a real change. CI on Linux got the same cost to the millionth of a dollar as the laptop.
- **Compare with `main`:** otherwise the gate is honour-system.
- **Report cases, not just totals:** `outcome_by_line` says *which* line moved, where error analysis starts.
- **Synthetic, corpus and production cases are counted apart**, so a number proven on generated data is never sold as a production number.

## 6. Mind map
```
edit --(PR touches matching/)--> evals.yml --(replay, $0)--> result --(flatten)--> paths --(gates.toml rules vs main's baseline)--> ✅ merge | ❌ revert / waiver / ratchet
released prompt --(SHA-256 in LOCK.json)--> edited in place? ❌ make v3
```
