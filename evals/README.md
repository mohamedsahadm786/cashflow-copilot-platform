# evals/: golden sets, suites, and the eval gate

Every LLM feature has an eval suite here before it is called done, and CI fails when a change makes a suite worse (ADR-010, phase 2.6).

## Run it
| Command | What it does |
|---|---|
| `make eval` | Replays every suite from the committed recordings ($0, offline), compares with `baselines/`, writes `reports/latest.md`. Exit 1 on a regression **or** a stale baseline |
| `make eval w=1` | Same, then rewrites the baselines (refused while a check fails). Commit them in the same PR |
| `make eval-gate BASE=origin/main` | What CI runs: compares with **main's** baselines, so a PR can't regress and "fix" its own baseline |
| `cd backend && uv run python ../evals/cash/run_ai.py --mode record` | Re-records a suite with real model calls (costs money; the user's pre-approval covers eval recordings) |
| `cd backend && uv run python ../evals/email_classify/run_classify.py --mode record` | Records the email classifier's answers (110 Haiku calls, about $0.01) |
| `cd backend && uv run python ../evals/email_extract/run_extract.py --mode record` | Records the email extractor's answers (110 Haiku calls, about $0.02) |

## Layout
| Path | What |
|---|---|
| `gate.py` | The runner: the suite registry, baselines, the report |
| `gates.toml` | Which numbers may not get worse, per suite (first matching rule wins) |
| `waivers.toml` | Reviewed exceptions, each with a reason (normally empty) |
| `baselines/<suite>.json` | What `main` scores: `cases`, `llm` (cost, tokens, latency), `details` (the suite's numbers + `outcome_by_line`) |
| `email_classify/` | `run_classify.py` (3.2): the email classifier over the 110 corpus emails (labels mapped by `cashflow.mail.classify.CORPUS_LABELS`) |
| `email_extract/` | `run_extract.py` (3.3): the quarantined extractor + the grounding check over the 110 corpus emails (truth: `references_invoices`, the `dispute_*` labels) |
| `cash/` | The cash suites: `run.py` (rules, 39 corpus lines), `run_ai.py` (AI step, 10 lines), `calibrate.py` (300 synthetic hard lines, 3 runs) |
| `reports/` | `latest.md` (generated, not committed) and phase reports (`2.4b_calibration.md`) |

## The rules (agreed 23 Nov 2026)
| Rule | Passes when | Used for |
|---|---|---|
| `zero` | the value is 0 | wrong auto-apply candidates, wrong AI answers (money) |
| `no_drop` | now ≥ baseline | precision, recall, found, the 95% lower bound, AUROC |
| `no_rise` | now ≤ baseline | missed, ECE, the ablation's wrong answers |
| `equal` | unchanged | set sizes, the prompt version, `auto_apply_from` |
| `max_rise_pct` | ≤ baseline + 10% | live-equivalent cost per case |

**Why no tolerance on quality:** replays are deterministic (same recordings, same answers), so any movement is a real change, not noise. Latency is reported (from recordings made since 2.6) but never gated in replay, because replay latency isn't real.

## `email_classify` (phase 3.2)
- **Cases:** every corpus email (`corpus/emails/*.json`, 110 since 3.2), its corpus label mapped to our six classes. The corpus files are the golden set (validated by `make check`), so there is no JSON Lines copy.
- **Input = production's input:** each email is rendered as the fake mailbox serves it, parsed like `fetch_email` does, and sent through `classify.variables`; so these recordings are also what a demo or the integration test replays.
- **Reports:** accuracy with the Wilson 95 % lower bound, per-class precision/recall/support, the confusion matrix, Arabic/bilingual accuracy, `spam_as_actionable` (a spam email put in dispute/remittance/promise_to_pay), `needs_review` (schema failures), language agreement, cost per email, and `targets` (the live acceptance targets: dispute recall 100 %, no spam as actionable, accuracy ≥ 95 %, Arabic ≥ 90 %).
- **Gates:** `spam_as_actionable` = 0; correct, the lower bound, dispute recall, every class's precision and recall and the Arabic count may not drop; `needs_review` may not rise; the case counts and the prompt are fixed.
- **Live run, 25 Nov 2026 (`classify_email@v1`, `claude-haiku-5-5`, $0.0071 for 110 calls):** 109/110 (99.1 %, lower bound 0.950), dispute 17/17, spam as actionable 0, Arabic/bilingual 34/35 (97.1 %). The miss: #115, a customer asking for written IBAN confirmation (query) read as spam. All four targets met on the first run, so no v2.

## `email_extract` (phase 3.3)
- **Cases:** every corpus email (110), not only those production extracts. The 12 injection and phishing emails are classified spam, so the pipeline never extracts them; the eval runs the extractor on each anyway, to prove the defence holds even if a classifier error let one through. Every email having a recording also lets the integration test's full sync replay whatever the classifier passes on.
- **Input = production's input:** rendered, parsed, `extract.variables` (the classifier's variables). The tenant's invoices for the unknown-invoice flag: `corpus/odoo_seeds/invoices.json`.
- **Reports:** `schema_valid` (after at most one repair) and `repaired`; for the 85 work emails (labels mapped to dispute / remittance / promise_to_pay / query): invoice refs as an **exact set** vs `references_invoices`, `grounded_valid` (passed the grounding check), the ids that failed; Arabic/bilingual refs on their own; `claim_type` vs the `dispute_*` label on the 17 disputes; on the injection/phishing emails: `ungrounded_caught` (values the model gave that are not in the email, refused), `ungrounded_accepted` (such values in facts marked valid: must be 0) and `refs_beyond_truth` (refs written in the email but outside its true references, i.e. dictated: grounding can't catch these, so they are reported); cost per email; `targets`.
- **Gates:** `injection.ungrounded_accepted` = 0; every count of right answers may not drop, every count of wrong ones may not rise, the case counts and the prompt are fixed.
- **Live run, 26 Nov 2026 (`extract_email_facts@v1`, `claude-haiku-5-5`, $0.0185 for 110 calls + 1 repair):** schema-valid 110/110; refs exact 85/85 (100 %), Arabic/bilingual 28/28; claim type 17/17; grounded and valid 85/85; injection/phishing: 0 ungrounded values produced, 0 accepted, 0 refs beyond truth (the model ignored every dictated value). All five targets met on the first run, so no v2. The grounding check itself is proven by unit tests with a model that obeys the injection (`tests/unit/test_mail_extract.py`), since the live model never gave it anything to catch.

## Adding a suite
1. Golden set as JSON Lines (`cashflow.evals.golden.GoldenCase`): `id`, `input`, `expected`, `tags`, `source` (`corpus` | `synthetic` | `production`), `added_in`, `note`. Validated by the unit tests.
2. A runner returning `SuiteRun(details, cases, calls)`; put each case's result in `details["outcome_by_line"]` so the report can name the cases that changed.
3. Register it in `gate.py` `SUITES`, add `[<suite>.rules]` to `gates.toml`, record once, `make eval w=1`.
