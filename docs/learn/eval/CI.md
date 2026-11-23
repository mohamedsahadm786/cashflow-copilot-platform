# CI: Continuous Integration (and how a change reaches `main`)

> Part of the 2.4b learning set (`docs/learn/eval/`). Real values from this repo: `.github/workflows/ci.yml`, PR #34 (2.4b calibration).

## What it is, in one line
> **A robot on GitHub's computers. Every time code is pushed to a pull request (or to `main`), it builds a fresh, empty machine, installs exactly our locked versions and runs every check. One check fails → a red ❌ → we don't merge.**

## CI vs CD
| | Full form | What it does | In this project |
|---|---|---|---|
| **CI** | Continuous **Integration** | **Checks** every change automatically before it joins `main` | ✅ Built (`ci.yml`, 4 jobs) |
| **CD** | Continuous **Delivery** / **Deployment** | **Ships** the merged code to the live app automatically | ⬜ Not yet: comes in the cloud phases (ArgoCD deploys to Kubernetes after a merge) |

"Push and the live app updates" (a typical small SaaS setup) is **CI + CD**. Here we have no live app yet, so CI is **only for checking**.

## Three meanings of "integration" (don't mix them up)
| The word | What it means |
|---|---|
| **CI** (continuous integration) | Joining everyone's changes into `main` often, and checking every change automatically first |
| Our CI job called **"integration"** | **Integration tests**: our code tested together with a **real** Postgres, Redis and S3 |
| ERP "integration" (Odoo) | Connecting to another system. Not related to CI |

## How a change reaches `main` (push ≠ pull request)
| Step | Who | What it is | Example (2.4b) |
|---|---|---|---|
| 1. Branch | developer, on the laptop | A separate copy of the code to work on | `feat/2.4b-calibration` |
| 2. Commit | developer | Save a snapshot of the changes | `fde049f feat(matching): …` |
| 3. **Push** | developer (`git push`) | **Upload** the branch's commits to GitHub. `main` does **not** change | the branch exists on GitHub |
| 4. **Pull request (PR)** | developer (`gh pr create`) | A **page on GitHub**: "please merge this branch into `main`". It shows the changes, runs CI and has the Merge button. It is opened **from** the branch; every later push to the branch updates the same PR | **PR #34** |
| 5. CI | GitHub's robot, by itself | Runs on the PR, and again on every new push to that branch | 4 jobs → ✅ |
| 6. **Merge** | **the user, by hand** (never auto-merge) | The branch's changes join `main` | waiting for the user |

**CI never merges.** It only reports ✅ or ❌.

**One merge per PR (per phase), not one at the end.** By 2.4b, **33 PRs** had been merged one by one (each line ending in `(#N)` in `git log` on `main`).
| One merge per phase (what we do) | One big merge at the end |
|---|---|
| Each PR is small: easy to read, easy to check | One giant PR nobody can really review |
| `main` always has the latest **working** code | `main` stays empty or out of date for months |
| The next branch starts from the latest `main` | Branches drift apart and clash |
| CI failures are small and easy to fix | Dozens of failures arrive together |
| A bad phase can be undone on its own | Undoing means untangling everything |

**Why PRs even with one developer:** a gate before `main` (nothing lands until CI is green and the user clicks Merge), one page per phase (clean history: #27 Temporal, #32 AI step, #34 calibration), and the place where CI runs.

```
new branch from main → build + test on the laptop → commit → push → open PR → CI ✅ → the user merges → main is up to date → next phase
```

## The 4 jobs (real, from `ci.yml`)
| Job | Runs | What it catches |
|---|---|---|
| **lint · types · tests** | `make lint` (ruff), `make typecheck` (mypy), `make test` (unit tests, incl. the replayed LLM evals), `make corpus-check` (the 2,900 demo-data checks) | Broken logic, wrong types, sloppy code, broken demo data, **evals that got worse** |
| **integration (Postgres + Redis + S3)** | Starts real Postgres, Redis and RustFS, throwaway JWT keys, `make test-int` | Bugs that only show with a real database: tenant leaks (**RLS** is a feature *inside* Postgres that these tests check), migrations, locks. Temporal tests use Temporal's own small test server that the test library starts by itself |
| **frontend** | Types, lint, tests, production build; the API types match the committed OpenAPI file | A UI that no longer matches the backend |
| **secret scan** | gitleaks on every file | An API key or password committed by mistake |

Every machine starts **empty**: nothing from the laptop, **no `.env`, no API key**. "Works on my machine" can't hide anything.

## The story of PR #34
1. The 2.4b code was pushed → CI started 4 fresh machines.
2. lint · types · tests ✅, frontend ✅, secret scan ✅.
3. **integration ❌**: `AttributeError: 'Result' object has no attribute 'model'` in `test_ai_match_live.py`.
4. The integration tests hadn't been run on the laptop (0.8 GB RAM free). **CI did run them.**
5. The test fake was fixed → pushed → all 4 ✅ → ready for the user to merge.

Without CI, that bug would have landed on `main`.

## "Replayed free in CI"
1. The LLM answers were recorded **once**, on the laptop, with the API key ($1.07) → saved as fixture files in the repo.
2. On every PR, the unit-test job runs `test_the_recorded_calibration_replays_and_matches_its_baseline`.
3. CI has **no API key** → the gateway runs in **replay** mode → it reads the fixtures instead of calling Claude → **$0**.
4. It recomputes everything (outcomes, ECE, AUROC, bounds) and compares with `evals/baselines/cash_calibration.json` → `details` (since 2.6 the file also holds `cases` and the cost; and the separate **eval gate** job, `evals.yml`, compares with main's baseline: `GATE.md`).
5. A change to the prompt, the candidates or the checks that alters any answer → **CI goes red** → re-record on purpose.

## What CI has done so far, phase by phase
| Phase | What CI started checking |
|---|---|
| 0.1 | Created: lint, types, unit tests |
| 0.4–0.5 | The demo data (`validate.py`, 2,900 checks) |
| 1.2–1.3 | Integration tests with real Postgres: migrations, RLS (tenant A can't see tenant B) |
| 1.4–1.7 | Login, approvals, the audit chain, bank file loading with real S3 |
| 1.8 | The rules eval: a test fails if precision or recall gets worse |
| 1.9 | The frontend job + "the API types match the OpenAPI file" |
| 2.1b | Recorded LLM answers replayed without a key; the secret scan (fixture keys allowed) |
| 2.6 | The eval gate job (`evals.yml`): every suite vs main's baselines, cost per case, the cases that changed; released prompts hash-locked (`GATE.md`) |
| 2.3 | Temporal workflows, the event bus, schedules, the ERP writer |
| 2.4a | The 10-line AI eval replayed against its baseline |
| 2.4b | The 300-line calibration replayed; the calibration maps must never open the gate |

## What CI will do next
| When | New CI job | What it will check |
|---|---|---|
| 2.6 | `evals.yml`, the **eval gate** | All LLM evals; a PR that makes any eval worse **fails** (proof: a PR that regresses on purpose and goes red) |
| 3.8 | Red-team suite (promptfoo) | 0 successful prompt-injection attacks, English and Arabic |
| Cloud phases | `images.yml` | Build the Docker images, scan them for vulnerabilities, SBOM (a list of everything inside), sign them |
| Cloud phases | `terraform.yml` | On every PR, show exactly what a cloud change would create or delete |
| Later | **CD** (ArgoCD) | After a merge, deploy automatically. CI **checks**; CD **ships** |

## CI as a test machine when the laptop has no RAM
| | Yes | Limits |
|---|---|---|
| RAM | GitHub's standard machines for private repos have about 7 GB, all free for the tests (check GitHub's docs for the current figure) | A very heavy stack may still not fit |
| Cost | Free plan: about 2,000 minutes a month for private repos; one push ≈ 4 jobs × ~2 min | Thousands of pushes would use it up |
| Can do | Every automatic test: backend logic, real Postgres/Redis/S3, Temporal's test server, typos, sloppy code, leaked secrets, the replayed AI evals | |
| Can't do | | ❌ Recording with the real API key (the key never goes to GitHub) · ❌ the live click-through in a browser · ❌ the demo · ❌ quick try-and-see debugging (each try = push → wait 2–3 min) |

## What if…
| Case | What CI does |
|---|---|
| Someone commits an API key | Secret scan ❌ → can't merge |
| A change lets tenant A read tenant B's rows | The RLS integration tests ❌ |
| A prompt edit makes the AI answer differently | The replay test ❌ → re-record and review on purpose |
| It works on the laptop but not on a clean machine | CI ❌ |
| All 4 jobs ✅ | Safe to merge; the user still merges by hand |

## Mind map
```
branch → commit → push → open PR → GitHub starts fresh machines (no laptop, no key)
→ 4 jobs: code+tests+evals │ real DB tests │ frontend │ secret scan → any ❌ no merge │ all ✅ → the user merges (one per phase)
replay = recorded LLM answers checked on every PR for $0 │ next: eval gate (2.6), red team (3.8), images/terraform/CD (cloud)
```

## Interview line
"Every PR runs four CI jobs on a clean machine: lint, types and unit tests including our replayed LLM evals; integration tests against real Postgres, Redis and S3, including the tenant-isolation tests; the frontend build; and a secret scan. LLM answers are recorded once and replayed in CI, so a prompt change that alters any answer fails the build at zero cost. Each phase is one PR merged by hand after green CI; on the calibration PR, CI caught a broken test fake I hadn't run locally."
