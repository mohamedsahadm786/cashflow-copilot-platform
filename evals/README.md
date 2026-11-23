# evals/: golden sets, suites, and the eval gate

Every LLM feature has an eval suite here before it is called done, and CI fails when a change makes a suite worse (ADR-010, phase 2.6).

## Run it
| Command | What it does |
|---|---|
| `make eval` | Replays every suite from the committed recordings ($0, offline), compares with `baselines/`, writes `reports/latest.md`. Exit 1 on a regression **or** a stale baseline |
| `make eval w=1` | Same, then rewrites the baselines (refused while a check fails). Commit them in the same PR |
| `make eval-gate BASE=origin/main` | What CI runs: compares with **main's** baselines, so a PR can't regress and "fix" its own baseline |
| `cd backend && uv run python ../evals/cash/run_ai.py --mode record` | Re-records a suite with real model calls (costs money; the user's pre-approval covers eval recordings) |

## Layout
| Path | What |
|---|---|
| `gate.py` | The runner: the suite registry, baselines, the report |
| `gates.toml` | Which numbers may not get worse, per suite (first matching rule wins) |
| `waivers.toml` | Reviewed exceptions, each with a reason (normally empty) |
| `baselines/<suite>.json` | What `main` scores: `cases`, `llm` (cost, tokens, latency), `details` (the suite's numbers + `outcome_by_line`) |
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

## Adding a suite
1. Golden set as JSON Lines (`cashflow.evals.golden.GoldenCase`): `id`, `input`, `expected`, `tags`, `source` (`corpus` | `synthetic` | `production`), `added_in`, `note`. Validated by the unit tests.
2. A runner returning `SuiteRun(details, cases, calls)`; put each case's result in `details["outcome_by_line"]` so the report can name the cases that changed.
3. Register it in `gate.py` `SUITES`, add `[<suite>.rules]` to `gates.toml`, record once, `make eval w=1`.
