# BUILD_LOG.md — The log book

> **What this file is:** a diary of the build. After every phase (and after any big problem), we add one entry: what we built, what went wrong, how we fixed it, and what we learned.
>
> **Why it matters:**
> 1. **New chat sessions:** the next session can see *how* things were built, not only *that* they were.
> 2. **Interviews:** "Tell me about a hard bug" and "what would you do differently?" come straight from the **Problems** and **Findings** sections.
> 3. **The case study** (phase 9.2) is mostly written from this file.
>
> **Rules:**
> - The newest entry goes at the **bottom**. Entries are numbered: `#001`, `#002`, …
> - Write what really happened, including mistakes and dead ends. A log with no problems is not believable.
> - Exact commands and exact error messages (shortened if long) beat descriptions.
> - Link the proof (test output, screenshot path, PR, commit).
> - Short is fine. Five honest lines beat a page of filler.

`CHECKPOINT.md` says **where we are now**. This file says **how we got here**.

---

## Entry template (copy it for each new entry)

```markdown
## #NNN · Phase X.Y · <short title> · <date>

**Goal:** what this phase/step was meant to achieve (one line).

**What we built:**
- files/modules created or changed
- key commands run

**Decisions made (and why):**
- e.g. "Used tasks.ps1 instead of make: no admin rights to install make" (link the ADR if it is a big one)

**Problems → cause → fix:**
1. Symptom: `exact error message`
   Cause: …
   Fix: …
   Test added: tests/…

**Findings / lessons:**
- something we now understand that we didn't before

**Proof:** link or paste (test output, metric, screenshot path, PR #)

**Blueprint/plan changes:** sections updated in BLUEPRINT.md / BUILD_PLAN.md / ADRs (or "none")

**Interview line:** one sentence you could say about this phase.

**Time spent:** ~N hours · **Commit:** <hash>
```

---

## Entries

## #000 · Pre-build · Recovery and planning docs written · 10 Nov 2026

**Goal:** before writing any code, make the repo self-explanatory, so a new chat session can pick up the work without the old conversation.

**What we built:**
- `START_HERE.md`: the first file a new session reads; the read order and a prompt to paste.
- `CHECKPOINT.md`: the bookmark (current phase, last finished step, next step).
- `docs/BLUEPRINT.md`: the detailed spec (tables, statuses, rules, workflows, events, endpoints, keys, settings).
- `docs/BUILD_GUIDE.md`: the loop every phase follows, the testing strategy, the git workflow, and the steps for M0–M1 in detail.
- `docs/BUILD_LOG.md`: this file.
- `CLAUDE.md` now points every new session to `START_HERE.md` → `CHECKPOINT.md`.

**Decisions made (and why):**
- Kept `systemdesign.md` as the short **map** and put the exact details in `BLUEPRINT.md`, so the same detail isn't written twice and can't drift.
- The `payments` table is merged into `bank_lines` (a received credit line *is* the payment). `systemdesign.md` §5 was updated.
- The "approval signaller" consumer became **`signaller`**: it also signals `CollectionCase` workflows about payments and disputes.
- Similar-case search returns past disputes' **structured fields**, never old email text. Otherwise an old malicious email could reach the privileged agent through search results.
- AI-suggested matches always go to review until phase 2.4 proves calibration.

**Problems → cause → fix:** none (no code yet).

**Findings / lessons:**
- Writing the spec exposed the "lookups before the tenant is known" problem (login, webhooks) under RLS. The answer is narrow `SECURITY DEFINER` functions, not BYPASSRLS (BLUEPRINT §4.3).

**Proof:** the files above.

**Blueprint/plan changes:** created BLUEPRINT and BUILD_GUIDE; systemdesign §3 and §5 updated.

**Interview line:** "Before writing code I wrote a spec with every table, status machine and invariant, so the build was about implementing decisions, not making them under pressure."

## #001 · Phase 0.1 · Repo init · 10 Nov 2026

**Goal:** a clean, checked Python project skeleton in a Git repo, so every later phase starts from "make check is green".

**What we built:**
- Installed `make` 4.4.1 (`winget install ezwinports.make`) and updated uv 0.8.2 → 0.13.7 (`uv self update`).
- `git init -b main`; remote = the private `cashflow-copilot-platform`.
- `.gitignore` (secrets, `var/`, caches, Terraform state, model files) and `.gitattributes` (LF line endings in Git).
- `uv init --package --name cashflow --python 3.13 --vcs none backend` → `backend/src/cashflow/`.
- Dev group: ruff, mypy (strict), pytest, pytest-asyncio, hypothesis, pre-commit (versions in TOOLS.md).
- `backend/pyproject.toml` tool config: ruff rules include bandit security (`S`), timezone-safe datetimes (`DTZ`) and no stray `print` (`T20`).
- `.pre-commit-config.yaml`: file hygiene, private-key detection, **gitleaks** secret scan, and ruff/mypy run from the backend venv.
- `Makefile`: `install`, `hooks`, `lint`, `format`, `typecheck`, `test`, `check`.
- `.env.example` covering every setting in BLUEPRINT §3, with no secrets.
- First code + tests: `cashflow.__version__`, `main()`, `tests/unit/test_version.py`.

**Decisions made (and why):**
- Python 3.13 (installed, current) instead of 3.12: the blueprint says 3.12+.
- `--vcs none` on `uv init`, so uv doesn't make a second git repo inside `backend/`.
- ruff and mypy run as **local** pre-commit hooks via `uv run`, so hooks and CI use exactly the versions in `uv.lock` (no second copy to drift).
- The Makefile only has targets that work today; `up`, `migrate` and the rest arrive with their phases (no placeholders).
- Boilerplate is written by Claude; the user drafts the **core logic** (RLS, approvals, matching), the parts interviewers drill.

**Problems → cause → fix:**
1. Symptom: `make` not found right after installing it.
   Cause: winget adds it to the user PATH, but already-open terminals keep the old PATH.
   Fix: open a new terminal (in this session it was called by its full path).
2. Symptom: `PytestDeprecationWarning: asyncio_default_fixture_loop_scope is unset`.
   Cause: newer pytest-asyncio wants the loop scope set explicitly.
   Fix: `asyncio_default_fixture_loop_scope = "function"` in pyproject.
3. Symptom: the pre-commit `end-of-file-fixer` failed on 5 corpus JSON files.
   Cause: the generated JSON files had no final newline.
   Fix: the hook added the newlines; the second run passed.

**Findings / lessons:**
- Running every hook on all files once (`pre-commit run --all-files`) catches old problems that would otherwise appear in a random later commit.
- Git warned about CRLF → LF: `.gitattributes` now stores LF in Git, which is what Linux CI expects.

**Proof:** `make check` → ruff "All checks passed", mypy "no issues found in 2 source files", pytest "2 passed". All 11 pre-commit hooks passed on all files.

**Blueprint/plan changes:** TOOLS.md got a "Pinned versions" table.

**Interview line:** "Day one I set up a strict baseline: ruff with security rules, mypy strict, pytest, and pre-commit with gitleaks secret scanning, all locked through uv, so the same checks run on my laptop and in CI."

## #002 · Phase 0.2 · GitHub + CI v1 · 10 Nov 2026

**Goal:** every push and pull request runs the same checks as `make check` on GitHub, plus a secret scan of the whole history.

**What we built:**
- `.github/workflows/ci.yml` with two parallel jobs:
  - **lint · types · tests:** `make install` (uv, from `uv.lock`, cached) → `make lint` → `make typecheck` → `make test`;
  - **secret scan:** gitleaks over the **full git history** (`fetch-depth: 0`), the same version as the laptop hook.
- Least-privilege token (`permissions: contents: read`); `concurrency` cancels outdated runs; job timeouts.
- Actions pinned to **commit SHAs** with the version in a comment (`actions/checkout` v7.0.1, `astral-sh/setup-uv` v10.3.3).
- Root `README.md` with the CI badge and a "start here" table.
- Installed the GitHub CLI `gh` 2.103.3 (`winget install GitHub.cli`); the user logged in with `gh auth login --web`.

**Decisions made (and why):**
- The proof failure was a **broken test**, not a lint error. Local pre-commit hooks run lint and types but not tests, so a broken test gets past `git commit` and only CI catches it. That also avoided skipping the hooks with `--no-verify`.
- PRs are **squash-merged**: one clean commit on `main`; the PR page keeps the red → green history.
- **Branch protection can't be enabled.** GitHub answered `403: Upgrade to GitHub Pro or make this repository public to enable this feature.` House rule instead: code changes go through a PR and are merged only when CI is green. Small bookkeeping commits (checkpoint, log) go straight to `main`, where CI still runs.

**Problems → cause → fix:**
1. Symptom: both jobs failed in ~4 s: `Unable to resolve action astral-sh/setup-uv@v10, unable to find version v10`.
   Cause: setup-uv publishes only full version tags (`v10.3.3`), not a moving major tag `v10` (actions/checkout does have `v7`).
   Fix: pinned both actions to the commit SHA of their exact release tag, which is safer anyway (a tag can be moved, a SHA can't).
   Lesson: check what tags an action really publishes (`git ls-remote --tags`) instead of assuming `@vN` exists.
2. Symptom: the GitHub MCP tool returned `Not Found` for the private repo.
   Cause: its token isn't authorised for this account's private repos.
   Fix: installed `gh` and logged in as the user.

**Findings / lessons:**
- The GitHub-hosted runner is Ubuntu 26.04. The Makefile commands work unchanged there, which proves the "same commands on the laptop and in CI" design.
- A full install + lint + types + tests run takes ~12 s thanks to the uv cache.

**Proof:** PR #1 https://github.com/mohamedsahadm786/cashflow-copilot-platform/pull/1:
- run 42683561750: **red**, `FAILED tests/unit/test_ci_demo.py::test_ci_catches_a_broken_test — 1 failed, 2 passed`;
- run 42683806626: **green** (both jobs pass);
- squash-merged as `97330f2`.

**Blueprint/plan changes:** TOOLS.md pins `gh` and the action versions. The BUILD_GUIDE 0.2 step "protect main" is replaced by the house rule above.

**Interview line:** "CI runs the exact same make targets as my laptop, scans the full git history for secrets, uses a read-only token and SHA-pinned actions. I proved it works by pushing a deliberately broken test and watching the PR go red."

## #003 · Phase 0.3 · Verify the PINT AE spec · 10 Nov 2026

**Goal:** find out what UAE e-invoicing really gives us. Above all: does it tell us when an invoice is **paid**?

**What we built:** `docs/discovery/pint-ae-notes.md` (the two status layers, the 5-corner flow, code lists, the fields we'll parse, the timeline, sources with confidence marks). BLUEPRINT §5.3 and §22 Q2 updated.

**Decisions made (and why):**
- `e_invoice_status` stores the real **MLS code** (AB/AP/RE + reason such as BV), not just accepted/rejected.
- New optional `invoice_responses` table for buyer business codes (UQ/CA/RE/AP/PD), because the UAE doesn't clearly mandate them; we use them when an ASP forwards them.
- `PD` is treated as **evidence**, never proof: Peppol defines it as payment *initiated*, not money received.

**Problems → cause → fix:**
1. Symptom: early sources said "MLS status" and "paid" in the same breath.
   Cause: two different Peppol messages: MLS (technical, mandated) vs Invoice Response (business, optional).
   Fix: read the official Peppol code list (UNCL4343 subset) and the MLS profile separately; documented the difference in a table.
2. Symptom: sources disagree on the PINT AE version (1.0.1 vs 1.0.4), field counts and the ASP deadline (31 Jul vs 30 Oct 2026).
   Cause: the mandate changed (ministerial amendment), and most sources are vendor blogs.
   Fix: confidence marks on each claim; recheck against the MoF/FTA PDFs in phase 4.3.

**Findings / lessons:**
- **The product thesis holds:** e-invoicing does not tell the seller "money received". Cash application from bank statements is still needed, and e-invoicing adds rejection and dispute signals on top.
- **Timing:** the mid-market (< AED 50M) must appoint an ASP by 31 Mar 2027 and go live 1 Jul 2027, so they're shopping now, which is our ASP/partner channel window.

**Proof:** `docs/discovery/pint-ae-notes.md`, with 13 linked sources.

**Blueprint/plan changes:** BLUEPRINT §5.3 (`e_invoice_status.mls_code`, new `invoice_responses`), §22 Q2 answered.

**Interview line:** "I checked the Peppol specs before building. The UAE's mandated status is message-level only, AB/AP/RE. Payment, if it comes at all, is an optional buyer response meaning 'initiated'. So bank reconciliation stays the source of truth, and e-invoice signals feed it as evidence."

## #004 · Phase 0.4 · Data repair, part 1 (rename, re-date, master data) · 10 Nov 2026

**Goal:** remove the real company name from the demo data, make "today" in the data match the real calendar, and create one master file of customers.

**What we built** (all in `corpus/tools/`, run together with `make corpus-repair`):
- `rename_tenant.py`: "Al Futtaim Distribution LLC" → **Rimalcrest Distribution LLC** in 18 files (text and 13 PDFs). The contracts' signatory "Mohammed Al Futtaim" → "Karim Haddad". Email domains → `rimalcrest-distribution.example.com`. Ends with a self-check that scans **every object** inside every PDF.
- `redate.py`: moves every date by **+196 days = 28 whole weeks**: "today" 28 Apr 2026 (Tue) → **10 Nov 2026 (Tue)**. It handles ISO dates, "14 Sep 2025", "Sep 2025", "28 Nov" (no year), "Q3 2025", MT940 fields (`:20:`, `:60F:`, `:61:`, `:62F:`, `//refs`) and refs like `ENBD2604280047`. 1,251 ISO dates, 123 day-month-year, 53 MT940 lines and more. Bank files renamed to 4–10 Nov.
- `build_master_data.py`: `corpus/master_data.json` = the tenant (synthetic TRN, IBAN from the MT940 files, AR mailbox) + 10 customers (ERP id, terms, CRM details, synthetic TRNs, aliases) + 25 contacts (CRM + email senders; roles `ap`/`other`).
- `corpus/CORPUS.json`: records the data's current "today" and tenant, which makes the tools safe to re-run.
- 11 unit tests for the date rules; corpus tools added to `make lint`, `make check` (mypy strict + tests) and the pre-commit ruff hooks.

**Decisions made (and why):**
- **Whole-week shift:** every date keeps its weekday, so nothing moves onto or off the UAE weekend by accident and "Monday" in an email stays true.
- **Found the data's original "today" by evidence:** 28 Apr 2026 is the only date where all 56 aging labels match (and the last bank file is from that day).
- **Idempotent tools:** rename = replace what's left; redate = shift from `CORPUS.json`'s date to the target (0 days → nothing to do).
- **Not shifted:** contract effective dates (old contracts are normal) and IDs like `INV-2026-0001`.
- **Aliases:** only short legal names. Bank abbreviations ("DFM", "ADHG") are left out on purpose, because the matcher must earn those, or the evals would be too easy.
- **Automated senders** (`outofoffice@…`) are never contacts, since contacts are the outbound email allowlist.
- Corpus tools are PEP 723 scripts (`uv run` reads their dependencies from the file header), so the backend venv doesn't get PDF libraries.
- The tools were written by Claude (tooling, not product logic) and explained to the user; the user drafts core logic from phase 1.3.

**Problems → cause → fix:**
1. Symptom: after renaming, the self-check still found the old name in `policy_credit.pdf`.
   Cause: the name wrapped across two lines, `(…extended by Al) Tj T* … (Futtaim Distribution…`, so plain find-replace never saw "Al Futtaim".
   Fix: a byte-regex for the split case (drop "Al" at the line end, write "Rimalcrest" at the next line start).
2. Symptom: renamed PDFs grew ~3× and later ~1.7×.
   Cause: (a) the new page streams were saved uncompressed; (b) **the old page streams and metadata stayed in the file as unreferenced objects, with the old name inside**. A viewer doesn't show them, but anyone reading the raw file could.
   Fix: compress the new streams + `compress_identical_objects(remove_orphans=True)`. The self-check now decodes every object in the file, not just the visible text. Proven: it finds **12** hidden mentions in the original `policy_credit.pdf` and **0** in ours. Files are now *smaller* than the originals.
   **Lesson:** "the text looks right" is not "the data is gone". Verify at the storage level.
3. Symptom: a heredoc turned `\b` in a regex into a backspace character, so the pattern never matched.
   Fix: edited the file directly; checked the bytes with `od -c`.
4. Symptom (caught by the dry run): bank files weren't renamed, and the tool shifted its own `CORPUS.json`.
   Cause: `\b` doesn't fire between `_` and a digit (`statement_2026-…`); the meta file was inside the scanned folder.
   Fix: parse the date from the file name explicitly; skip `CORPUS.json`.
5. Symptom: 2 of 11 new tests failed.
   Cause: **my expectations** were wrong (28 Apr + 196 days = 10 Nov, not 9 Nov; a month-only "APR 2026" anchored at the 15th becomes "OCT").
   Fix: corrected the tests and documented the mid-month rule.
6. Symptom: `make check` flagged 30 lint issues in the new tools.
   Cause: the "assert is fine in tests" and "print is fine" exceptions only covered the backend.
   Fix: `**/tests/**` → S101 allowed; `**/corpus/tools/*.py` → T201 allowed.

**Findings / lessons (to handle in 0.5 or later):**
- MT940 `:61:` lines carry a 6-digit entry date (`YYMMDD`); the standard is 4 digits (`MMDD`). The parser in 1.7 must accept both, or 0.5 fixes the files.
- Two statements fall on the UAE weekend (Sat 7 / Sun 8 Nov; they were Sat/Sun in the original too). Review in 0.5 whether to keep them as an edge case.
- **Customer names** (e.g. "Emirates Retail Holdings", "Al Noor Medical Supplies") may match real UAE companies; check before anything is published.
- **Name clash:** the corpus has "Priya Nair" as a *TechMart* finance officer, while the lessons use "Priya" as *our tenant's* analyst. Fine in private lessons; rename one before public material.

**Proof:**
- `make corpus-repair` run twice: "verified: 0 mentions of the old name in 35 files", "nothing to do", identical `master_data.json`.
- Aging check: 0 of 56 labels wrong at 10 Nov 2026.
- `make check` green (backend 2 tests, corpus 11 tests, mypy strict on 4 corpus files).

**Blueprint/plan changes:** `AS_OF_DATE=2026-11-10` (BLUEPRINT §3, `.env.example`); CLAUDE.md demo-data section; STRUCTURE.md corpus layout; BUILD_GUIDE 0.4 note.

**Interview line:** "When I anonymised the demo data, the visible text was clean but the PDFs still contained the old name in orphaned objects. I made the check decode every object in the file, proved it catches the leak on the original, and only then called it done."

## #005 · Phase 0.5a · Corpus validator + consistency fixes · 10 Nov 2026

**Goal:** prove that every demo file agrees with every other file, and fix what doesn't. Phase 0.5 is split: **0.5a** (this entry) = validator + fixes; **0.5b** = new data (Arabic emails, camt.053/CSV bank files, PINT AE XMLs).

**What we built:**
- `corpus/tools/validate.py`: about **2,560 checks** across invoices (JSON vs CSV, terms, due = issued + terms, line sums, aging labels), MT940 (opening + lines = closing, dates, invoice refs), emails, disputes (JSON vs SQL, amounts), the eval sets (amounts, buckets, tones, date phrases) and the 300 training pairs. Exit code 1 on any error. Runs in `make check` and CI.
- `corpus/tools/fix_consistency.py`: six documented, idempotent fixes (below), now part of `make corpus-repair`.
- A regression test for the timestamp bug; redate's ISO rule fixed.

**What the validator found (86 errors → 0):**
1. **50 email timestamps never re-dated** (still April 2026). Cause: redate's ISO rule ended with `\b`, and in `2026-04-07T11:00` the `T` is a word character, so no boundary. The 11 tests had no timestamp case. Fixed the rule + test, shifted the 50 timestamps once (guarded by `CORPUS.json → timestamps_shifted`).
2. **This week's bank payments pointed at invoices already "paid" in the ERP**, 4 of them paid *after* today. Cash application would have had nothing to do. Fixed: 35 invoices whose payment arrives this week (or that the cash evals list as open) are **open** again. Paid 44 → 9; 60+ days overdue 4 → 28 (old invoices being cleared late, which is common in the UAE).
3. **The 10 dunning eval cases used their own due dates**, different from the invoices they name. Their hand-written reasoning depends on those day counts, while the invoice dates are used nowhere else, so the **invoices** moved to match.
4. **The 59-day case was labelled "60+ / legal-formal"** (the known bug). The rubric forbids legal language below 60 days, so it became a boundary test: 31-60 / urgent / level 3 / legal words forbidden.
5. **Two date phrases** the AI must write ("April 20", "May 5") weren't shifted, because redate had no "Month D" rule. Now "November 2" / "November 17", and the validator checks date phrases against due dates.
6. **23 training prompts** said 8–11 days overdue with bucket 0-7 and a friendly tone. The emails were friendly and don't mention the day count, so the prompts now say 7.
7. Validator false alarm: a "send me a statement" query has no invoice, so null invoice is now allowed for non-disputes.

**Decisions made (and why):**
- **Fix the side that doesn't carry intent.** Eval reasoning and training emails encode intent; incidental dates don't. So the dates moved, not the reasoning.
- **Reminder tone rules now follow the rubric** (≤7 friendly, 8–30 firm, 31–60 urgent, 61+ legal-formal by the Finance Controller), because 300 training pairs and the dunning evals are built on it. Kept our own safety rule: 90+ = no automatic email. Updated BLUEPRINT §9, PROJECT_BRIEF and lesson 05c.
- Weekend statements (Sat 7 / Sun 8 Nov) stay as **warnings**, a realistic edge case for the matcher.
- Writers now force LF line endings (`newline="\n"`), so re-running the tools on Windows doesn't create CRLF-only diffs.

**Problems → cause → fix:** (the data bugs are listed above)
- The Windows console couldn't print `≠` (`UnicodeEncodeError: 'charmap' codec`). Fix: `sys.stdout.reconfigure(encoding="utf-8")`.
- `json.dumps(..., ensure_ascii=False)` would have rewritten every `\u2014` in the eval file. Fix: detected each file's own JSON style first and matched it, so the diff shows only real changes.
- Shell heredocs mangled regex backslashes again, so edits to regex lines are now done with the Edit tool only.

**Findings / lessons:**
- **A test suite only proves what it covers.** Redate had 11 green tests and still missed 50 timestamps. The validator caught it because it checks the *result* ("emails are recent"), not the code.
- An end-to-end question ("would the demo have anything to do?") found the biggest data bug, one no per-file check would see.
- Still open: historical disputes that ended in a full credit note sit on invoices that are now open for their full amount. That's to be handled when credit notes get built (phase 3.7).

**Proof:** `uv run --no-project corpus/tools/validate.py` → `2560 checks: 0 errors, 2 warnings`. `make corpus-repair` twice → no changes. `make check` green (12 corpus tests, mypy strict on 6 files).

**Blueprint/plan changes:** BLUEPRINT §9 `CollectionCase` stages; PROJECT_BRIEF tone table; lesson 05c Scene 6.

**Interview line:** "My date tool had green tests and still missed every email timestamp. I found it with a validator that checks the data's invariants, not the code. Since then, every data tool ends with an invariant check, and CI runs it."

## #006 · Phase 0.5b · New demo data: Arabic emails, camt.053, CSV, PINT AE + MLS · 10 Nov 2026

**Goal:** add the data M1–M4 need (other bank formats, Arabic customer emails, e-invoices with accept/reject), all consistent with the existing corpus.

**What we built:** `corpus/tools/generate_extras.py`, deterministic and derived from `master_data.json` + `invoices.json`:
- `emails/emails_ar.json`: **20 emails** (13 Arabic, 7 bilingual), hand-written in natural business Arabic: payment confirmations, remittances, promises to pay, 4 dispute types, queries, and **2 prompt-injection attempts** (one in Arabic, one hiding an English "SYSTEM NOTE" inside Arabic) for the red-team suite.
- `bank_statements/camt053_*.xml` (3, ISO 20022 camt.053.001.08) and `bank_export_*.csv` (3, the typical UAE online-banking export: a header block, DD/MM/YYYY dates, amounts like "186,540.00", a running balance) on two new fictional accounts (bank codes 990/991, valid IBAN check digits).
- `einvoices/invoices/*.xml` (10 PINT AE UBL invoices) + `einvoices/mls/*.xml` (10 MLS: 7 AP, 1 AB, 2 RE). Gulf Stars' XML really carries a wrong buyer TRN (RE/BV); another really lacks its DueDate (RE/SV).
- **Connected stories:** every Arabic payment email has its money in a camt/CSV credit. Some credit lines carry no invoice number, so only the email explains them, and one is a partial payment.
- `master_data.json`: `tenant.bank_accounts` (3 accounts and their formats); contacts who wrote in Arabic now have `preferred_language: "ar"`.
- Validator +340 checks (2,900 total):
  - camt balances (OPBD + entries = CLBD) and CSV running balances; accounts known; credits only for open invoices;
  - the **payment-story check** (email ↔ bank credit);
  - e-invoice ↔ ERP: dates, payable = ERP amount, net + VAT = payable, VAT = 5%, line sums;
  - **wrong TRN ⇔ MLS RE/BV**, missing DueDate ⇔ RE/SV;
  - Arabic emails really contain Arabic.
- `test_corpus_time_travel.py`: copies the corpus, moves it +1 week with the real tools, and requires the validator to pass. 15 corpus tests in total.

**Decisions made (and why):**
- **Invoice amounts are VAT-inclusive:** the ERP amount is what the customer pays and what arrives in the bank. The e-invoice XML splits it into net + 5% VAT; rounding goes to the last line.
- **The product's XML parsing must use `defusedxml`** (XXE / "billion laughs" attacks). Added to the BLUEPRINT §19 security checklist. The corpus tools read only our own files and say so in a `noqa: S314` comment.
- `generate_extras.py` may keep long lines and en dashes, because it holds email texts. Everything else follows the normal lint rules.
- The e-invoice samples are **PINT AE-shaped, not schematron-validated.** This is written into the PINT notes, to be fixed in 4.3.

**Problems → cause → fix:**
1. Symptom: the validator passed **2,900 checks with 0 errors on the first run**, which is suspicious after 0.5a.
   Fix: a **mutation test**. I broke 3 things on purpose (MLS RE→AP, a CSV running balance, a camt amount). The validator caught all 3 (5 errors, in the right files and records), and regenerating restored 0.
   Lesson: a check you have never seen fail isn't proven yet.
2. Symptom: after adding "trusted file" comments, the validator crashed with `KeyError: 'OPBD'`.
   Cause: my text replacement put the `# noqa` comment in the **middle** of a line, so `.find("...Stmt")` became part of the comment and the parser read the wrong element.
   Fix: split it into two lines. A crash, rather than a silent pass, is what exposed it.
3. Symptom: the sandbox +1 week run left 2 validator errors.
   Cause: redate still had no "Month D" rule. In 0.5a I had fixed the two values by hand, not the tool.
   Fix: added the rule and a regression test. Also handled "May", which is both the short and the full month name.
4. Symptom: the dry run showed `bank_export_2026-10-27.csv -> 2026-11-03.csv` while `2026-11-03.csv` still existed.
   Cause: renaming in ascending order collides when moving dates forward.
   Fix: rename newest-first when moving forward (oldest-first when moving back), generalised to every `<prefix>_YYYY-MM-DD.<ext>` bank file.
5. Symptom: Bash kept mangling regex backslashes and non-ASCII text in heredocs.
   Fix: bigger edits now go in a patch script file in the scratchpad, or use the Edit tool.

**Findings / lessons:**
- **A sandbox "time travel" run is the best integration test for data tooling.** It found two bugs that neither the unit tests nor the validator (on today's data) could. It's now a CI test.
- Writing the Arabic emails surfaced a product requirement: payer texts often have **no invoice number** ("ALRAHMA FOODSTUFF", "PAYMENT"). The remittance email is then the only evidence, so email facts must feed the matcher (BLUEPRINT §8.3 already says so).

**Proof:**
- validator: `2900 checks: 0 errors, 2 warnings`;
- mutation test: 3 of 3 caught;
- `make check` green (15 corpus tests, mypy strict on 8 files), including the time-travel test.

**Blueprint/plan changes:** BLUEPRINT §19 (`defusedxml`); PINT notes §7b; CLAUDE.md demo-data section; STRUCTURE.md.

**Interview line:** "I don't trust a validator I haven't seen fail, so I mutation-tested it. And I proved the demo data can move to any 'today' with a CI test that re-dates a copy and re-validates it. That test found two bugs the unit tests missed."

## #007 · Phase 0.6 · Compose `core` profile · 11 Nov 2026

**Goal:** one command (`make up`) starts the laptop stack the backend needs from phase 1.1 on: Postgres + pgvector, Redis, Temporal and S3 storage. Every service is healthy, and the database roles follow least privilege.

**What we built** (branch `phase/0.6-compose`):
- `deploy/compose/docker-compose.yml`, profile `core`:
  - Postgres 18 + pgvector 0.8.7 on host port **5433**;
  - Redis 8.10.3 (no persistence; it's a cache);
  - the Temporal 1.10.0 CLI dev server (SQLite file on a volume, UI on 8233);
  - RustFS 1.0.5 as the S3 stand-in (ADR-022).
  - Each service has a healthcheck and a `mem_limit`.
- `deploy/compose/postgres/init/01-roles.sh` creates the `cashflow` database, `cashflow_migrator` (owns everything) and `cashflow_app` (NOSUPERUSER, **NOBYPASSRLS**, no DDL). It also creates the `vector` and `pg_trgm` extensions and the default privileges, so the app gets row rights on every table the migrator creates later.
- `scripts/make_env.py` (`make env`) writes `.env` with random local secrets, once. Makefile targets: `up` (`--wait` for healthchecks), `down`, `ps`, `logs`, `reset`.
- **ADR-022: MinIO → RustFS**, because MinIO stopped publishing community images in Oct 2025.

**Problems → cause → fix:**
1. Symptom: `make up` failed with "container cashflow-temporal-1 is unhealthy". The log said `unable to create SQLite admin DB: unable to open database file (14)`.
   Cause: the Temporal image runs as uid 1000 (`temporal`). The volume was mounted on `/data`, which doesn't exist in the image, so Docker created it **owned by root**. Docker copies a folder's owner into a new named volume only when that folder already exists in the image.
   Fix: mount the volume on `/home/temporal`, which exists and belongs to `temporal`, and point `--db-filename` there. Deleted the old root-owned volume.
   Lesson: "permission denied" inside a container is nearly always *uid of the process vs owner of the mount*. Check `id` and `ls -ld` first.
2. Symptom: the `s3` service showed as "Healthy" in `--wait` output, but `docker compose ps` showed no health state.
   Cause: it had **no healthcheck**. `--wait` treats a container without one as ready as soon as it runs, so the stack would have looked fine even with storage still booting.
   Fix: checked that the image has `curl` and that `/health/ready` returns 200, then added the healthcheck.
3. Symptom: the RustFS console at `http://localhost:9001/` returned **403 AccessDenied** (an S3 XML error).
   Cause: in RustFS 1.0 the console is served at **`/rustfs/console/`**. The bare path is handled like an S3 request without credentials.
   Fix: documented the real URL (BLUEPRINT §2.2, compose comment).
4. Wrong claim found in review: ADR-022 said Azure Blob is reachable "through its S3-compatible path". Azure Blob has **no native S3 API**. Corrected: the Azure deployment needs a storage adapter behind the same interface, or an S3 proxy.

**Decisions made (and why):**
- **The Temporal CLI dev server, not the full cluster:** one process, about 54 MB. The full server (with its own Postgres, Elasticsearch and UI) is for the cloud phases.
- **Redis without persistence:** it only holds caches, rate limits and locks, all safe to lose. That saves RAM and disk.
- **`mem_limit` on every service:** an 8 GB laptop must fail one container, not freeze Windows.
- **Extensions created by the superuser at init**, so migrations never need superuser rights.

**Proof** (11 Nov 2026, Docker Desktop 29.2.0, 6.2 GB / 2 CPUs given to Docker):
```
NAME                  STATUS                    PORTS
cashflow-postgres-1   Up 58 seconds (healthy)   0.0.0.0:5433->5432/tcp
cashflow-redis-1      Up 58 seconds (healthy)   0.0.0.0:6379->6379/tcp
cashflow-s3-1         Up 7 seconds (healthy)    0.0.0.0:9000-9001->9000-9001/tcp
cashflow-temporal-1   Up 7 seconds (healthy)    0.0.0.0:7233->7233/tcp, 0.0.0.0:8233->8233/tcp

NAME                  MEM USAGE / LIMIT
cashflow-s3-1         21.91MiB / 384MiB
cashflow-temporal-1   53.83MiB / 512MiB
cashflow-redis-1      5.316MiB / 192MiB
cashflow-postgres-1   41.79MiB / 512MiB      (total ≈ 123 MiB idle)
```
Database roles, tested from the laptop over port 5433 as each role:

| Test | Result |
|---|---|
| Server on 5433 | Docker Postgres 18.6, not the native one |
| `cashflow_app` flags | not superuser, **no BYPASSRLS**, no CREATEDB / CREATEROLE |
| Owners | DB and `public` schema owned by `cashflow_migrator` |
| Extensions | `vector` 0.8.7, `pg_trgm` 1.6 |
| App runs `CREATE TABLE` | `permission denied for schema public` ✅ |
| Migrator creates a table → app inserts/selects | works (default privileges) ✅; app `DROP TABLE` → `must be owner` ✅ |
| Wrong password | `password authentication failed` ✅ |

Other checks:
- Redis `PONG`.
- Temporal UI :8233 → 200. A namespace created before `restart temporal` was still there after it, so the volume really persists.
- RustFS console `/rustfs/console/` → 200.
- S3 API with the `.env` keys: create bucket → put → get (SHA-256 equal) → delete. Wrong keys → `InvalidAccessKeyId`.
- `make check` green.

**Blueprint/plan changes:** BLUEPRINT §2.2 (RustFS console path), ADR-022 (Azure Blob wording), TOOLS.md, BUILD_GUIDE 0.6/1.7, lessons (MinIO → RustFS).

**Interview line:** "My stack said 'healthy' while one service had no healthcheck at all. `--wait` counts a running container as ready. So now every service has a real readiness probe, and I proved the roles with negative tests: the app role can't create tables and can't bypass row-level security."

## #008 · Phase 1.1 · FastAPI skeleton · 11 Nov 2026

**Goal:** the API process with the plumbing every later phase relies on: settings that fail fast, JSON logs with a trace_id, one error format, and health endpoints that a load balancer and Kubernetes can trust.

**What we built** (`backend/src/cashflow/`; all boilerplate, written by Claude and explained):
- `config.py`: every BLUEPRINT §3 setting in one pydantic-settings class.
  - Secrets are `SecretStr`. `KEY=` in `.env` counts as missing (`env_ignore_empty`).
  - `load_settings()` stops the process with **one message listing every problem**: names and reasons, never values.
  - Rules: the app refuses to connect as `postgres` or `cashflow_migrator`, because RLS wouldn't protect tenants then. Prod needs `KMS_KEY_ID` and `LLM_MODE=live` and rejects `LOCAL_MASTER_KEY`.
- `observability/context.py` + `logs.py`: ContextVar-bound fields (trace_id, span_id, request_id; tenant_id and user_id later) and a JSON-lines formatter. Uvicorn's own logs go through it too.
- `api/middleware.py`, a pure ASGI middleware (not `BaseHTTPMiddleware`, which buffers streams and hides ContextVars):
  - continues a valid W3C `traceparent`, or starts a new trace;
  - accepts only a safe `X-Request-ID`, and echoes it on every response;
  - writes one access line per request, without the query string;
  - turns an unhandled exception into a bare 500 and logs the stack trace.
- `api/problems.py`: RFC 9457 problem+json for 404/405/422/domain errors (`ProblemError`). A 422 never echoes the input.
- `api/health.py`: `/healthz` checks nothing outside the process. `/readyz` runs Postgres `SELECT 1` and Redis `PING` concurrently, with a 2 s timeout each, and returns 503 + `Retry-After` naming the failing check.
- `main.py`: `create_app(settings, readiness_checks)` factory with a `lifespan` that creates and closes the engine and Redis pool. CORS from `CORS_ORIGINS`.
- Makefile: `make api`, `make test` (no Docker), `make test-int` (real stack).
- Tests: **35 unit/API + 2 integration**.

**Decisions made (and why):**
- **App factory + `--factory`:** importing `cashflow.main` reads no environment, so tests build apps with their own settings and CI needs no `.env`.
- **Readiness checks only what the API uses today.** Temporal joins in 2.3, when the API starts workflows. Checking a dependency you don't use makes a pod "unready" for nothing, and a shared dependency in readiness can take the whole fleet out at once.
- **Liveness checks nothing external:** a database blip must not make Kubernetes restart every pod.
- **The 500 is produced in our middleware**, not by a FastAPI `Exception` handler. Starlette runs that handler in its outermost layer, after our middleware has already exited, so the response would lose the request ID and the log line would lose the trace_id.
- **Temporal is not in `/readyz` yet**, so BLUEPRINT §11.2 and systemdesign were updated to say when it joins.

**Problems → cause → fix:**
1. Symptom: after `uv add`, `test_main_shows_version` failed: `'module' object is not callable`.
   Cause: `uv init` had put a placeholder `main()` in `cashflow/__init__.py`. Once the real `cashflow/main.py` module was imported, the module replaced the function on the package.
   Fix: removed the placeholder and its test (nothing used it).
2. Symptom: a `StarletteDeprecationWarning`: "Using httpx with starlette.testclient is deprecated; install httpx2".
   Cause: Starlette 1.10 moved to `httpx2`, the Pydantic team's successor to httpx.
   Fix: checked the Starlette source and PyPI, then switched the dev dependency to `httpx2` 2.16.0. Tests now pass with `-W error::DeprecationWarning`.
3. Symptom: the integration "outage" test crashed with `'str' object has no attribute 'get_secret_value'`.
   Cause: **my test**. `model_copy(update=...)` skips validation, so a plain string replaced a `SecretStr`.
   Fix: pass `SecretStr(...)`, with a comment.
4. **A mutant survived** (see the proof). Removing the ContextVar reset broke no test. The concurrent-requests test can't see it, because each asyncio task copies the context. The real risk is a worker handling many jobs in **one** task, where job 2 would log job 1's tenant_id.
   Fix: `test_log_context.py` (sequential jobs in one task, nesting, reset on exception, read-only fields). The same mutant now fails 4 tests.
5. Uvicorn adds a `color_message` field (terminal colour codes) to its records. Excluded from the JSON.
6. Symptom: the pre-commit **gitleaks** hook blocked the commit: `generic-api-key` in `tests/conftest.py`.
   Cause: the fake `LOCAL_MASTER_KEY` in the test fixtures was random-looking base64 (entropy 4.6), which is exactly what a real key looks like.
   Fix: made the value obviously fake (`base64(bytes(32))`, 32 zero bytes) instead of adding an allowlist entry, which would weaken the scanner for everyone.
   Lesson: test secrets should *look* fake, not just *be* fake.

**Proof** (`make api` against the `core` stack, 11 Nov 2026):
```
$ curl -i localhost:8000/readyz -H 'x-request-id: proof-1'
HTTP/1.1 200 OK
x-request-id: proof-1
{"status":"ready","checks":{"postgres":"ok","redis":"ok"}}

$ curl localhost:8000/invoices -H 'traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'
{"type":"about:blank","title":"Not Found","status":404,"trace_id":"4bf92f3577b34da6a3ce929d0e0e4736"}

$ docker stop cashflow-redis-1; curl localhost:8000/readyz
{"type":"about:blank","title":"Not ready","status":503,"detail":"A dependency is unavailable",
 "checks":{"postgres":"ok","redis":"fail"},"trace_id":"f396dd70..."}   [HTTP 503 in 0.01 s]
$ docker start cashflow-redis-1; curl localhost:8000/readyz        → 200 ready again

log: {"level":"WARNING","msg":"readiness check failed","trace_id":"f396dd70...","check":"redis",
      "error_type":"ConnectionError",...}  then the access line with the same trace_id, status 503
```
More proof:
- `make test`: 35 passed (incl. 100 concurrent requests, each seeing only its own trace_id).
- `make test-int`: 2 passed (real ready + real outage).
- Mutation test: 5 mutants (leaky readiness body, 422 echoing a password, re-raised crash, missing context reset ×2). All caught after the fix in problem 4.

**Blueprint/plan changes:** BLUEPRINT §2.1 (start command), §11.2 (`/readyz` scope), §18.1 (error rules), §18.2 (log fields, traceparent, X-Request-ID); systemdesign health line; TOOLS.md versions.

**Interview line:** "My readiness probe has a 2-second timeout per dependency, so a hung Redis gives a 503 in milliseconds instead of a hung probe. Liveness checks nothing outside the process, so a database blip can't make Kubernetes restart the whole fleet. And I mutation-tested the logging context: a missing reset passed every test until I wrote one for a worker that handles many jobs in one task."

## #009 · Phase 1.2 · Schema v1 (Alembic) · 12 Nov 2026

**Goal:** the first 17 tables, with the database itself enforcing tenant safety and the money rules, and a migration that can be undone.

**What we built** (`backend/src/cashflow/db/`):
- `base.py`:
  - the naming convention (`pk_`, `fk_`, `uq_`, `ix_`, `ck_`);
  - the column types `Money` NUMERIC(18,2), `Score` NUMERIC(4,3), `UsdCost`, `Currency`, `Timestamp` (timestamptz);
  - `db_enum()` (text + CHECK, not a Postgres ENUM);
  - `uuidv7()` primary keys (Postgres 18 built-in);
  - the building blocks `TenantFk`, `CreatedAt`, `UpdatedAt`.
- `models/` (access, customers, cash, ledger): tenants, users, approval_limits, refresh_tokens, idempotency_keys, customers, contacts, invoices, invoice_lines, ar_tasks, bank_statements, bank_lines, payment_allocations, approvals, audit_log, outbox, inbox. Every link between tenant tables is a composite `(tenant_id, x_id)` FK.
- Migration `0001_schema_v1`: **17 tables, 63 indexes, 62 CHECK constraints, 29 foreign keys**.
- Alembic runs as `cashflow_migrator`. No URL in `alembic.ini`; `-x db=test` targets `cashflow_test`. Post-write hooks run ruff format, then ruff fix. `make db-upgrade / db-downgrade / db-revision / db-sql`.
- `cashflow_test` database: `create-db.sh`, idempotent, also used by the init script. A fresh-volume init was verified in a throwaway container.
- Tests:
  - `test_schema_conventions.py`: 146 checks over `Base.metadata`, no DB needed. tenant_id everywhere, `UNIQUE(tenant_id, id)`, composite FKs, every FK indexed, no float, timestamptz, constrained statuses.
  - `test_migrations.py`: up → down → up, and "the database matches the models".
  - `test_constraints.py`: 11 tests against real Postgres.
- CI: a new **integration** job starts Postgres + Redis from the same compose file and runs `make test-int`.
- **Exam mode** (the user's choice): Claude built the models too. The user's closed-book exam is `docs/learn/exams/1.2_SCHEMA_V1.md`; the tracker is `docs/learn/exams/README.md`.

**Decisions made (and why):**
- **Composite FKs everywhere between tenant tables:** even with a bug, a row can't point at another tenant's row. Proven by a test, not just claimed.
- **CHECK, not ENUM:** values can be added *and removed* with a one-line migration.
- **uuidv7:** time-ordered keys keep inserts at the end of the B-tree.
- **No FK on `approvals.subject_id`:** it's polymorphic (it points at different tables by `subject_type`). The approval service checks it exists.
- **`refresh_tokens.replaced_by` uses NO ACTION, not SET NULL:** SET NULL on a composite FK would also null `tenant_id`.
- **Outbox poller index is partial** (`WHERE dispatched_at IS NULL`): it holds only the pending rows, so it stays tiny.
- **`audit_log`: `UNIQUE(tenant_id, prev_hash)`:** two rows can't claim the same predecessor (no fork in the chain).
- Open question for 1.3: `outbox`, `inbox` and `audit_log` carry `tenant_id` and get RLS, but the poller reads every tenant's events. Answer in 1.3.

**Problems → cause → fix:**
1. **A CHECK constraint let NULL through** (found by `test_constraints.py`, not by review). Symptom: a `credit_note` approval limit with **no amount** was accepted.
   Cause: SQL's three-valued logic. `max_amount > 0` is NULL when the amount is NULL, `false OR NULL` is NULL, and **a CHECK only rejects FALSE**.
   Fix: `... AND max_amount IS NOT NULL AND max_amount > 0`, then audited every other CHECK on a nullable column (all handle NULL explicitly).
   Lesson: in a CHECK, think about NULL on purpose; test the NULL case.
2. **`.gitignore` silently hid the drafting guide.** Symptom: `git mv` said "not under version control".
   Cause: the generic Python pattern `build/` matched `docs/learn/build/`. The earlier WIP commit had "pushed everything" except that file.
   Fix: moved it to `docs/learn/exams/` and checked that nothing else is silently ignored (`git status --ignored`).
   Lesson: after adding a folder, check `git check-ignore` before saying "it's on GitHub".
3. Symptom: the first migration-generation hook reported 143 ruff errors.
   Cause: the auto-fix hook ran *before* the formatter.
   Fix: format first, then fix. One long SQL string remained, so `E501` is allowed only in `migrations/versions/`.
4. Symptom: `docker exec ... /usr/local/bin/...` failed with `C:/Program Files/Git/usr/local/bin/...`.
   Cause: Git Bash rewrites Linux-looking paths.
   Fix: `MSYS_NO_PATHCONV=1`.
5. Symptom: CHECKPOINT got an invisible backspace character.
   Cause: `\b` in a Python string (the same trap as phase 0.4).
   Fix: replaced it, and doc patches now avoid backslash escapes.
6. Symptom: during the 1.2 setup the laptop ran low on memory, and a background CI watcher was killed.
   Rule since then: heavy commands run one at a time; only Postgres was started for this phase.

**Proof** (12 Nov 2026):
- Convention tests: `146 passed, 4 skipped` (the 4 tables with a natural key have no `id`).
- `test_migrations.py` + `test_constraints.py`: **13 passed**, against Postgres 18.6. They include:
  - open_amount below 0 or above the total → `ck_invoices_open_amount_range`, also on UPDATE;
  - 0.30 − 0.10 − 0.20 = exactly 0.00;
  - an invoice pointing at **another tenant's customer** → `fk_invoices_tenant_id_customer_id`;
  - the same bank file twice → `uq_bank_statements_tenant_id_file_sha256`;
  - status `'payed'` → `ck_invoices_invoice_status`;
  - a `paid` invoice with money still open → rejected;
  - a money approval limit without an amount → rejected.
- Mutation test of the checks, done during the setup (5/5 caught): a plain FK, a missing index, a float column, model drift, an incomplete downgrade.
- Dev DB: `make db-upgrade` → 17 tables. The app role can SELECT/INSERT/DELETE, but `ALTER TABLE` → `must be owner of table invoices`.

**Blueprint/plan changes:** §4.4 (uuidv7, `UNIQUE(tenant_id, id)`, types, CHECK not ENUM, naming, `cashflow_test`); §5.3 (contacts language and lower-case emails, invoice_lines precision); §5.4 (`connection_id` arrives in 1.6); §5.7 (audit `prev_hash` rules, outbox partial index). CLAUDE.md + BUILD_GUIDE: exam mode.

**Interview line:** "A CHECK constraint of mine accepted bad data, because `NULL > 0` is NULL and a CHECK only rejects FALSE. A database test caught it, not a code review. Since then every CHECK on a nullable column handles NULL explicitly, and tenant isolation is proven by a test that tries to link an invoice to another tenant's customer."

## #010 · Phase 1.3 · RLS tenancy · 12 Nov 2026

**Goal:** the database itself keeps tenants apart. A query that forgets `WHERE tenant_id = ...` still returns only the current tenant's rows. With no tenant set, it returns nothing.

**What we built:**
- Migration `0002_rls_tenancy`, written by hand (Alembic can't generate policies):
  - every tenant table gets `ENABLE` + `FORCE ROW LEVEL SECURITY` and one `tenant_isolation` policy (USING + WITH CHECK on `NULLIF(current_setting('app.tenant_id', true), '')::uuid`);
  - 16 tables, plus `tenants` itself (policy on `id`);
  - `platform_list_active_tenants()`: SECURITY DEFINER, fixed `search_path`, owned by `cashflow_lookup`, with column-level grants (`id, slug, status`) and EXECUTE for the app role only.
- Role **`cashflow_lookup`** (NOLOGIN, BYPASSRLS): `deploy/compose/postgres/create-lookup-role.sh`, called by the init script; idempotent. The migrator is a member `WITH INHERIT FALSE, SET TRUE`.
- `cashflow/tenancy/context.py` → `tenant_transaction(sessionmaker, tenant_id)`:
  - begin, then `set_config('app.tenant_id', id, true)`, then yield;
  - rejects a non-UUID;
  - binds `tenant_id` into the log context.
- `cashflow/tenancy/lookups.py` → `list_active_tenants()`. `main.py` now has `app.state.sessionmaker`.
- `tests/integration/test_rls.py`: **13 tests as the app role**. The 1.2 constraint tests now set the tenant before writing (FORCE binds the migrator too).
- Exam 1.3: `docs/learn/exams/1.3_RLS.md`.

**Decisions made (and why):**
- **FORCE RLS everywhere**, so the owner is bound too. The price: seeds and tests must set a tenant as well. That's fine; it's the same rule for everyone.
- **A dedicated BYPASSRLS role owns the lookup functions.** BLUEPRINT §4.3 said "owned by the migrator", but with FORCE such a function sees **0 rows**. Giving the *app* BYPASSRLS would defeat the point. `INHERIT FALSE` means being a member doesn't hand out the bypass. (BYPASSRLS is a role attribute and is never inherited anyway.)
- **`NULLIF(..., '')`:** after a transaction-local setting ends, the variable still exists on that connection as `''`, and `''::uuid` raises an error. NULLIF turns it into NULL, so the result is 0 rows.
- **`set_config(..., true)` instead of `SET LOCAL`:** the same effect, but it accepts a bind parameter (no string building, no SQL injection).
- **Outbox poller (the 1.2 open question):** it reads across tenants only through two SECURITY DEFINER functions (`outbox_claim_batch`, `outbox_mark_dispatched`), built with the poller. Never with a bypassing app role.
- New open question 11: can managed Postgres (RDS, Azure Flexible Server) create a BYPASSRLS role? To verify in the cloud phase, with a fallback written down.

**Problems → cause → fix:**
1. **A design bug in the spec**, found before any code ran. The BLUEPRINT had the lookup functions owned by the migrator, which FORCE makes useless. Fix: the `cashflow_lookup` role; §4.1/§4.3 corrected.
2. `DROP FUNCTION` in `downgrade()` would fail: with `INHERIT FALSE` the migrator doesn't count as the owner. Fix: `SET LOCAL ROLE cashflow_lookup` around the drop.
3. **All 26 tests passed on the first run**, so we ran a mutation test (5 mutants, each re-migrating the test DB):
   - FORCE missing on one table → the generic "every table protected" test failed (the only test that can see it, since the app isn't the owner);
   - no NULLIF → 3 tests failed (an error instead of 0 rows);
   - `WITH CHECK (true)` → the cross-tenant write test failed;
   - session-wide `set_config(..., false)` → the pool-leak and fail-closed tests failed;
   - RLS not enabled on `customers` → the test cleanup's `DELETE FROM customers` tried to delete **the other tenant's customers too**. Only the composite FK stopped it.

   That last one is the "forgotten WHERE" accident RLS exists for, demonstrated for real.
4. The mutant runs left 21 test tenants in `cashflow_test` (failed teardowns). Tests still passed, because RLS hides them. Cleared with `TRUNCATE tenants CASCADE`.

**Proof** (12 Nov 2026, Postgres 18.6, as `cashflow_app`):
```
test_no_tenant_set_sees_zero_rows                         ✅
test_each_tenant_sees_only_its_own_rows                   ✅
test_cannot_write_a_row_into_another_tenant               ✅
test_cannot_move_a_row_to_another_tenant                  ✅
test_cannot_change_or_delete_another_tenants_rows         ✅
test_tenant_does_not_leak_through_the_connection_pool     ✅  (same backend pid, 0 rows)
test_committing_inside_the_block_fails_closed             ✅
test_app_role_cannot_switch_rls_off                       ✅  (ALTER → must be owner; row_security=off → error)
test_every_tenant_table_has_rls_forced_and_a_policy       ✅  (17 tables)
test_platform_lookup_lists_active_tenants_only            ✅
test_lookup_function_is_narrow_and_hardened               ✅
test_tenant_id_must_be_a_uuid_not_a_string                ✅
test_log_lines_inside_the_block_carry_the_tenant          ✅
```
More proof: 26/26 integration tests (RLS + constraints + migrations); mutation test 5/5 caught; dev DB upgraded to `0002`.

**Blueprint/plan changes:** §4.1 (`cashflow_lookup`), §4.2 (NULLIF, FORCE binds the owner, `set_config`), §4.3 (owner, hardening, the outbox functions), §22 (Q8 closed, Q11 added). Lesson 05c Scene 8 corrected (UUID, `set_config`, fail-closed proof).

**Interview line:** "Tenant isolation is enforced by Postgres, not by our WHERE clauses. I proved it with 13 tests as the real app role, and mutation-tested them. Turning RLS off on one table made my own cleanup code try to delete another tenant's customers; only a composite foreign key stopped it. That's exactly the accident RLS prevents."

---

## #011 · Phase 1.4a · Login, tokens, roles, login limits · 14 Nov 2026

**What was built** (`backend/src/cashflow/auth/`, `api/auth.py`, `api/deps.py`, migration `0003`):
- ES256 key pair (`make keys` → `var/keys/`, git-ignored); `kid` = RFC 7638 thumbprint; public keys at `/.well-known/jwks.json`.
- Access tokens: PyJWT 2.15, 15 minutes, every claim required, algorithm fixed by the verifier.
- Login with tenant slug + email + password; Argon2id (64 MiB, t=3, p=4); weak old hashes upgraded at login; NIST length policy (15–128).
- Refresh tokens: 32 random bytes in an HttpOnly, Secure, SameSite=Strict cookie on `/api/v1/auth`; only SHA-256 stored; rotation with a `FOR UPDATE` lock; reuse → the whole family revoked; a refresh picks up role changes and refuses deactivated or locked users.
- Logout revokes the family (idempotent).
- Lookups `auth_find_local_user(slug, email)` and `auth_find_refresh_token(hash)`, owned by `cashflow_lookup` with column-level grants; `users.locked_at`.
- The permission matrix as data (`auth/permissions.py`) + `require(Permission.X)`; `TenantSession` commits **before** the response is sent (`Depends(scope="function")`).
- Login limits L1–L3 in Redis (one atomic Lua counter); IPv6 counted per /64; fail closed (503) without Redis.

**Decisions:**
- Rate-limit numbers agreed against Auth0, OWASP, NIST 800-63B, GitHub and Stripe (BLUEPRINT §12.3, §17); token bucket for the API limits (1.4b).
- **Login names the company.** `users.email` is unique only per tenant, so email-only login could match two people. A company code now, a subdomain later (the Slack/Atlassian pattern).
- PyJWT over joserfc (1.8.0 was 11 days old).
- Phase 1.4 split into 1.4a (this) and 1.4b (approvals + API limits) so each PR can be studied.

**Problems → cause → fix:**
1. **A spec gap:** login by email alone with per-tenant unique emails. Found while writing the lookup; fixed in §4.3/§5.1/§11 before any code depended on it.
2. A probe route answered 422 "query.principal missing": with `from __future__ import annotations`, FastAPI couldn't resolve a string annotation that used a loop variable. Fix in the test: the dependency as a default value.
3. A refresh test got 401 for the wrong reason: Python's cookie jar doesn't send a manually set cookie to the dot-less host `testserver`, so the API saw *no* cookie. Fix: send the `Cookie` header explicitly, and every "refused" assertion now also checks that the cookie was cleared, which only the real check does.
4. **Mutation test: 8 of 11 caught at first.** Survivors:
   - widening `algorithms` to HS256/none: PyJWT itself still refuses those with an EC key (defence in depth; nothing to fix);
   - `check()` failing open without Redis: the other limiter calls still failed closed, so the test passed by luck → a direct test of all three calls;
   - refresh keeping the old role: `/me` reads the role from the DB → the test now reads the role inside the new token.

   After the fixes, both real survivors are caught.

**Proof** (14 Nov 2026, Postgres 18.6 + Redis 8.10, as `cashflow_app`):
```
unit + API: 284 passed (forged tokens: alg=none, HS256-with-public-key, foreign key,
            edited payload, unknown kid, missing claims; role x permission over HTTP;
            passwords; IPv6 /64)
integration: 47 passed (19 new auth flows):
  login sets an HttpOnly/Secure/SameSite=Strict cookie, no-store            ✅
  same email in two tenants logs into the right one                         ✅
  wrong password / unknown email / unknown tenant / deactivated = one 401  ✅
  refresh rotates; a replayed old token revokes the whole family            ✅
  role change picked up at refresh; deactivated user can't refresh          ✅
  L1: 5 failures lock (IP, email) only; L2: 31st try → 429; IPv6 /64       ✅
  L3: 100 failures → users.locked_at (survives a Redis flush) → 403        ✅
  Redis down → login 503 (fail closed)                                      ✅
  lookups return only their columns                                         ✅
mutation test: 11 mutants; all caught after 2 test fixes (1 equivalent)
```

**Not built yet (said honestly):** the audit row `login_locked` (needs the audit log, 1.5); emailing the user and admins on a lock (needs outbound email); tenant creation / `platform_users`; password reset and the admin unlock endpoint (with the users endpoints); L4 and the API limits (1.4b).

**Interview line:** "Login is limited three ways: per IP and email, per IP, and per account, because each one alone has a hole. A per-email lock alone lets an attacker lock anyone out; a per-IP limit alone loses to a botnet. Refresh tokens rotate, and a replayed one revokes the whole family. I mutation-tested it: one test was passing for the wrong reason, and I fixed it."

---

## #012 · Phase 1.4b · Approvals + API rate limits · 14 Nov 2026

**What was built:**
- `auth/approvals.py`: the §7 algorithm. Limits per role and action; one final approval within your limit; step 1 + `awaiting_controller` above it; maker–checker; two small limits never add up; above every limit → `needs_manual_action` + an `ar_tasks` row; reject rules; an outbox event per decision; `seed_default_limits()`.
- `api/approvals.py`: `POST /proposals/{id}/approve|reject` (Idempotency-Key required), `GET/PUT /approval-limits`; `GET /me` lists the caller's limits.
- `api/idempotency.py`: stored responses, `422` for a reused key, an advisory lock for simultaneous double-clicks.
- `events/outbox.py`: the first outbox writer (ADR-006).
- `ratelimit.py`: a token bucket in one Lua script (Redis `TIME`, idle expiry) for A1–A5 and L4; `429` + `Retry-After` + `RateLimit-*` headers; fail open.
- Migration `0004`: `payment_allocations.status` gains `needs_manual_action`.

**Decisions:**
- **A spec gap, closed:** §7 rule 3 sent an item above every limit to a manual task, but a proposal had no status for "left the queue". Added `needs_manual_action` (the name disputes already use).
- The step-1 approver retrying gets `403 maker-checker` (clearer than the generic `409 already-decided`).
- Reject needs a limit row; at step 2 the limit must cover the amount.
- Subjects as small adapters: payment proposals now; credit notes and messages join with their tables. No placeholder adapters.
- Outbox partition key `{tenant id}:{subject id}` (the tenant slug can change; the id can't).

**Problems → cause → fix:**
1. Migration 0004 failed: `constraint "ck_payment_allocations_ck_payment_allocations_allocation_status" does not exist`. The naming convention prefixed an already-full name. Fix: `op.f(NAME)` marks it final.
2. The database refused my own test data: an `applied` allocation without `applied_at` (the 1.2 CHECK at work). The test now uses an `approved` item.
3. "The 301st request is refused" failed: while 300 calls ran, the bucket refilled (5 tokens/s), so a few more were rightly allowed. The test now allows for the time that passed. The bucket was right; my test was not.
4. A test helper named `test_settings` would have been collected by pytest as a test. Renamed.
5. **Mutation test: 12 of 13 caught at first.** The survivor: removing the capacity cap on refills. No test checked that a quiet bucket stops at its capacity, so a user idle for an hour could have fired thousands of requests at once. Added the test; now 13/13.

**Proof** (14 Nov 2026):
```
unit + API: 289 passed
integration: 82 passed (24 approvals, 13 rate limits, 19 auth, RLS, constraints, migrations)
  25,000.00 → final at step 1 · 25,000.01 → awaiting_controller, needs_role controller   ✅
  Al Noor 78,500 (2 invoices): Priya step 1 → Priya again 403 maker-checker →
    Noura (analyst) 403 "78,500.00 AED > 25,000.00 AED for analyst" → Omar final       ✅
  400,000 → needs_manual_action + ar_tasks(manual_action); then 409 for everyone       ✅
  viewer 403 forbidden · tenant_admin 403 until the tenant gives it a limit             ✅
  reject at step 1 by an analyst; at step 2 only a covering limit                       ✅
  same key twice → stored answer; same key + other body → 422; no key → 400            ✅
  double-click at the same moment → one approval; two people at once → 200 + 409      ✅
  another tenant's proposal → 404; a forged tenant in the token → 404                   ✅
  bucket: burst 300 + refill only; 10 at an edge, never 20; capped after idle           ✅
  A1 per user (headers count down), A2 per tenant, A3/A4, A5 per IP, L4 per user       ✅
  Redis down → API still answers (fail open)                                            ✅
mutation test: 13 mutants, all caught after 1 new test
```

**Not built yet (said honestly):** the audit rows (1.5); notifying the controllers (the notifications consumer, M2); the proposals queue endpoints (`GET /bank-lines`, 1.8); credit-note and message subjects (M2); per-tenant limit overrides (a plan feature); the `rate_limit_unavailable_total` metric (with Prometheus).

**Interview line:** "Approvals are enforced in the API inside one locked transaction: per-role limits per action, a second person above the analyst limit, and two small limits can never add up to a big one. Above every limit it leaves our app as a manual task. A double-click acts once, thanks to idempotency keys with an advisory lock. Rate limits are token buckets in a Lua script; mutation testing found that I wasn't testing the capacity cap, so I added that test."

---

## #013 · Phase 1.5 · Hash-chained audit log · 15 Nov 2026

**What was built:**
- `audit/log.py`: `append()` (per-tenant advisory lock → latest hash → canonical JSON → SHA-256 → insert, in the caller's transaction), `verify_chain()` (walks the tenant's rows in batches of 1,000, names the first broken row and why), `ChainReport` with the head hash.
- Migration `0005`: the app role loses UPDATE/DELETE/TRUNCATE on `audit_log`; triggers refuse UPDATE/DELETE (per row) and TRUNCATE (per statement) for everyone, the owner included.
- `GET /api/v1/audit` (newest first, cursor) and `GET /api/v1/audit/verify` (controller, tenant_admin).
- Audit rows now written by: login, the L3 lock, refresh-token reuse, approval decisions (approve / step 1 / reject / manual action), approval-limit changes (before + after).
- Test helpers `as_owner()` and `purge_audit()`: the insider's view, and test cleanup (the app can't delete audit rows, by design).

**Decisions:**
- **Three layers, each against a different person:** grants stop the app, the trigger stops the owner by accident, the chain catches an owner who switched the trigger off on purpose.
- The hash covers every column except `seq` (not known before the insert; the order is in the chain itself). `occurred_at` is set in Python, in UTC with microseconds, exactly as Postgres stores it, so a hash can always be recomputed.
- Amounts in `details` are strings, never floats, so rounding can't change a hash.
- **An honest limit, tested:** an insider who recomputes every row after the edited one leaves a chain that verifies. Only a copy of the head hash outside their reach shows it. That is the S3 audit archive (later); the test `test_a_rewritten_tail_needs_an_external_anchor` documents it.

**Problems → cause → fix:**
1. Test cleanup broke as soon as logins wrote audit rows: tenants can't be deleted while audit rows point at them, and nobody may delete audit rows. Fix: a test-only `purge_audit()` that runs as the owner and switches the trigger off for one transaction (offboarding a real tenant will be the same, as a runbook).
2. The shell heredoc broke twice on long multi-line patches (`unexpected EOF while looking for matching`). Fix: write such patch scripts to a file first.
3. **All 16 new tests passed on the first run**, so a mutation test (8 mutants, the migration ones re-applied to the test DB): all 8 caught. Removing the per-tenant lock was caught because `UNIQUE(tenant_id, prev_hash)` refused the fork; the lock turns that error into waiting.

**Proof** (15 Nov 2026, Postgres 18.6, as `cashflow_app` and as the owner):
```
chain from 64 zeros; each row points at the one before; head hash reported      ✅
Arabic details survive the round trip                                           ✅
20 parallel writers → one unbroken chain; two tenants → two chains (RLS)       ✅
app role: UPDATE / DELETE / TRUNCATE → permission denied                        ✅
owner with the trigger on: UPDATE / DELETE / TRUNCATE → "append-only"           ✅
owner switches the trigger off and edits row 2 of 4 → verify: broken at row 2,
  "the row's content was changed", 1 row checked before it                      ✅
deleted row → broken at the next row (prev_hash mismatch)                       ✅
edit + recomputed hash → still broken at the next row                           ✅
whole tail rewritten → chain verifies, but the head hash ≠ the anchored one     ✅ (documents the limit)
over HTTP: limit change audited (before/after), Al Noor trail = step1 + final,
  login / L3 lock / token reuse audited, analyst can't read the log             ✅
unit + API 302 passed · integration 99 passed · mutation 8/8
```

**Interview line:** "The audit log is append-only three ways: the app role can't update or delete, a trigger refuses even the table owner, and every row carries the hash of the one before it, per tenant. In the tamper test I switch the trigger off as the owner, change one amount, and the verifier names that exact row. I also test the limit honestly: if you rewrite the whole tail, only an external copy of the head hash catches it, which is why the archive goes to S3."

---

## #014 · Phase 1.6a · Odoo 19 + the ERP connector · 15 Nov 2026

**What was built:**
- The `erp` Compose profile: `odoo:19.0-20261112` + its own `postgres:17.12-alpine`, `odoo.conf` (one database filter, no database manager page, threaded mode). `make erp-up` stops Temporal and RustFS first.
- `make odoo-init` (`scripts/odoo_bootstrap.py`): database, company (Rimalcrest Distribution LLC, UAE, AED, TRN), Invoicing + the UAE chart (`l10n_ae` → chart `ae`), a random admin password, an integration user with Invoicing rights only, two API keys written into `.env`. `make odoo-init-test` builds the same as `rimalcrest_test` for the contract tests.
- `make odoo-seed`: the seeding script rewritten from `odoorpc` (JSON-RPC, deprecated) to JSON-2 with the standard library only: 10 customers with payment terms, 25 contacts, 100 posted invoices with the corpus numbers, 9 payments, and a check that every Odoo total equals the corpus.
- `connectors/base.py` (DTOs, the two errors, `ErpConnector`), `connectors/odoo/` (JSON-2 client + connector), `connectors/fake.py` (the same corpus, in memory).
- `make env` now tops up an existing `.env` with keys added later (it never changes existing values).

**Decisions:** Odoo 19 + JSON-2 (ADR-023; the user chose it from three options). 1.6 split into 1.6a/1.6b. Tests never write to the demo database. `erp_id` = Odoo's record id, not `ref`.

**Problems → cause → fix:**
1. `--no-database-list` no longer exists in Odoo 19 → the settings moved into a mounted `odoo.conf` (`list_db = False`).
2. Odoo refused a 365-day API key: `You cannot exceed 90.0 days` for non-admin users → 89 days, rotation documented. A good rule; we follow it.
3. Odoo's admin login is admin/admin by default → the bootstrap sets a random password from `.env`.
4. **Paging trap:** Odoo stores `write_date` with microseconds but returns whole seconds. Keyset paging on that value could skip rows or loop. Found by checking the column in Odoo's database before writing the code → snapshot of ids, then chunks.
5. The heredoc backslash trap a third time (`\n` became real line breaks in `make_env.py`) → fixed with `chr(10)`; long patches go through files.
6. **Integration tests broke because of the 1.5 mutation script:** for the "no row trigger" mutant it downgraded the test database *before* restoring the migration file, the downgrade failed silently, and the test database was left without the trigger. CI was unaffected (fresh database). Fix: the trigger restored by hand; lesson: a mutation script must restore the file first and check every command's exit code.
7. **A real bug in migration 0004 (from 1.4b):** its downgrade's data fix ran under FORCE row-level security with no tenant set, so it silently changed 0 rows and the old CHECK then failed. It only showed with real rows present. Fix: `NO FORCE` → fix → `FORCE` in the same transaction; a regression test with a `needs_manual_action` row proves it (and fails on the old code).
8. **Mutation test: 8 of 10 caught at first.** Survivors: `in_payment` mapped to open, and e-mails not lower-cased. The demo data has neither case → a mocked-Odoo unit test with exactly those cases (plus 5 % VAT, reversed, cancelled, a month-end term). Now 10/10.

**Proof** (15 Nov 2026, Odoo 19.0-20261112):
```
make odoo-seed  (first run)   customers 10 new, contacts 25 new, invoices 100 new, payments 9 new
                              check: 100 invoices, every total matches the corpus
make odoo-seed  (second run)  0 new everywhere
JSON-2 by hand: integration key → 200 · wrong key → 401
contract tests: 17 passed (fake + real Odoo): corpus customers/TRN/terms/contacts, 100
  invoices with totals, dates and lines, status ⇔ open amount, oldest-first + at-or-after,
  page size 7 = page size 200, payment idempotent by ref, overpay/closed → permanent,
  wrong key → permanent 401, unreachable → transient
unit 327 · integration 100 · Odoo 9 · mutation 10/10
RAM with Odoo up: ~0.4 GB in use (limits 2.1 GB)
```

**Interview line:** "The connector speaks Odoo 19's JSON-2 API as a least-privilege integration user and returns our own DTOs, so nothing Odoo-specific leaks into the app. The same contract suite runs against an in-memory fake in CI and against a real Odoo on my laptop. Two things I'm glad I checked: Odoo hides microseconds in its timestamps, which would have broken cursor paging, and a migration's data fix silently did nothing under forced row-level security until a regression test with real rows caught it."

---

## #015 · Phase 1.6b · Connections + the ERP sync · 15 Nov 2026

**What was built:**
- Migration `0006`: `connections` (forced RLS, envelope-encrypted secret, `cursor jsonb`, status + last error) and `bank_statements.connection_id`.
- `security/envelope.py`: seal/open with AES-256-GCM, a fresh data key per secret, wrapped by the KMS; both bound to `{tenant_id, kind}`. `LocalKms` from `LOCAL_MASTER_KEY`.
- `sync/connections.py`: create a connection (sealed), read the secret in memory, open the Odoo connector from a connection row.
- `sync/erp.py` (✍️): `run_erp_sync(tenant, connection, connector)`: customers + contacts + parent links, invoices + lines, the upsert with `WHERE … IS DISTINCT FROM`, outbox `ar.invoice.synced` only for real changes, the cursor saved per batch, error status, an audit row per changing run.
- `make erp-down` now removes the Odoo containers (data stays in volumes); the bootstrap prints the login link with `?db=`.

**Problems → cause → fix:**
1. `make erp-up` failed after a day off: `network … not found`. `make down` had removed the Docker network while the stopped Odoo containers still pointed at it. Fix: recreate (`--force-recreate`, data in volumes); `erp-down` now removes the containers, so it can't happen again.
2. A test compared `row.t` and got a tuple: in SQLAlchemy 2, `Row.t` is a built-in property. Renamed the column alias.
3. `Result.tuples()` is deprecated in SQLAlchemy 2.1 → rows unpack directly.
4. The RLS test had a hard-coded "17 tables" and failed with 18: correct behaviour, but the count is now **derived from the models**, so every future table is checked without editing the test.
5. **Mutation test: 4 of 6 caught at first, 1 not run** (the formatter had re-wrapped the line). The survivor was the very trap the code comment names: `<>` instead of `IS DISTINCT FROM` lets a value appearing from NULL (a TRN added in the ERP later) look unchanged, so it would never sync. The corpus has no NULL TRNs → a test that adds one. Now 6/6.

**Proof** (15 Nov 2026):
```
fake (CI):  first sync   customers 10 created, contacts 25, invoices 100 created, 100 events
                         invoice lines = corpus lines; 9 paid; totals = corpus total
            second sync  0 changes, 0 events, outbox still 100, one audit row in total
            one payment  1 invoice updated, 1 event ("updated", partially_paid), cursor moved
            crash at 60  50 committed (batch 1 + its cursor); retry: 50 created, 100 total,
                         100 events, no duplicates
            unknown customer → status error + last_error; next good run → active
            secret: not in the row in plain text; opens for its tenant only
real Odoo 19: 100 invoices synced; second run 0 events
unit 343 · integration 110 · Odoo 10 · mutation 6/6
```

**Interview line:** "The sync is idempotent by construction: one upsert per record with `ON CONFLICT … DO UPDATE … WHERE IS DISTINCT FROM`, so an unchanged record isn't written and doesn't emit an event. Each batch commits its rows, events and cursor together, so a crash halfway is finished by the next run with no duplicates; I test exactly that. Mutation testing caught that `<>` would have silently missed values appearing from NULL."

---

## #016 · Phase 1.7 · Bank file parsers + loading · 15 Nov 2026

**What was built:**
- `bankfiles/`: `mt940.py` (✍️), `camt053.py` (via `defusedxml` 0.7.1), `csv_export.py` → one `StatementDTO` / `BankLineDTO`; the format detected from the content; `validate()` = the money check (opening + credits − debits = closing); errors name a position, never the content.
- `storage/objects.py`: an `ObjectStore` interface; `S3ObjectStore` on boto3 1.43.123 (one code path for RustFS and S3, calls in `asyncio.to_thread`, keys refused outside `tenants/{t}/`); `MemoryObjectStore` for tests.
- `bankfiles/ingest.py`: limits (10 MB, 99,999 lines, OK'd by the user with references) → SHA-256 → duplicate = return it, write nothing → parse → S3 → one transaction (statement `ON CONFLICT DO NOTHING`, lines, an `ar.bank_line.received` per credit, debits `ignored`, an audit row).
- `S3_REGION` setting; CI's integration job now starts RustFS.

**Problems → cause → fix:**
1. **The corpus MT940 files weren't valid SWIFT.** The first parse failed on `:61:261104261104C…` (the entry date written as YYMMDD; SWIFT says MMDD), then on `D250,00MSCMISREF` (the type needs 4 characters: `NMSC`). The files were hand-written in 0.4/0.5, and `validate.py`'s regex was loose enough to accept both. Fix: the data, not the parser (53 lines in 7 files; `validate.py` still 0 errors). Lesson: a validator that shares the author's assumptions doesn't test the format; a strict parser does.
2. **My first `ingest` used two transactions** (statement, then lines). A crash between them would leave a statement with no lines, and every retry would see "already loaded" and skip it forever. Caught in review before running; now one transaction, plus a test that breaks the last step, checks nothing is left, and checks the retry loads the file.
3. **RustFS refused `CreateBucket` for `me-central-1`** ("location constraint does not match this server's region"). Uploads signed for any region work; only bucket creation checks. Fix: `S3_REGION=us-east-1` on the laptop and in CI (`.env.example`); `me-central-1` stays the cloud default. My config comment had claimed "RustFS accepts any region": wrong, corrected.
4. **boto3 1.44.3 was 2 days old** when first added; the project skips releases under 14 days (a poisoned release is usually caught within days). Pinned boto3/botocore 1.43.123 (30 Oct) with a uv constraint, stubs to match.
5. **Mutation testing: 11/12 parser mutants, then 4/6 ingest mutants caught at first.** Survivors: (a) without the `flush` at `:62F:`, a statement-level `:86:` after the closing is glued onto the last payment's text, which would put a stray invoice number into matching; (b) no test for the 99,999-line limit; (c) without the early SHA-256 look-up the DB still keeps one statement, but every duplicate is parsed and re-uploaded. A test for each → 18/18.

**Proof** (15 Nov 2026):
```
corpus       13 files → 13 statements, 66 lines (39 credits new, 27 debits ignored), all balance
events       39 ar.bank_line.received (credits only), key {tenant}:{statement id}
S3           13 originals, byte-for-byte equal, under tenants/{t}/bank/{date}/{sha256}.{ext}
dedupe       same file twice → 1 statement, 0 new events, 0 new audit rows, 0 S3 writes
             same file at the same moment → 1 statement; renamed copy → same file
refused      unbalanced, > 10 MB, > line limit → nothing in S3, nothing in the DB
             billion laughs + XXE camt.053 → refused (DTD forbidden)
crash        last step fails → 0 rows; the retry loads it
property     Hypothesis: 150 random statements × 3 formats round-trip; any wrong closing refused
unit 430 · integration 122 · mutation 18/18
```

**Interview line:** "A bank file is loaded exactly once, and only if the money adds up. I fingerprint the bytes, refuse anything that doesn't balance before storing it, write the original to S3 first, then the statement, lines and events in one transaction, so a crash leaves nothing a retry would mistake for a duplicate. Hypothesis generates thousands of statements in all three formats to prove the parsers round-trip, and the strict MT940 parser found that our own demo data wasn't valid SWIFT."

---

## #017 · Phase 1.8 · Cash matching v1 (rules only) · 15 Nov 2026

**What was built:**
- `matching/clean.py` (✍️): invoice numbers in every form the corpus uses (`INV 2026 0073`, `INV-2026-0053/0054`, `INV0094`, …) with whole-token matching; the payer found **in the reference text** (no corpus file has a payer field), spacing ignored, pg_trgm-style similarity ≥ 0.6 = candidate only. `normalise_name` moved here (sync uses it; `trading` is now a legal word, as 8.1 says).
- `matching/subset_sum.py` (✍️): 2–5 of the payer's oldest 30 open invoices, depth-first on integer fils with two prunes, stops at the second exact group.
- `matching/rules.py` (✍️): R1–R6 + overpayment as pure functions → `Proposal(confidence, method, allocations, reason)` or `NoMatch(reason, candidates)`.
- `matching/service.py`: facts from the database, the decision stored (auto-apply ≥ 0.98, else review, else an `unmatched_cash` task), `apply_proposal()` with locks in a fixed order and the three money invariants; one `ar.payment.applied` per invoice; audit rows.
- `evals/cash/golden.json` (39 lines, each with the reason) + `run.py` (precision, recall and the 95% lower bound per threshold) + `evals/baselines/cash.json`; `make eval-cash`; a unit test fails if the eval gets worse.

**Problems → cause → fix:**
1. **The corpus has look-alike double payments.** The 0.5b CSV/camt.053 files pay INV-2026-0062 and 0053 in October; the original MT940 files (November) carry credits of exactly those amounts again, and the 8 Nov bulk payment names 0033, already paid on 5 Nov. Not changed: real banks see this too, and a matcher that applies them twice books money that isn't owed. The golden set labels them "nothing" (or only the open invoice), and the eval applies the true allocations line by line, so the traps stay traps.
2. **No payer field anywhere.** All 39 credits have `payer_name = NULL` (MT940 and the CSV have no field; the camt.053 files carry no `Dbtr`). Without looking in the reference, R1 and R5/R6 could never fire. Fix: the payer is searched in the reference text; "exact" = a name or alias as whole words.
3. **Stale objects in the session.** The facts are built from invoices read without a lock; `apply_proposal` then re-selects them `FOR UPDATE`, but SQLAlchemy returns the objects already in the session **without refreshing them**, so the invariants could have been checked on old values. Caught in review; every locked read uses `populate_existing`.
4. **The tenant's pattern without boundaries** read `INV-2026-0042` inside `INV-2026-00421`. Fixed with lookarounds around the tenant's regex; a test pins it.
5. **Mutation testing: 18/19 at first, 1 not run** (the formatter had joined a line the script searched for). 19/19 caught after fixing the script; no survivors.

**Proof** (15 Nov 2026):
```
eval (39 lines: 33 pay invoices, 6 pay nothing)
  proposals 29, right 29, wrong 0; no proposal 10 (4 misses that need emails or
  abbreviations: the AI step in 2.4; 6 correct "nothing")
  threshold  auto  precision  lower-95  recall
  0.85        29     1.00       0.90     0.88
  0.95        26     1.00       0.89     0.79
  0.97        23     1.00       0.88     0.70
  0.98        12     1.00       0.78     0.36   <- default kept (only R1)
database      the same decision as the eval on all 39 lines; 12 auto_applied,
              17 review, 10 unmatched (each a task with its candidates)
invariants    apply twice / at the same moment → once; unapproved → refused;
              invoice changed → refused, nothing moved; 1 fils over → refused;
              overpayment → AED 149,760 left over as a task
unit 487 · integration 132 · mutation 19/19
```

**Interview line:** "Rules first because they're free, instant, explainable and repeatable: on our 39 payments they make 29 suggestions with zero wrong ones, and only R1 (number, exact amount and payer) is sure enough to apply alone. I didn't lower the threshold even though every suggestion was right, because 12 out of 12 only proves 78% precision at 95% confidence; proving 99% needs about 300. The money side is locked in a fixed order and idempotent, and I test a double click with two concurrent transactions."

---

## #018 · Phase 1.9 · Frontend scaffold + the cash review queue · 16 Nov 2026

**What was built:**
- Backend for the screens: `api/cash.py` (invoices, bank lines, line detail, manual match), approve → apply in one transaction, maker-checker for manual matches, `api/openapi_export.py` (`make openapi`), `demo/seed.py` (`make seed-demo`: tenant, 5 people, ERP sync, 13 files, matching).
- `frontend/`: Vite 8 + React 19 + TypeScript 5.9 + TanStack Router/Query + Tailwind 4; typed client from OpenAPI (openapi-typescript + openapi-fetch); access token in memory only, refresh cookie via the same-origin proxy, one shared refresh on a 401; screens: login, review queue (tabs), line detail (approve / reject, outcome messages), match by hand, invoices (filter + load more).
- CI job `frontend` (setup-node pinned by SHA): install from the lockfile with npm 11.21.1, generated types must match, types, ESLint (strict type-checked), Prettier, Vitest, production build.

**Problems → cause → fix:**
1. **`npm install` crashed** with `Cannot read properties of null (reading 'edgesOut')` (npm 10.9.3). Splitting the install showed `jsdom@30` and `vitest`; npm 11 then printed the real cause: **jsdom 30 needs Node ≥ 22.22.2**, the laptop has 22.19.0. npm 10's resolver crashes instead of saying so. Fix: jsdom 29.1.1, and npm 11.21.1 (via `npx`) for installs locally and in CI (`make fe-install`). Lesson: when a tool crashes inside itself, try the next major version of the tool before guessing at your own inputs.
2. **TypeScript 7 (and 6) don't fit yet:** typescript-eslint 8.72 needs < 6.1 and openapi-typescript ^5. Pinned 5.9.3.
3. **openapi-fetch with `baseUrl: "/"` fails under Vitest** (Node's `Request` has no page to resolve a relative URL against). Fix: the page's origin as base URL.
4. **Two UI bugs found by clicking through in a real browser,** not by the unit tests: the previous payment's "Approved and applied" message stayed on screen after switching payments (the panel kept its state: now keyed by line id), and "AED 0.00 not yet applied" on a fully applied line.
5. **A stopped dev server kept running:** stopping the background `npx vite` left its `node` child alive, which locked a native file and broke `npm ci` (EPERM). Found with the process list; stopped by PID.
6. **My maker-checker edit also landed in `reject()`** (a text replace that matched twice). Rejecting moves no money, so the maker may withdraw their own match: removed there, with a test.
7. **Mutation testing: 5/5** (maker check, approve-applies, manual over-allocation, superseding, reading the maker).

**Proof** (16 Nov 2026):
```
live (seed-demo → API → dev server → Playwright, screenshots in docs/screenshots/1.9_*):
  Priya (analyst, limit 25,000) approves AED 89,950  → "Step 1 recorded, a controller must…"
  page reload                                         → still signed in (refresh cookie)
  Omar (controller) approves                          → "Approved and applied", both invoices 0.00 open
  Omar matches "PAYMENT" 83,100 to INV-2026-0088      → saved for approval
  Omar approves his own match                         → "A second person must approve this"
frontend   11 component tests · strict ESLint · tsc · build 113 kB gzip · npm audit (runtime) 0
backend    unit 489 · integration 143 (cash API 11) · mutation 5/5
```

**Interview line:** "The review queue is a thin client on a typed contract: the TypeScript types are generated from the FastAPI OpenAPI file, and CI fails if they drift. The access token lives only in memory, the refresh token in an HttpOnly cookie, and concurrent 401s share one refresh, because two refreshes with the same cookie would trip our own token-theft detection. Approving moves the money in the same transaction as the approval, so there's never an approved-but-not-applied state, and a person can't approve a match they made themselves."

---

## #019 · Phase 1.10 · Demo 1: inbox, badges, dates, upload, audit screen · 16 Nov 2026

**What was built:**
- From the user's live walkthrough (Doubt 44): a **"Waiting for my approval"** tab, first, for controllers (step 1 done ∩ within my limit ∩ not mine); **number badges** on every tab (`GET /bank-lines/counts`); a **From/To value-date filter**.
- **Upload a bank file** in the queue (`POST /bank-statements`, raw body, A3 rate limit) → ingest → match at once → "4 payments → 1 applied automatically, 2 for review, 1 unmatched".
- **Audit log screen** for controllers and admins: who / what / when / hash, plus the chain check.
- `make up-lite`, `make demo`, the demo bank file, `docs/demo/DEMO_M1.md` (the click-by-click video script), the README "Demo 1" section.

**Problems → cause → fix:**
1. **Two `Depends` in one `Annotated`:** FastAPI uses only the last one, so the upload's "principal" was the rate limiter's `None` (500). The rate limit moved to the route's `dependencies=[…]`.
2. **`.tuples()` on an async result** (deprecated in SQLAlchemy 2.1, seen before in #015) → unpack the rows directly.
3. **No multipart parser installed:** instead of adding one, the upload takes the raw file body with the name in the query (one dependency fewer, and multipart parsers have had several CVEs).
4. **The demo password `Demo-2026` was refused** by the 15-character policy (12.3), with a traceback after the reset. The seed now checks the password first and prints one line; the docs use `Demo-Rimalcrest-2026`.
5. **My expected count was wrong** (30 lines for 1–10 Nov; it's 31: one CSV + 30 MT940). The test was right to fail.
6. **`make up` starts Temporal too**, heavy on 8 GB and unused until M2 → `make up-lite`.
7. **The laptop ran out of memory** during the live check: Claude Code stopped the API and the dev server, and Docker Desktop stopped. Nothing was lost (all on disk); the live click-through and the video are done after a restart. Lesson: on 8 GB, run one heavy thing at a time, and close old sessions (~90 leftover MCP `node` processes).

**Proof** (16 Nov 2026):
```
api       counts 12/17/10/0; inbox: Priya step 1 → Omar sees 1, Priya 0; Omar's own match not in his inbox
          dates: 8 Nov = 6 lines; from > to → 422
          upload: new MT940 → created, 1 auto-applied (INV-2026-0001 paid); same bytes renamed → created false
          refused: unbalanced 422, 10 MB + 1 byte 413, a bad file name 422
frontend  16 tests (inbox tab only for controllers, upload sends the raw file, 10 MB refused before sending,
          audit shows the name and "Chain intact")
backend   unit 489 · integration 149
live      to do after a restart: the click-through and the 2-minute video (docs/demo/DEMO_M1.md)
```

**Interview line:** "After clicking through the queue as a controller, the obvious gap was that a busy approver shouldn't scroll through everything, so the first tab is an inbox: only what's at step 1, within his own limit, and never his own work. The badges come from one count query, and the upload goes through the exact same ingest and matching code as the overnight bank feed, so the demo shows the real path, not a shortcut."

## #020 · Phase 1.10 · The live click-through (M1 done) · 17 Nov 2026

**What happened:** after the laptop restart, the user ran the whole `docs/demo/DEMO_M1.md` script live, one step per reply. All 9 steps passed. The user chose to record the video after M4 (one stronger video instead of an M1-only one).

**Problems → cause → fix:**
1. **Only 1.0 GB free after the restart.** VS Code (1.7 GB, Claude runs inside it) and the Windows Copilot app (0.6 GB, 8 processes). Fix: the user ended Copilot (and Phone Link) → 2.0 GB.
2. **Docker took it all back.** The WSL VM was allowed `memory=6GB` and held 1.9 GB right after start (boot cache + the containers' restart policy) → 0.5 GB free. Fix: `.wslconfig` `memory=2GB` + `autoMemoryReclaim=dropCache`, `wsl --shutdown`. The containers live inside the VM, so the demo can no longer push Windows into swap. Raise to 3GB for Odoo.
3. **The demo password was refused.** The Makefile passed `--password '$(p)'`. On Windows, make runs recipes through `cmd.exe`, which does **not** strip single quotes, so the seeded password was `'Demo-Rimalcrest-2026'` (the seed's own output line showed the quotes). Fix: double quotes in `demo` and `seed-demo` (both cmd and sh strip them). Lesson: in a Makefile meant for Windows and Linux, quote with `"`, never `'`.
4. **The failed tries tripped login limit L1** (5 failures per IP + email → 15 min). That is the limiter working. In the dev Redis only, the 4 `rl:login*` counters were deleted; L3 (the DB lock) was nowhere near 100.

**Proof** (17 Nov 2026, the user's screenshots):
```
badges     17 review / 10 unmatched / 12 auto / 0 applied            = seed
upload     statement_2026-11-11.mt940: 5 lines, 4 payments -> 1 auto, 2 review, 1 unmatched; badges 19/11/13
dates      From 11-11-2026 -> 2 / 1 / 1 (only today's file)
priya      22,485 (reference + amount, 0.950) -> approved and applied (within AED 25,000)
           117,860 (multi reference, 0.970) -> "Step 1 recorded", nothing moved
omar       "Waiting for my approval (1)" -> approve -> applied 69,410 + 48,450 = 117,860, unapplied 0.00
audit      "Chain intact: 78 entries checked"; rows 72-78 = unmatched, approved, applied, step1, login, approved step 2, applied
```

**Interview line:** "The demo found a bug the 650 tests couldn't: the Makefile quoted the password with single quotes, and on Windows make runs recipes through cmd, which keeps them. The fix was one character, but it's why I click through the real path on the real machine before calling a milestone done."

## #021 · Phase 2.1a · The LLM gateway core · 18 Nov 2026

**What happened:** the plan's phase 2.1 was split in two (the user agreed): **2.1a** = everything that needs no API key (tiers, task classes, versioned prompts, schema + one repair, budgets, record/replay, `llm_usage`); **2.1b** = the Anthropic and OpenAI adapters with structured output and prompt caching. 2.1a is built and proven without any network.

**Decisions → why:**
1. **Reserve-then-settle budget**, not "check, then add". With check-then-add, 20 calls at $4.99 of $5.00 all pass. One Lua script reserves the worst case (prompt at 1 token / 2 chars + the full answer cap) atomically; after the call the reservation becomes the real cost. Proven: 20 concurrent $1 reservations against $5 → exactly 5 pass.
2. **Micro-dollars in `INCRBY`**, not `INCRBYFLOAT`: integers can't drift. Rounding up when converting, so a reservation never undercounts.
3. **Postgres is the truth.** A missing counter is seeded from `SUM(cost_usd)` today; with Redis down the check reads Postgres (a money guard degrades to slower, not to off). Settle on a vanished key does nothing, so a lone negative delta can't become the new total (found while writing settle; tested).
4. **UAE tiers have no provider yet, on purpose.** `uae_managed = []` gives `ProviderUnavailable`, never a fallback to a US provider. Tested with Anthropic registered but not allowed.
5. **The repair message carries field paths and messages only**, never the rejected values: an injected email can't ride the error message back into the next turn. Tested with "IGNORE PREVIOUS INSTRUCTIONS".
6. **Fixture key without the provider/model id** (a model change re-records on purpose) but **with** the schema version and the repair-text version.
7. **Replay rows are free by a database CHECK** (`mode <> 'replay' OR cost_usd = 0`), so test traffic can never inflate a cost report.
8. Real prices from the claude-api reference: Haiku 5.5 $0.10 / $0.50, Sonnet 5.5 $2 / $10 per 1M (cache reads $0.20). The lesson's example cost becomes **$0.0022**, not the $0.0033 of the made-up prices.

**Problems → cause → fix:**
1. **The 35 MB competition PDF got staged** by `git add -A docs`. The `check-added-large-files` hook refused the commit (the hook working). Fix: unstaged; `docs/competition/*.pdf` in `.gitignore`.
2. **A Decimal variable rendered with JSON quotes** (`"52480.00"`) in the prompt. Fix: plain scalars (str, Decimal, UUID, date) go in as text; lists, dicts and numbers as canonical JSON.

**Proof** (18 Nov 2026):
```
unit (no network)     45 new tests; full suite 543 passed, 4 skipped
integration (Docker)  159 passed, incl. test_llm_stores (10), migrations up/down/up + models == DB, RLS on llm_usage
budget race           20 x $1.00 concurrent vs $5.00 -> exactly 5 reserved, counter = 5,000,000 micro-USD
mypy --strict         clean, 130 files
```

**Interview line:** "The budget is reserve-then-settle in one Lua script, because check-then-add lets twenty concurrent calls all see $4.99 and all pass. I prove it with twenty concurrent reservations against a $5 budget: exactly five go through."

## #022 · Phase 2.1b · Provider adapters + the first real call · 18–19 Nov 2026

**What happened:** Anthropic and OpenAI adapters (structured output, effort, caching, error mapping), the first real prompt (`bank_reference` v1 → `BankReferenceFacts`), and `make llm-smoke`, which sends two real calls through the whole gateway (tier, budget, `llm_usage`, validation). Testing used Anthropic only; the OpenAI adapter is built and tested against a fake HTTP server, and its recording waits for account credit.

**Decisions → why:**
1. **Adapters tested through the real SDKs over `httpx2.MockTransport`**, not hand-made fakes: the SDK builds and parses every request, so a wrong parameter name fails the test.
2. **Effort and model are config, not the model's choice.** The developer picks the task; `models.toml` turns it into class → model, cap, timeout, effort. Cost stays predictable (the budget needs the price before the call), and the bank text can't push us onto a pricier model.
3. **A cut-off answer is not retried** (`max_tokens` / `incomplete`): asking again with the same cap gets the same cut. A refusal isn't retried either.
4. **OpenAI's strict mode needs every field required and every object closed**, so `strict_schema()` rewrites the Pydantic schema; Pydantic still checks lengths in the gateway.
5. **`store: false` on OpenAI**: its Responses API keeps answers for later retrieval by default; we never need that.

**Problems → cause → fix:**
1. **Unit tests could read the real API keys.** `Settings.model_validate` still reads `.env`, and pydantic-settings also reads OS environment variables. Fix: the test helper passes `_env_file=None` and blanks every outside secret; a test asserts the keys are `None`.
2. **An old Windows user environment variable `OPENAI_API_KEY`** (a different, older key) was shadowing the `.env` one, because OS variables beat `.env`. The user deleted it; a running VS Code keeps the old copy until it is fully restarted.
3. **Empty `ANTHROPIC_API_KEY=` / `OPENAI_API_KEY=` lines further down `.env`** overrode the real keys (the last line wins). Removed.
4. **`relation "llm_usage" does not exist`** on the first smoke run: the dev volume predated migration 0007. It failed at the budget check, before any provider call, so it cost nothing. Fix: `make db-upgrade`.
5. **mypy call-overload errors on the SDK calls:** built the arguments as the SDKs' own TypedDicts (`OutputConfigParam`, `ResponseTextConfigParam`…).
6. **gitleaks blocked the fixture commit** (`generic-api-key`): it saw `"key": "<64 hex>"`, but that's the fixture's own SHA-256 name. Fix: `.gitleaks.toml` allowlists only that exact line and only under `backend/tests/fixtures/llm/` (condition AND), so a real secret in a recording is still caught.

**Proof** (19 Nov 2026):
```
make llm-smoke (Haiku 5.5, real API)
  record  in 100, out 77, cache read 0,    cache write 1711, $0.000262  -> INV-2026-0081 + 0082, AL NOOR MEDICAL SUPPLIES
  live    in 86,  out 60, cache read 1711, cache write 0,    $0.000056  -> "2026 0090" -> INV-2026-0090, LESS CHG -> charges true
replay  the committed recording replays through the real prompt file: no key, no network, $0
unit    563 passed, 4 skipped · mypy strict clean · ruff clean
total spend on testing so far: about $0.0003
```

**Lesson:** "OS environment variables beat `.env`" is a feature (production injects secrets that way) and a laptop trap. Tests must say which secrets they see, not inherit them.

**Interview line (2.1b):** "The second call read 1,711 cached tokens at a tenth of the price. That works because the system part of every prompt is a versioned file with no variables, so the prefix is byte-identical call to call."

## #023 · Phase 2.2 · Circuit breakers + fallback within the tier · 19 Nov 2026

**What happened:** one circuit breaker per provider (`llm/breaker.py`) and a gateway loop that walks the tier's providers in order, skipping open breakers and falling back on outages. The values were shown with library references and agreed with the user before building. The per-tenant daily caps in this BUILD_PLAN row were already built in 2.1a.

**Decisions → why:**
1. **Two opening rules.** "5 in a row" fires at our low traffic; "≥ 50% over 30 s, min 10 calls" catches flapping outages where failures never line up 5 in a row. The library minimum (100 calls) would never trip at tens of calls an hour.
2. **60 s open, not 5 s.** LLM overloads (529) last minutes; probing every 5 s only adds slow failed calls.
3. **The trial is a real request, and a failed trial still falls back in the same request**, so the user never pays for the probe.
4. **Only retryable errors count.** A 400, a refusal or a cut-off proves the provider is up, so it counts as a success and raises without fallback (the next provider would get the same bad request). Budget refusals and cancellations give no verdict.
5. **"Everyone in the tier failed" is `ProviderUnavailable`**, the existing "retry later" error, not the last provider's error: the workflow treats it the same whatever the cause.
6. **The usage row is written by the tier loop, not by the single call**, so a fallback that succeeds leaves one `ok` row naming the provider that answered.

**Problems → cause → fix:**
1. **A mutant survived (7/8):** counting a 400 as an outage went unnoticed, because the test sent one bad request and one failure doesn't open the breaker. Fix: the test sends 5. Now 8/8.
2. **mypy `comparison-overlap`** on `assert b.state is OPEN` after `assert b.state is CLOSED`: mypy keeps the narrowed value of a property across method calls. Fix: read the state through a tiny helper function in the tests.

**Proof** (19 Nov 2026, no network, no Docker):
```
simulated outage   Anthropic 529 x5 → breaker open → calls 6-20 only OpenAI (Anthropic requests: 5, all 20 answered)
                   +60 s → 1 trial to Anthropic → closed → back to Anthropic
failed trial       falls back to OpenAI in the same request; paused another 60 s
uae_managed        same outage, OpenAI healthy → ProviderUnavailable, OpenAI never called
both down          after 5 calls both open → 6th call: no request at all, spend 0
unit               582 passed, 4 skipped (19 new) · mutation 8/8 · mypy strict · ruff clean
```

**Interview line:** "The breaker opens on five failures in a row or half failing over thirty seconds, then lets one real request through after sixty seconds. Fallback never leaves the tenant's residency tier: a UAE tenant gets 'unavailable, retry later', never a US provider."

## #024 · Phase 2.3a · Temporal: worker, BankStatementIngest + CashApplication · 19 Nov 2026

**What happened:** `cashflow/workflows/` (types, policies, activities, bank, runner, worker, proof). The bank flow now runs as workflows when `WORKFLOWS_BACKEND=temporal`; `inline` (the default) keeps the 1.9 behaviour so the demo and `up-lite` don't need Temporal. Before building, the user asked how the finished, large-scale system works end to end (Doubt 48); the answers changed the design.

**Decisions → why:**
1. **Option A: the approval click moves the money; the workflow only follows.** Our own rows can be locked and changed in one transaction at the moment of the decision; an outside system (the ERP) can't, so that part gets durable retries. Option B (the workflow applies after the signal) leaves an "approved but not applied" gap that grows exactly when the system is busiest.
2. **Rules in one batch activity; a workflow only per line that waits.** Rules take milliseconds; a workflow per line would add cost and history for nothing.
3. **Throttle the work, not the waiting.** "At most 20 children" now limits how many are *started* at once; the real limit is the `io` worker's 8 concurrent activities (its DB pool). Per-tenant fairness (Temporal fairness keys or a Redis counter) is planned for the cloud phase.
4. **Signals mean "look again".** The workflow re-reads the line; duplicate ids are ignored. The database is the truth, so a lost or late signal can't corrupt anything.
5. **Bounded retries (§9.2), not Temporal's unlimited default,** so a bug fails visibly instead of retrying forever.
6. **`temporalio==1.35.0`**: 1.36.x was under 14 days old (our supply-chain rule).

**Problems → cause → fix:**
1. **A unit test hung after "stopping" worker A.** Cause: Temporal sends a cached workflow's next task to that worker's *sticky* queue; with the worker gone, the time-skipping test server never moved it on. Fix: the restart test runs both workers with `max_cached_workflows=0` (every step rebuilt from history: also the stricter proof). On the real server the sticky queue times out, which is the 10.6 s in the live proof.
2. **"A second start joins the first" was only half true.** `USE_EXISTING` joins a *running* workflow; once finished, the same id starts a new run. Harmless here (the API starts a file once; the rules skip lines that aren't `new`), and the tests now say exactly that.
3. **The live test's approval didn't approve.** The line it picked was above every limit (> AED 250,000), so the approval correctly became a manual ERP task. Fix: pick a line within the controller's limit. It also showed that a mid-size amount approved by an analyst becomes **step 1 of 2** (§7), which corrected an answer given to the user (Doubt 48).
4. **`env.sleep(3 days)` with real DB activities hit a client RPC timeout** on the test server. The timer is proven with fakes in the unit tests; the live test checks what needs Postgres: the reminder is written once, even when sent twice.

**Proof** (19 Nov 2026):
```
make workflow-proof   worker A killed while the line waits → no worker → Omar approves AED 200,000 (one transaction) → signal
                      worker B (fresh process) → 'applied' after 10.6 s; history: activities ['line_state', 'line_state'], 1 signal → PROOF OK
unit                  592 passed (10 new on the time-skipping server: batches of children, duplicate signal, reminders 3 days then daily,
                      a stopped worker's workflow finished by a new one, saved histories replay, API runner done/running)
integration           159 passed + the new test fixed and passing on its own (CI runs all; the new test: the real activities against Postgres: only this file matched, approve + signal → applied, reminder once)
frontend              fe-check green (an upload still matching says so instead of showing zeros)
```

**Interview line:** "I killed the worker while a payment was waiting for approval, approved it with no worker running, and a fresh worker finished it from the history without redoing a single step. The click moves the money in one transaction; the workflow only follows, so the books are never wrong while workers are down."

## #025 · Phase 2.3b · The Postgres-mode event bus: poller, consumers, signaller · 20 Nov 2026

**What happened:** migration 0008 (`event_deliveries` + two SECURITY DEFINER functions), `events/bus.py` (dispatch, claim, handle, retry), `events/signaller.py`, `events/run.py` (`make events`), `events/proof.py` (`make events-proof`). An approval now reaches its waiting `CashApplication` with nobody signalling by hand. Values agreed with the user on 19 Nov before building.

**Decisions → why:**
1. **One function per step, one statement each** (`outbox_dispatch`, `event_deliveries_claim`) instead of the planned claim + mark pair: the lock is taken and released inside one statement, so a slow or dead process never holds rows between round trips.
2. **Routing in code, passed to the function as JSON.** One source of truth for "who wants what"; the database only does the fan-out.
3. **A claim is an attempt plus a 60 s lease**, not a held lock: a consumer that dies loses nothing, and a dead-on-arrival handler still runs out of attempts.
4. **Inbox first, in the same transaction as the work.** A redelivered event skips the work; a failed attempt rolls its inbox row back, so the retry really runs.
5. **NOT_FOUND from Temporal is success** for the signaller (no workflow to wake); any other Temporal error is retried, then `dead`.
6. **The cross-tenant role gets column grants only** (no `payload` write, no other tables); `cashflow_app` still has no BYPASSRLS, and a test checks it sees no deliveries without a tenant.

**Problems → cause → fix:**
1. **`make demo` didn't test the new migration's downgrade:** the dev database was still at 0007, so the downgrade started there. Fix: an explicit `make db-downgrade` + `make db-upgrade` after it: 0008 → 0007 → 0008 both clean.

**Proof** (20 Nov 2026):
```
make events-proof   line 1 approved, no manual signal → workflow ended by itself in 1.2 s
                    bus hard-killed → line 2 approved → still RUNNING 3 s later → new bus → ended in 3.5 s
                    both events: delivery done, attempts 1, inbox rows 1 → PROOF OK
integration         166 passed (6 new: routing, 2 pollers x 150 events exactly once, inbox dedupe,
                    2 s → 10 s → dead, lease expiry, RLS without a tenant)
unit                605 passed (5 new: the signaller with a fake Temporal client, routing)
migration 0008      down and up clean on the dev database
```

**Interview line:** "Approvals write an outbox row in the same transaction; a poller using SKIP LOCKED fans it out to consumers, and the signaller wakes the workflow with the event id. I killed the bus mid-flow and approved a payment while it was down: on restart the workflow finished, with exactly one delivery and one inbox row per event."

## #026 · Phase 2.3c · Schedules: BankStatementPoll + ErpSync · 20 Nov 2026

**What happened:** the folder bank source (`connectors/bank/folder.py`, the laptop's SFTP), `workflows/intake.py` (`BankStatementPoll`, `ErpSync`), `workflows/schedules.py` (`make schedules`), poll and ERP activities, `make intake-proof`. Work now starts on a timer: a file dropped for a tenant is loaded and matched with nobody clicking.

**Decisions → why:**
1. **One schedule per tenant and job**, not one cron over all tenants: one tenant's slow ERP can't delay the rest, and each has its own history.
2. **Skip / 10-min catch-up / 60-s jitter** (agreed 19 Nov): no overlapping runs, no backlog replay after an outage (Temporal's default catch-up is 1 year), no thundering herd at :00.
3. **The poll reads file bytes inside the activity** and passes ids and hashes only; it **moves** a loaded file to `processed/` (rejected ones to `rejected/`), the usual SFTP practice, with the SHA-256 dedupe covering a crash between loading and moving.
4. **`ErpSync` = one activity with a heartbeat per batch** instead of the agreed "one activity per batch". Each batch already commits with its cursor, so a retry resumes there; a per-batch activity would need a batch limit, which can loop forever when more than 50 records share one `write_date` second. Flagged to the user before merging.
5. **`ensure_schedules` also deletes stale schedules** (found during the proof: `make demo` recreates the tenant with a new id; the old schedules would fire for nothing). Only ids shaped `{tenant uuid}:sched:…` are touched.

**Problems → cause → fix:**
1. **The new ERP activity never closed the Odoo client.** mypy caught it: the `ErpConnector` protocol had no `aclose`, so nothing forced the call. Fix: `aclose` added to the protocol (both connectors already had it) and called in a `finally`.
2. **The proof's first run failed on `i.total`**: the column is `total_amount`. The schedules it had already created were simply updated by the rerun, which also proved `ensure_schedules` is safe to repeat.

**Proof** (20 Nov 2026):
```
make intake-proof   schedules created, then updated on the rerun
                    proof_….mt940 (AED 34,392.00, 'TT TRF - TechMart Electronics LLC - INV-2026-0001') dropped
                    bank-poll schedule triggered → loaded + moved to processed/ in 6 s → auto-applied, invoice paid, 1 s later
                    erp-sync schedule triggered → ErpSync run completed in 2 s → PROOF OK
pruning             a schedule for a missing tenant → deleted by ensure_schedules (live)
integration         168 passed (2 new: drop → loaded/duplicate/rejected + moved; ERP sync on fake://, fake refused in prod)
unit                620 passed (15 new: folder source incl. path escapes, poll + ERP workflows, schedule values, poll history replay)
```

**Interview line:** "Every tenant has its own schedules with skip, a short catch-up window and jitter. I dropped a statement in a tenant's folder and six seconds later it was loaded, matched and the invoice marked paid, with nobody clicking anything."

## #027 · Phase 2.3d · Payment write-back to the ERP (`erp-writer`) · 20 Nov 2026

**What happened:** while explaining the three data flows to the user (Doubt-style answer, 20 Nov), the write-back of payments to the ERP turned out to have no phase in BUILD_PLAN (3.7 covers credit notes only). Added as 2.3d with the user's OK and built: `events/erp_writer.py`, registered in `CONSUMERS`, run by `make events`.

**Decisions → why:**
1. **One road for every payment:** rules and approvals both write `ar.payment.applied`, so one consumer covers both.
2. **Two independent duplicate guards:** our inbox, and the ERP ref (= event id) looked up before creating. Either alone would do; both together survive a lost inbox row or a retry after a commit failure.
3. **A permanent refusal is a task, not a retry:** if the ERP already shows the invoice paid, retrying can't help; a controller decides which side is right.
4. **v1 picks the tenant's oldest ERP connection.** Invoices don't record which connection they came from yet; a second ERP per tenant would need that column.

**Problems → cause → fix:**
1. **A redelivery test that tested nothing.** Setting a delivery back to `pending` didn't make it due: the claim had leased it for 60 s. The real-Odoo test caught it (the audit showed one write, not two); the fake-ERP test had passed silently. Fix: the tests also set `next_attempt_at = now()` and now assert the delivery was really claimed again (attempts 3).
2. **Two bus tests assumed one consumer per event.** With `erp-writer` added, each payment event has two deliveries; the tests now scope to the signaller.

**Proof** (20 Nov 2026):
```
make test-odoo   11 passed: AED 1.00 recorded on a real Odoo invoice (ref = event id); delivered again with our inbox
                 emptied → Odoo's ref check → still one payment; audit created true, then false
integration      169 passed (new: ERP down → every delivery pending attempt 1; back up, one invoice paid in the ERP meanwhile
                 → one manual_action task, the rest registered; delivered again → done, attempts 3, nothing doubled)
unit             620 passed
```

**Interview line:** "Every payment we apply is posted to the customer's ERP through the outbox, with our event id as the ERP reference. I emptied our own duplicate table on purpose and redelivered: the real Odoo still had exactly one payment."

## #028 · Phase 2.4a · The AI step for ambiguous payments + re-matching · 20 Nov 2026

**What happened:** `matching/ai.py`, prompt `match_ambiguous` v1, `MatchVerdict`, `ai_match_line` and `rematch_unmatched` (with a shared `_store_proposal` for rules, re-matching and AI), `AiActivities` + the `worker-agents` process (`make agents`), the CashApplication AI step and the ErpSync re-match behind `workflow.patched`, `llm/offline.py` (the gateway with in-memory stores, for evals), `evals/cash/run_ai.py`. Values agreed with the user before building; the recording was approved separately and cost $0.029.

**Decisions → why:**
1. **Two calls, not one.** CLAUDE.md: untrusted text only reaches the quarantined extractor. So the deciding prompt sees checked facts (pattern-valid invoice numbers, a plain-character payer name) and the tenant's own invoices, never the raw reference. Tested.
2. **Review-only.** BLUEPRINT 8.3 says so until calibration; the eval showed why (below).
3. **Candidates capped at 20, most telling first** (named, the payers', same amount, within 1%): a small prompt and a model that can only choose from the tenant's real open invoices.
4. **The model never runs inside a database transaction.** Read in one, call the model, store in a second one after checking the line is still unmatched (a person may have matched it meanwhile).
5. **AI failure never blocks a line:** budget, schema errors and missing fixtures skip the step; an outage is retried, then the line waits for a person.
6. **Re-matching changes only lines the rules can now decide**, so a sync every 15 minutes doesn't recreate tasks.
7. **Old workflows keep their path:** both new steps are behind `workflow.patched`; the saved histories still replay.

**Problems → cause → fix:**
1. **The eval read `.env` even in replay mode**, which CI doesn't have. Fix: settings (the API key) load only when recording.
2. **Two heredoc scripts were rejected by the shell before running** (nothing written). Fix: put larger edit scripts in files.

**Proof** (20 Nov 2026):
```
run_ai.py --mode record   10 hard lines: found 3 · honest_none 5 · missed 1 · wrong 1 (the planted double-payment trap)
                          wrong answer stated at 0.85 = a correct answer's 0.85 → stated confidence can't gate auto-apply
                          cost $0.028796; replay: same results, $0 (CI test)
unit                      636 passed (28 new: candidates, quarantine boundary, the check, raw text never reaches the
                          matcher, AI step once on the llm queue, AI failure → line waits, re-match on sync, replayed eval)
integration               172 passed (3 new: AI answer → review even at 0.99; invented invoice rejected; payment before
                          its invoice is auto-applied after the sync, task closed, no churn)
```

**Interview line:** "The model only decides on facts that code has already checked, picks only from the tenant's real open invoices, and a person approves its answer. On the hardest lines it found 3, honestly said 'can't tell' on 5, and its one mistake, a planted double payment, came at 0.85 confidence, the same as a correct answer. That's why the threshold is calibrated, not trusted."

## #029 · Phase 2.4b · Calibrating the AI matcher (synthetic hard lines, Haiku vs Sonnet) · 21 Nov 2026

**What happened:** `corpus/tools/generate_hard_lines.py` (300 synthetic hard lines, 10 patterns, seed 2026, labelled `"synthetic": true`, in `evals/cash/synthetic_hard.json`), `matching/calibration.py` (✍️: isotonic by pool-adjacent-violators, ECE, AUROC, Clopper–Pearson moved here from `run.py`, the auto-apply gate), `evals/cash/calibrate.py` (both models, 60/40 split by pattern, report + baseline + one map per model), AI proposals now carry the model that answered, `ai_match_line` asks the gate. Values agreed 20 Nov; option A (300 lines), no new dependencies and a Markdown reliability table agreed 21 Nov; the recording was pre-approved under $10.

**Decisions → why:**
1. **Option A (300 lines) knowing the verdict in advance.** The one-sided 95% Clopper–Pearson bound needs 299 right answers in a row to prove 0.99; the 40% test half has 120 lines, and even 120/120 proves only 0.975. Told the user before building; 1,000 lines would not have changed the verdict for *hard* lines either.
2. **Each synthetic line stands alone** against the corpus ERP as loaded, and a unit test runs the real `rules.decide()` on all 300: every one is a line the AI step would see (257 have candidates; 43 have none and never reach a model, as in production).
3. **Calibration is per prompt version and model.** The map file is `matching/calibrations/match_ambiguous@v1__{model}.json`; a new prompt version or a fallback to another model has no file, so it goes back to review by itself.
4. **Synthetic evidence never unlocks autonomy.** The gate also requires `evidence: "real"`, so even a passing synthetic run couldn't auto-apply real money; the real threshold comes from labelled corrections (8.4).
5. **Hand-written PAV and Clopper–Pearson** (no scikit-learn, no SciPy): ~40 lines, property-tested, and an exam.
6. **No model switch on this evidence.** Haiku did better on the answerable lines, but only real labelled lines may move the production model; recorded as a finding for 8.4.

**Problems → cause → fix:**
1. **11 Sonnet answers went missing in replay.** Cause: both models share the quarantined extract call (same fixture key); the Haiku recording asked it again, got slightly different facts, and saved them over the Sonnet run's, so 11 Sonnet match keys no longer existed. It also overwrote one 2.4a fixture. Fix: `offline_gateway(..., keep_recorded=True)`, a record mode that answers from an existing recording and calls the provider only for what is missing (like VCR's "new episodes"); the 2.4a fixture restored from Git; the 11 calls re-recorded. Lesson: record runs must be additive when steps are shared.
3. **CI's integration job failed once:** a second fake gateway result (`test_ai_match_live.py`) had no `model`. Fix: it names `claude-sonnet-5-5`, whose committed map is synthetic, so the test now also proves a real map file keeps the gate closed. Lesson: grep every fake of a changed interface, unit *and* integration.
2. **The isotonic fit split equal scores.** Hypothesis found `[(0.0, 1), (0.05, 0), (0.05, 1)]`: after a merge, the second 0.05 started a new block. Fix: group ties before pooling; a regression test keeps the example.

**Proof** (21 Nov 2026):
```
calibrate.py --mode record   Sonnet 5.5 + Haiku 5.5 on 300 synthetic lines: real cost $1.07 (cap $10)
                             all 300: Sonnet found 111 · wrong 12 · honest none 113 · missed 64
                                      Haiku  found 136 · wrong 21 · honest none 104 · missed 38 · 1 schema error
                             every wrong answer is the coincidental_amount trap (a refund or deposit whose
                             amount equals an open invoice): Sonnet 12 of 25, Haiku 21 of 25
held-out 40% (120 lines)     Sonnet: 52 proposals, 6 wrong, AUROC 0.879, ECE 0.138 → 0.049 calibrated;
                                     best: calibrated >= 0.85 → 33 auto, 32 right, lower bound 0.864
                             Haiku:  63 proposals, 9 wrong, AUROC 0.881, ECE 0.206 → 0.017;
                                     calibrated >= 0.80 → 40 auto, 40 right, lower bound 0.928
verdict                      review-only for both (299 in a row needed; synthetic evidence refused by the gate)
unit                         598 passed (23 new: PAV incl. a Hypothesis property, ECE, AUROC, the bound,
                             the gate x6, every line undecided by the rules, the split, the replayed eval = baseline)
corpus-check                 validate.py 0 errors; 17 tool tests (2 new: the set regenerates identically, the mix)
mutation                     calibration.py 8/9 caught; the survivor is equivalent (no model → no file → closed)
integration                  CI green (PR #34) after the fix in problem 3; not run locally (0.8 GB free RAM)
```

**Finding (root cause of the trap, found while teaching, 21 Nov):** after the quarantine, a typo'd payment (`INV PAYMENT INV-2026-00l6`) and a tax refund (`VAT REFUND FTA REF 57827`) reach `match_ambiguous` as the **same** facts (no invoice named, no payer, one invoice of exactly this amount): the words that say "this is a refund" are dropped by `bank_reference`, which has no field for them. So the matcher cannot tell them apart. Fix for v2: the quarantined extractor also returns what kind of money it is (customer payment / refund / loan / internal transfer / unknown), an enum that code checks, and the matcher sees that field.

**Interview line:** "I calibrated the model's confidence with isotonic regression on a held-out split and it worked: calibration error fell from 0.21 to 0.02. But I also did the arithmetic: proving 99% precision with a 95% lower bound takes 299 right answers in a row, and the best threshold proved only 0.93. So the AI stays review-only, the gate only opens on real labelled corrections for that exact prompt and model, and the eval found the one trap both models fall for: a refund whose amount happens to equal an invoice."

## #030 · Phase 2.4c · Statement account check: refuse files for accounts the tenant doesn't own · 22 Nov 2026

**What happened:** while learning how shared workers know a task's tenant (`docs/learn/eval/BANK_FILE.md`), the user and Claude found that the loader checked only that a statement's IBAN *looks* valid, not that it is *one of the tenant's*. The user agreed to fix it before any real customer and asked to add it to the plan; it became 2.4c. Built: migration 0009 `tenant_bank_accounts` (forced RLS), `bankfiles/accounts.py`, step 3b in `ingest_bank_file`, the demo seed and the integration worlds registering the corpus accounts.

**Decisions → why:**
1. **Check the statement, not the folder.** The folder (or SFTP login) says where a file arrived; only the statement's own account (`:25:`, `<Acct><Id><IBAN>`, the CSV's IBAN) says whose money it is. A bank routing error or a wrong manual upload (a real product path for mid-market companies without host-to-host SFTP) would otherwise put another company's money in the tenant's books.
2. **Fail closed.** No registered account = no file loads. A new account is a one-time admin step: the safe default for money.
3. **Refuse before storing anything,** with the audit row and the task committed **before** raising, so the refusal survives the error. Nothing reaches S3.
4. **A `BankFileError` subclass,** so the upload (422 `bad-bank-file`) and the folder poll (`rejected/`) handle it with no new code paths.
5. **The IBAN is masked (`AE55…9123`) in the message and the audit row** (shown to the uploader, written to logs); the full IBAN is kept only in the task's details, where the tenant admin needs it to register the account.
6. **One open task per file** (looked up by SHA-256): a bank that resends the file every 10 minutes doesn't flood the to-do list; every attempt is still audited.
7. **`manual_action` task kind, not a new enum value:** the same "a person must act" queue the erp-writer uses; `details.reason` says why.
8. **No admin API or screen yet:** that belongs in the 3.7b tenant settings tab; accounts are registered by `make demo` or an operator until then.

**Proof** (22 Nov 2026):
```
unit           669 passed (normalise_iban, mask, the error masks the IBAN, the schema conventions for the new table)
integration    CI (PR #35): another company's statement → nothing stored (S3, statements, lines, outbox), one open task
               (manual_action, tenant_admin, reason unknown_bank_account), audited; sent again → 2 audit rows, still 1 task;
               registered "ae55 0990 …" with spaces → loads (8 lines); another tenant registering that IBAN doesn't help (RLS);
               registering twice → one row; upload → 422 with "AE55…9123" and never the full IBAN; folder poll → rejected/
```

**Interview line:** "The folder tells you where a bank file arrived, not whose money it is. The loader checks the statement's own account against the tenant's registered accounts before storing a byte; anything else is refused, audited, and becomes one task for the admin, even if the bank resends it every ten minutes."

## #031 · Phase 2.4d · Payment kind in the extractor + the bank accounts admin · 22 Nov 2026

**What happened:** the user asked to finish the pending items before 2.5: the refund trap's fix (found while teaching, BUILD_LOG #029), measuring whether the quarantined extractor earns its call, and the bank accounts admin left over from 2.4c. Built: `bank_reference` v2 (`BankReferenceFactsV2.payment_kind`), `match_ambiguous` v2, the non-customer short-cut in `matching/ai.py`, `use_extractor=False` + the `sonnet_no_extractor` eval run, `api/bank_accounts.py` + the Bank accounts screen. The user approved the recording and said AI credit for evals needn't be asked about again.

**Decisions → why:**
1. **A fixed list of six words, not free text.** The extractor reads untrusted text; an enum can't carry an instruction to the matcher, a "reason" string could. `unknown` is a valid answer.
2. **Code stops non-customer credits before the matcher**, instead of telling the matcher. A deterministic stop is cheaper, auditable, and errs the safe way: a real payment misread as a refund becomes a missed match for a person, never a wrong allocation.
3. **New versions, not edits:** v1 prompts and the v1 schema stay (the 2.1b smoke replay uses `bank_reference` v1); `METHOD` became `ai:match_ambiguous@v2`, so the v1 calibration maps no longer apply and were removed; `--write` made v2 maps (synthetic, gate closed).
4. **An ablation run** (Sonnet on code's own facts, no extractor) to answer "does Haiku add anything?" with a number, not an opinion.
5. **Bank accounts API for `manage_tenant` only**, registering is idempotent (200 with the existing row), removal stops future files only; every change audited with the IBAN masked.

**Problems → cause → fix:**
1. **The 2.4a replay test asserted the v1 failure** ("the wrong answer was as confident as a right one"); with v2 there is no wrong answer. Fix: the test now asserts the v2 result (0 wrong, 3 found) and says what v1 did.
2. **v2 Sonnet became too modest** (stated ECE 0.256, up from 0.138): the prompt asks for ≤ 0.5 when only the amount links a payment, and those answers were all right. Calibration maps it to 1.00 (ECE 0.000), but a table fitted on **zero** mistakes says nothing about the next mistake, which is why the gate needs the lower bound and real data. Recorded as a lesson (`docs/learn/eval/V2_RESULTS.md`).

**Proof** (22 Nov 2026):
```
recording        $1.75 (extract Haiku $0.023 · match Haiku $0.055 · match Sonnet $1.650 · 2.4a eval $0.026)
300 synthetic    v2 Sonnet 144 found / 0 wrong / 125 honest none / 31 missed   (v1: 111 / 12 / 113 / 64)
                 v2 Haiku  121 / 0 / 125 / 54                                    (v1: 136 / 21 / 104 / 38)
                 v2 Sonnet without the extractor 86 / 8 / 117 / 89 → the extractor earns its call
                 the trap (25 refunds whose amount equals an invoice): 25/25 honest none
held-out 40%     Sonnet 57/57 → lower bound 0.949 · Haiku 48/48 → 0.940 → still review-only (and synthetic)
10 hard corpus   3 found / 0 wrong / 6 honest none / 1 missed                   (v1: 3 / 1 / 5 / 1)
unit             674 passed (non-customer kinds never reach the matcher ×4, the no-extractor path, v2 prompts render)
frontend         lint/types/format clean; 2 new screen tests (list + add as typed; refusal shown + remove)
integration      CI: the bank accounts API (register with spaces, again → 200, bad IBAN 422, analyst 403,
                 another tenant 404, audit rows masked, removing it refuses the statement again)
```

**Interview line:** "Error analysis showed every wrong AI answer was a refund whose amount matched an invoice, because the quarantined extractor had no field to say 'refund'. A fixed-choice payment-kind field fixed it without weakening the quarantine: wrong answers on 300 hard lines went from 12 to 0, and an ablation proved the extractor earns its call."

## #032 · Phase 2.5 · Tracing: OpenTelemetry + Jaeger + Langfuse Cloud · 22–23 Nov 2026

**What happened (so far):** the user chose option A: Jaeger locally for every span, **Langfuse Cloud (EU, free tier)** for LLM spans, because a self-hosted Langfuse needs ~16 GB (web 4 GiB + worker 4 GiB + ClickHouse 8 GiB minimums) and the laptop has 8. Built `observability/tracing.py`, `observability/genai.py`, the gateway span, Temporal interceptors on every client, the outbox `_trace` hop, Jaeger in Compose `obs`, 13 unit tests. PR #37 open.

**Decisions → why:**
1. **Off unless an endpoint is set**: tests, CI and processes without a collector pay nothing.
2. **Never the prompt or the answer on a span**: they hold tenant data and a trace backend is outside the residency tier; spans carry model, tokens, cost, status, prompt version.
3. **Langfuse only gets global-tier LLM spans** (`LangfuseFilter`): a UAE tenant's calls never leave their tier, not even as metadata. UAE tiers get a self-hosted Langfuse in the cloud phase.
4. **The GenAI attribute names live in one module** (`genai.py`): the conventions are still *Development* upstream.
5. **The trace crosses the outbox in the payload (`_trace`)**, not a new column: no migration, and the SECURITY DEFINER claim function already returns the payload. With Kafka (later) it becomes a message header.

**Problems → cause → fix:**
1. **A tracing test failed only in the full run.** Cause: the OpenAPI export builds the app with `Settings.model_validate`, which still reads the laptop `.env`, whose OTLP endpoint switched tracing on mid-suite. Fix: the export and `tests/conftest.py` force `otel_exporter_otlp_endpoint=None`.
2. **The laptop `.env` pointed at port 4317 (OTLP/gRPC)**; we export OTLP/HTTP on 4318. Changed that one non-secret line.
3. **CI's mypy rejected `get_workflow_handle_for(CashApplication.run, id)` in 3 files; the laptop passed** (same mypy 2.4.1, temporalio 1.35.0 and lock; no stale cache: a cache-less local run passed too). Only difference: Linux CPython 3.13.18 in CI vs Windows 3.13.7. Cause: the method's overloads cover only `run` methods with 0 or 1 argument and `CashApplication.run` has 2, so CI's error is the correct one. Fix (`7bbb144`): `get_workflow_handle(id)` (+ `result_type=` where the test reads `result()`, or the dataclass comes back as a dict); the signaller test's fake renamed. CI green. Lesson: **CI is the type-check of record**; a green laptop is not proof. Follow-up (the user's ask): the laptop and CI now run the same patch, `backend/.python-version` = 3.13.18 (released 25 Oct), and a CI step fails if the interpreter differs from the pin. Checked too: every signal/query still goes through `CashApplication.line_changed` / `.status`, never a string, so a rename still breaks mypy and the tests.

**Docs written before the proof (23 Nov):** ADR-024 (Jaeger on the laptop, Langfuse Cloud EU for global-tier LLM spans, self-hosted for UAE tiers; it also amends ADR-020's "Jaeger dropped"), TOOLS pins, STRUCTURE, lesson `docs/learn/tracing/README.md`, exam 2.5.

**Proof** (23 Nov 2026, laptop, `LLM_MODE=live`, `WORKFLOWS_BACKEND=temporal`; a one-line MT940 `INV PAYMENT INV-2026-005l` AED 387,000 uploaded as Priya):
```
Jaeger      trace b4f4206c… · 7.2 s · 19 spans · 3 services · depth 7
            POST /api/v1/bank-statements → StartWorkflow/RunWorkflow BankStatementIngest → RunActivity match_statement
            → StartChildWorkflow/RunWorkflow CashApplication → RunActivity ai_suggest (worker-agents, 4.9 s)
            → chat claude-haiku-5-5 (2.5 s, bank_reference@v2, quarantined) → chat claude-sonnet-5-5 (2.3 s, match_ambiguous@v2)
            17 attributes per chat span, no prompt/answer text
Langfuse    exactly 2 GENERATION observations under the same trace id, Input/Output empty, environment dev
llm_usage   both rows trace_id = b4f4206c…
cost        $0.000430 + $0.005795 = $0.0062 (Langfuse shows $0.002: finding 8)
screenshots docs/proofs/2.5/01_jaeger_trace.png … 05_langfuse_generation_cost.png
```
**Found by the live run (unit tests passed on all of them):** see CHECKPOINT "2.5c fixes": no DB spans (SQLAlchemy 2.1.8 outside the instrumentor's range), a dead httpx instrumentor (`httpx2`), log trace ids ≠ OTel trace ids, cached tokens left out of `input_tokens`, the Anthropic SDK's own spans, Jaeger double-counting GenAI calls, a stale ErpSync schedule, Langfuse's cost 3× too low. Lesson: **a tracing setup is only proven by looking at a real trace**; every one of these passed the unit tests.

**2.5c fixes (23 Nov, `8d2b75d`, `b1a9382`) and the re-proof:** all fixed except the stale ErpSync schedule (a 3.x schedules item). Two more found while fixing: worker-agents and events never instrumented their engine or flushed on stop; and FastAPI 0.162 has built-in telemetry (it steps aside when the classic instrumentor is present, so one server span in production; in tests its span made the 500 body and the log disagree, which led to the middleware taking OTel's id).
```
re-proof    trace aecc7b77… · 85 spans · 3 services · 68 SQL spans · GenAI calls 2
            logs: api + agents lines carry the same trace id as Jaeger
            chat spans: input_tokens 2,405 (74 + 2,331 cached) · cost_details {"total": 0.000252} / {"total": 0.001837}
Langfuse    Sonnet call $0.002 = ours $0.001837; trace $0.002 = ours $0.0021; Input/Output still empty
unit        691 passed (4 new: Langfuse cost/usage, SQLAlchemy 2.1 spans, log ids = OTel ids, SDK tracing off)
cost        live LLM calls today $0.0062 + $0.0075 + $0.0021 = $0.016
screenshots docs/proofs/2.5/06_jaeger_after_fixes_db_spans.png, 07_langfuse_cost_matches_ours.png
```

**Interview line:** "I added OpenTelemetry across the API, two Temporal workers and the event bus, with the trace carried through Temporal headers and the outbox payload, and one GenAI span per LLM call that never carries the prompt. LLM spans go to Langfuse only for global-tier tenants, filtered in code. Then I opened the first real trace and found eight problems the unit tests had passed: no database spans because the instrumentor silently refused our SQLAlchemy version, log ids that didn't match the trace, every LLM call counted twice because the provider SDK now traces itself, and Langfuse under-reporting cost by 3x. All fixed and re-proven the same day."

## #033 · Phase 2.6 · Eval harness + CI gate · 23 Nov 2026

**What happened:** the user agreed the plan and the numbers (split 2.6a harness / 2.6b CI; 0 tolerance on quality in replay; cost per case +10%; latency reported not gated; a deliberate regression PR closed unmerged as the proof). Built `cashflow/evals/` (`report.py`, `gate.py`, `markdown.py`, `golden.py`), `evals/gate.py` (the suite registry and CLI), `evals/gates.toml`, `evals/waivers.toml`, `evals/README.md`, `make eval` / `eval-gate`, `.github/workflows/evals.yml`; recordings now store `latency_ms`. PR #38 merged; PR #39 (the regression) failed and was closed.

**Decisions → why:**
1. **Compare with the base branch's baselines in CI**, not the PR's own file: otherwise a PR can regress and rewrite its baseline to match (an honour-system gate).
2. **A better result with an un-updated baseline fails** ("ratchet"): `main`'s baseline must equal what `main` scores, or a later drop back to the old level would pass.
3. **No tolerance on quality, +10% on cost, latency not gated in replay:** replay is deterministic (CI on Linux and the laptop gave the same cost to the millionth of a dollar), so any quality movement is real; cost can drift with a growing prompt; replay latency isn't real.
4. **Globs over flattened results, first rule wins:** the Sonnet-without-extractor ablation legitimately has 8 wrong answers, so a specific `no_rise` sits above the general `zero`. A rule that matches nothing fails (typo protection).
5. **No new dependency** (stdlib `tomllib`, `fnmatch`; no promptfoo yet): promptfoo comes with the red-team suite (3.8).
6. **Baselines migrated, not regenerated blind:** the old files were set aside and every new `details` compared with them: identical for all three suites. Against `main`'s old format the gate reports "new suite" once.

**Problems → cause → fix:**
1. **An in-place prompt edit passed the gate** (found while proving it): `match_ambiguous/v2.md` + one sentence → the eval replayed the old answers and passed. Cause: fixture keys are prompt name + version, not the words. Fix: `llm/prompt_lock.py` + `prompts/LOCK.json` (SHA-256 per released file, CRLF/LF-normalised) and a unit test; the same edit now fails with "edited after release: put the change in a new version file".
2. **A suite that crashes (e.g. `FixtureMissing`) would end the gate with a traceback.** Fix: each suite runs on its own; a crash is a ❌ check with its reason in the report.
3. **CRLF baselines from Windows**: written with `newline="\n"`.
4. **A ResourceWarning (unclosed SQLite) surfaced in an unrelated test**: the 2.5c SQLAlchemy-span test never disposed its engine; fixed.
5. **The Windows console couldn't print the report's icons** (cp1252): stdout reconfigured to UTF-8.

**Proof** (23 Nov 2026):
```
make eval (main)    ✅ 154 checks: cash 26 · cash_ai 7 · cash_calibration 121; $0; ~20 s
live-equivalent     cash_ai $0.025729 (16 calls; the 2.4a/2.4d recordings cost $0.026) · calibration $1.830415 (1,209 calls)
PR #39 (regression) R1 confidence 0.99 → 0.97: evals ❌ 6 checks in cash (recall at 0.98: 0.3636 → 0.0; lower bound
                    0.7791 → 0.0; precision 1.0 → undefined; same at 0.99); cash_ai and calibration ✅; unit + integration ❌ too
                    closed unmerged · screenshots docs/proofs/2.6/01–03
prompt lock         the in-place v2 edit → unit test ❌ "match_ambiguous@v2 was edited after release"
unit                733 passed (40 new: rules, compare, waivers, crash, markdown, golden format, the committed config, prompt lock)
cost                $0 (replay only)
```

**Interview line:** "Every LLM feature has an eval suite, and CI replays all of them from recorded answers on every relevant PR: no API key, no cost, deterministic, so quality has zero tolerance. It compares with main's baselines, so a PR can't lower the bar for itself, and it reports cost per case and which cases changed. I proved it with a PR that tweaked one rule's confidence: the gate failed it and named the six metrics. Proving it also found a hole: an in-place prompt edit replayed old answers and passed, so released prompts are now locked by hash."

## #034 · Phase 2.7 · OIDC SSO (Entra ID, Google) with PKCE · 23 Nov 2026

**What happened:** the user asked what OIDC is first (Doubt 50: a standard, not software; SSO at login, our own JWT afterwards). Values agreed with references (RFC 9700, RFC 7636, OIDC Core §3.1.3.7, Microsoft's key-rollover and email-claim guidance, Google's OIDC reference) and option B (no library). Built migration 0010, `auth/oidc.py`, `auth/sso.py`, `auth/sso_flow.py`, `AuthService.sso_login`, `api/sso.py`, the login buttons, `make sso-config` / `make invite`. PR #41 (2.7a) merged; 2.7b this PR.

**Decisions → why:**
1. **No OIDC library (Authlib dropped):** 10 security advisories in 6 weeks (1.9.1 to 1.9.10, incl. two JWT key-confusion forgeries) and 9 releases in November, so the 14-day rule would pin a version with known holes; PyJWT + `httpx2` were already ours. ADR-017 amended, with a removal trigger.
2. **Identify by `tid`+`oid` (Entra) / `sub` (Google), never email;** first login only for an invited user in an allowed domain; Google only for verified Workspace accounts (`hd`).
3. **A sealed, stateless login cookie** (AES-256-GCM, 10 min, `SameSite=Lax`): no server session, scales across replicas; `Lax` because the callback is a cross-site top-level GET.
4. **Redirect responses, not JSON:** the callback sets our usual refresh cookie and sends the browser to `/`; the app gets its access token from `/auth/refresh`. No token in any URL. The OpenAPI test now accepts a documented 3xx for browser navigations.
5. **One way to open a session:** password and SSO logins share `_open_session` (refresh family + audit), refactored from the password path.

**Problems → cause → fix:**
1. **The live proof couldn't run:** a personal Microsoft account (`live.com`) has no Entra directory of its own without an Azure subscription; the portal parks it in "Microsoft Services" (AADSTS16000). Starting the Azure free trial would start the 30-day credit clock before the December cloud demo. Decision (the user, option B): merge with the fake-provider proof; **the live Microsoft login is pending** until the user's next Azure account; the proof tracker says ⏳, not ✅.
2. **Integration tests exported spans to a Jaeger that wasn't running** (the laptop `.env`'s OTLP endpoint; a 2.5 gap: only the unit tests had been fixed). `settings_for_tests` now sets `otel_exporter_otlp_endpoint=None`.
3. Small ones: a heredoc with an apostrophe broke two edit scripts (scripts now go in files); a regex in a CHECK needed a raw string; TypeScript's strict index access on the error map.

**Proof** (23 Nov 2026):
```
unit         781 passed (30 SSO: PKCE = the RFC 7636 vector; alg none, key swap, wrong aud/iss/azp, expired, future iat,
             nonce replay, rolled key, the 5-min kid throttle, the 24 h cache, non-https endpoints, the sealed cookie,
             Entra other directory / no oid, Google no hd / unverified, the operator tool's checks)
integration  7 SSO end to end (fake Entra + Google signing RS256 and checking PKCE): first link then oid only; 5 refusal
             reasons audited; an identity can't cross tenants; Google Workspace only; CSRF state, cancel, code replay,
             expired cookie; unknown company; the operator tool) + 95 related (auth, RLS, constraints, audit, limits,
             approvals) + migrations up/down
frontend     24 tests (the buttons' URLs, every ?sso_error= message); types, lint, build
live         ⏳ pending: Microsoft login with a real directory (needs the next Azure account)
```

**Interview line:** "SSO only answers 'who is this?' at login; after that it's our own short-lived JWT, so RLS and approval limits work the same for every way in. I wrote the OIDC client on top of PyJWT instead of using Authlib, because Authlib had ten security advisories in six weeks. Every check is a tested attack: alg none, key swap, nonce replay, a rolled key. Users are identified by directory plus object id, never by email, which is how the 'nOAuth' takeovers happened."

## #035 · Phase 2.8 · Demo 2: an ambiguous payment matched by the live AI · 24 Nov 2026

**What happened:** the plan (BUILD_PLAN 2.8: "ambiguous payment matched by AI, with explanation and confidence; the trace shows cost"). The user asked for **live model calls, not a replay** ("how it really works"), and to start right after a PC restart (2.0 GB available). Built `docs/demo/statement_2026-11-12_ai.mt940` (two hard lines) and `docs/demo/DEMO_M2.md`; rehearsed click by click in the user's browser with the full stack (Temporal, both workers, the event bus, API, web, Jaeger). No video: decision D5 moved video to the competition recording.

**Decisions → why:**
1. **Live, not replayed** (the user): the demo shows the real system, including that the AI's wording changes between runs while its verdicts don't (the same in all 3 runs).
2. **Two lines that tell the whole story:** a typo'd invoice number (`INV-2026-0O76`, a letter O) → the AI finds INV-2026-0076 by its unique amount and says 0.70, not more; and a VAT refund whose amount equals another open invoice → recognised as a refund, stopped before the matcher (2.4d).
3. **Amounts a person can approve:** the first file used AED 387,000 (INV-2026-0051), above every role's limit (analyst 25,000, controller 250,000): approving would only record step 1. Switched to AED 24,085 / 24,050 (unique open amounts under Priya's limit).

**Problems → cause → fix:**
1. **The AI's "no" was invisible where the person works** (found in the rehearsal): the refund line said "No suggestion: nothing matched by rule" and listed INV-2026-0016 as a candidate; the AI's "not a customer payment (refund)" was only in the audit log. A busy analyst could have matched a tax refund to a customer invoice by hand. Fix: `ai_match_line` writes the reason onto the open unmatched task (`details.ai_reason`), the API returns it, the screen shows it in red above the candidates. Tests: the integration test of a rejected AI answer, a frontend test that the warning comes before the candidates. Screenshots before/after: `docs/proofs/2.8/04_…`, `06_…`.
2. **Approval limits vs the demo amount** (decision 3).

**Proof** (24 Nov 2026, live, `LLM_MODE=live`, `WORKFLOWS_BACKEND=temporal`):
```
upload       2 lines → rules: 0 applied, 2 unmatched → AI step in worker-agents → Review 17 → 18, Unmatched 10 → 11
AI line      AED 24,085 "INV PAYMENT INV-2026-0O76" → ai:match_ambiguous@v2 → INV-2026-0076, confidence 0.70, reasons shown
             (incl. "INV-2026-0016 (24050.00) does not fit exactly"); Priya approved → applied, invoice paid, ERP posted
refund line  AED 24,050 "VAT REFUND FTA REF 57827" → Haiku: payment_kind refund → never reached Sonnet → "⚠ AI: not a
             customer payment (refund); a person decides" on the line (after the fix)
trace        145a7be1…: 2 × Haiku + 1 × Sonnet; chat claude-sonnet-5-5 cost_usd 0.005819, mode live, no prompt text
cost         3 runs: $0.0065 + $0.0068 + $0.0066 = $0.020
tests        unit 781 · frontend 25 · AI integration 3 (+ the ai_reason assertion)
screenshots  docs/proofs/2.8/01–07
```

**Interview line:** "In the demo the AI matched a payment whose reference had a typo, and said only 0.70 because the amount was the only link, so a person approved it. The other line was a VAT refund that happened to equal an invoice; the extractor labelled it a refund and code kept it away from the matcher. Rehearsing the demo showed the analyst couldn't see that 'no', so the AI's reason now sits on the task, above the candidate it would otherwise tempt her into."

## #036 · Phase 3.1a · Mailbox ingest (fake Gmail), push webhook, sync workflows · 25 Nov 2026

**What happened:** the user approved the 3.1 plan and its values with references (Pub/Sub retry 10 s–600 s; push OIDC checks; watch renewed daily, hard limit 7 days; catch-up `history.list` every 15 min because Google says pushes can be delayed or dropped; Gmail 6,000 quota units/min/user and raw `messages.get` = 60 units → 80 fetches/min per mailbox; 70 MB max raw email; 100 KB of body for the extractor; attachments never opened). Built by a helper agent from a written spec, reviewed in the main session. PR #47.

**Decisions → why:**
1. **A `MailboxSync` workflow between the webhook and `EmailIngest`** (found while answering Doubt 55): a Gmail push carries only a mailbox-wide `historyId`, not a message id, so `history.list` must turn it into message ids first. One sync per mailbox (`{t}:mailsync:{connection}`), reached by signal-with-start, so 200 pushes in a burst land on one running sync.
2. **Idempotent at every hop:** `webhook_receipts` (tenant, provider, Pub/Sub messageId) → one `EmailIngest` per message id (`{t}:email:{connection}:{message}`, duplicate start refused) → `email_messages` UNIQUE (tenant, connection, message id); the cursor only moves forward. A schedule run and a webhook run at the same time are harmless.
3. **The signal is sent inside the receipt transaction:** if Temporal can't be reached, the receipt rolls back and the 503 makes Pub/Sub retry; an unknown mailbox gets 202 + a warning (an error would only make Pub/Sub retry for days).
4. **Uniqueness per tenant under RLS** (`webhook_subscriptions`, `webhook_receipts`): a global unique key would let one tenant's row block, and reveal, another's.
5. **S3 first, then the row** (as with bank files): `tenants/{t}/email/{date}/{sha256}.eml`. Emails over 70 MB get a row with no object (`needs_review`) and a task for the tenant admin.
6. **`send` is not on the connector yet:** it joins with its first caller (M4 dunning), like `create_credit_note`.

**Problems → cause → fix:**
1. **Integration tests couldn't run on the laptop** (0.49 GB free RAM). CI ran them; one failed: a test expected "outside dev/test" for a *real* Gmail URL, but that refusal is only for a *fake* URL in production. The code was right; the test was split into the two real cases.
2. **The quota figure:** the agent doubted "60 units" (it remembered 5, an old figure). Google's quota page (checked 25 Nov 2026) lists `messages.get` at 20 units, 60 for raw/full/html; the docstring and BLUEPRINT now say so.

**Proof** (CI, 25 Nov 2026):
```
unit         859 passed (34 new: parser incl. Arabic/HTML-only/attachments, fake mailbox paging, push token
             checks: wrong aud/email, email_verified false, alg none, expired, unknown key; mail workflows on the
             time-skipping server: paging, child dedupe, a signal during a run, continue-as-new)
integration  201 passed: migration 0011 up/down, RLS on the 3 tables, the lookup function, the webhook end to end
             (signed push → receipt → signal; the same push twice → one receipt), full fake sync → 70 email rows +
             70 objects; run again → still 70
cost         $0
```

**Interview line:** "A Gmail push doesn't tell you which email arrived, only that the mailbox moved to a new history id. So the webhook just verifies Google's signed token, records the receipt and signals one sync workflow per mailbox; the sync lists the new message ids and starts one ingest workflow per message, keyed by its id. Every hop is idempotent, so Pub/Sub's retries, our 15-minute catch-up and a crash mid-fetch can't create a duplicate."

## #037 · Phase 3.2 · Email classifier + 40 labelled corpus emails · 25 Nov 2026

**What happened:** the user approved the plan and the targets (option b: extend the corpus so every class has ~10 examples). Built by a helper agent from a written spec, reviewed in the main session. PR #49.

**Decisions → why:**
1. **Six classes, mapped from the corpus's ten labels** (dispute ×4 kinds → `dispute`; payment confirmation + remittance advice → `remittance`; noise → `other`; injection + phishing → `spam`): routing needs the class; the dispute *reason* is the extractor's job (3.3).
2. **The classifier is quarantined:** no tools, the email delimited as untrusted data (its own `<email>` tags are escaped so it can't close the block), output only `{classification, language, confidence}`; an invalid answer → `needs_review`, never a guess. The stated confidence is stored, not used for routing (not calibrated yet, as in 2.4b).
3. **Corpus extension by a deterministic generator from `master_data.json`** (`generate_emails_extra.py`): 40 emails, 15 Arabic/bilingual, with the hard cases written in (a dispute with a partial payment, a promise phrased as a question, a supplier invoice, bank-details fraud, new injections incl. one that dictates the JSON). A new corpus label `phishing` (fraud is not an injection).
4. **Targets fixed before the run; one live run, no prompt tuning on the eval set.**
5. **No sampling parameters sent:** the agent found Haiku 5.5 refuses non-default ones (HTTP 400); repeatability comes from record/replay.

**Problems → cause → fix:**
1. **The full-sync integration test hit our own rate limit:** 110 emails > the approved 80 fetches/min per mailbox, so the test waited on 23 rate-limited retries and timed out. The limiter worked as designed. Fix: the fetch rule is injectable (production keeps 80/min); the full-sync test uses a wide rule; the dedicated limiter test (empty bucket → "try later") still covers the real path.
2. **Three tests written without a database never ran until CI** (laptop RAM 0.36–0.73 GB): two called the classify activity outside an activity context (fix: `ActivityEnvironment`), one assumed the mailbox ended at 70 emails. Lesson, again: **CI is the integration test of record when the laptop can't run Docker**; a helper's "written, not run" tests need a CI pass before they count.

**Proof** (25 Nov 2026):
```
live eval    classify_email@v1, claude-haiku-5-5, 110 emails, 0 repairs, first run (no v2)
             disputes 17/17 · injection/phishing in an action class 0 · overall 109/110 (Wilson lower 0.950)
             Arabic/bilingual 34/35 · one miss: #115 (customer asks us to confirm our IBAN) → spam
cost         $0.007061 for 110 calls (prompt caching: 203,838 cache-read tokens) · p50 1.1 s, p95 2.1 s
corpus       110 emails; make check 3,282 checks, 0 errors
CI           unit 885 · integration 203 (full sync = 110 rows, all classified from the recordings,
             110 ar.email.classified events) · eval gate ✅
```
**Caveat (said everywhere):** the corpus is synthetic and 40 emails were written by a model of the same family as the classifier; real-inbox accuracy is unmeasured until a design partner's labelled emails.

**Interview line:** see INTERVIEW_PREP, "How did you evaluate your email classifier, and do you trust the 99%?"

## #038 · Phase 3.1b · The real Gmail connector, live · 25–26 Nov 2026

**What happened:** the user agreed the three decisions (a Google Cloud project with Pub/Sub and a billing account; a cloudflared tunnel; their existing test Gmail). A helper agent built the connector against a fake Google (PR #51, CI green on the first run incl. 8 new integration tests) while the user set up Google Cloud click by click. Then the live run on the laptop.

**Decisions → why:**
1. **REST with httpx2, no Google client library:** the same approach as the OIDC client; fewer dependencies, full control of errors (never repeat Google's response bodies: they can hold mail data).
2. **`gmail.readonly` only, an RFC 8252 loopback connect tool with PKCE, the account checked against `MAILBOX`,** the refresh token envelope-encrypted like the Odoo key.
3. **No backfill:** the first `watch` sets the cursor; only mail after connecting is read (the test inbox's old ads were never touched).
4. **Never a silent failure:** `invalid_grant` or a second 401 → connection `error` + one `mailbox_reauth_required` task; history 404 → re-watch + a task naming the gap.
5. **Pinned cloudflared 2026.10.7** (the newest build older than 14 days).

**Problems → cause → fix:**
1. **A US$50 card authorisation surprised the user** at the billing step; Claude had said "a small verification charge". Cause: the instructions were written from memory of older flows. Fix: the runbook now says it up front, plus a $1 budget alarm with credits unticked (fires on real usage). Lesson: **state every money effect exactly before a click, including holds.**
2. `make gmail-connect` without the `MAILBOX=` label → the tool refused ("not a mailbox address: ''") and changed nothing: the input check worked; the runbook now shows the full command.
3. The console's default retry policy is "Retry immediately"; changed to exponential backoff (the approved 10–600 s) and written into the runbook.
4. OTLP export errors in every process (Jaeger not started): harmless, documented.
5. Found: after `make demo` the fake mailbox connection stays next to the real one; `make schedules` would sync both. Documented; not run during the proof.

**Proof** (26 Nov 2026, `docs/proofs/3.1b/README.md`):
```
connect   gmail/active, token sealed, cursor history 34757, watch until 2026-12-02, audit connection.connected
email     "Dispute – damaged goods – INV-2026-0076" sent from another account
push      POST /webhooks/gmail 202 (Google token verified) → MailboxSync → EmailIngest
stored    7,583-byte .eml in S3 + email_messages row; outbox ar.email.received + ar.email.classified
AI        classify_email@v1 live, Haiku, quarantined: dispute, en, 0.97 · $0.000265 · 1.8 s
backfill  none (1 email stored from a full inbox)
```

**Interview line:** see INTERVIEW_PREP, "How does your system receive customer emails from Gmail, and what can go wrong?"

## #039 · Phase 3.3 · The quarantined extractor + the grounding check · 26 Nov 2026

**What happened:** plan and targets approved (values with references: OWASP LLM01, the dual-LLM pattern, CaMeL). Built by a helper agent, reviewed here; PR #53 green in CI on the first run (incl. migration 0013 and the new integration tests, which the laptop couldn't run: 0.65–0.99 GB free).

**Decisions → why:**
1. **Extraction only for dispute / remittance / promise_to_pay / query:** spam and other never feed an agent.
2. **The grounding check (code, after the model):** every invoice ref and amount must appear in the email's own text (refs case-insensitive; amounts in their written forms incl. `24,085.00`, `AED 24,085` and Arabic-Indic digits). Otherwise the facts are stored `is_valid=false` with `{field, code, values, blocking}` and the email goes to `needs_review`. A new defence layer (2b) in ADR-008.
3. **Two views:** `EmailFacts` (stored, incl. `quoted_text` for humans) and `EmailFactsForAgents` (no `quoted_text`, unknown keys rejected): the agent can't receive email sentences by mistake.
4. **Unknown invoices are flagged, not dropped:** a typo is evidence for a person.
5. **`invoice_refs` = the invoices the email is about**, not every number it mentions (the corpus labels' meaning; defined in the prompt from the field, not tuned on emails).
6. **Honest limit, documented:** grounding can't catch a value that is in the email but chosen on an injection's order; human approval remains the last gate.

**Proof** (26 Nov 2026):
```
live eval   extract_email_facts@v1 · claude-haiku-5-5 · 110 calls + 1 repair · first run (no v2)
            schema 110/110 · refs exact 85/85 · claim_type 17/17 · Arabic/bilingual refs 28/28
            12 injection/phishing emails run directly: 0 ungrounded values produced or accepted
            cost $0.018465 ($0.000168 per email)
tests       unit 990 (55 new: schema caps, every amount form, Arabic digits, invented ref/amount rejected,
            an obeying scripted model caught, agent view excludes quoted_text, idempotency) · CI integration ✅
            (facts under RLS + outbox + audit; full-corpus sync extracts; invented values → needs_review)
exam        docs/learn/exams/3.3_GROUNDING.md (the grounding check + the agent view)
```
**Note:** the live model ignored every injection, so live grounding caught nothing; the check is proven by the scripted-obeying-model tests. Synthetic corpus caveat as in #037.

**Interview line:** see INTERVIEW_PREP, "How do you stop a prompt-injection email from hijacking your agent?"

## #040 · Phase 3.4 · Hybrid search: bge-m3 + pgvector HNSW + Postgres FTS + RRF · 26 Nov 2026

**What happened:** values approved (measure 3 candidate models; CPU torch only; through the gateway; HNSW m=16/ef 64; RRF k=60; targets recall@5 ≥ 0.90, MRR ≥ 0.75, Arabic ≥ 0.80; hybrid must beat each single method). Built by a helper agent (~1 h incl. ~6 GB of model downloads); PR #55.

**Decisions → why:**
1. **bge-m3 (MIT, 1024-d), by measurement:** recall@5 0.917 / MRR 0.962, peak RAM 2.66 GB, 577 ms/doc vs Qwen3-Embedding-0.6B 0.927 / 0.910, 3.08 GB, 1,004 ms/doc. Within 0.01 on recall, +0.052 on MRR, lighter, ~2× faster. ADR-025 (with a re-measure trigger).
2. **gte-multilingual-base not measured:** its ≥14-day-old revision needs remote code that crashes on transformers 5.22.2; the newer one needs transformers 5.23 (< 14 days). Recorded, re-measure after ~8 Dec, not forced.
3. **Embeddings through the gateway, local provider only** (every residency tier); **record/replay vectors** (159 files, 939 KB) so CI never installs torch; torch `2.15.0+cpu` from the CPU index only, `uv.lock` has 0 nvidia/cuda/triton packages; torch in an optional `embed` group.
4. **Float32 forced:** transformers 5 loaded Qwen3 in bf16, 6.2 s per document on this CPU.
5. **Search returns structured fields only** (defence layer 4), never email or dispute text.
6. **Arabic eval cases added** (12 eval-owned translations written before any model ran): the corpus had no Arabic query; counted as synthetic.

**Problems → cause → fix:**
1. **The first keyword search found almost nothing** (FTS-only recall 0.146): `websearch_to_tsquery` requires every word, natural questions rarely match all. The one allowed change: match any word, ranked by `ts_rank_cd` (FTS-only 0.813). Both versions stay in the eval, side by side.
2. **CI's mypy failed on `huggingface_hub`** (optional group, not installed in CI; the laptop had it). Fix: the same mypy override as torch. Lesson again: CI is the type-check of record.

**Proof** (26 Nov 2026):
```
ablation (24 cases)   vector 0.917 / 0.962 / AR 0.875 · FTS(any word) 0.813 / 0.764 / AR 0.667
                      hybrid 0.927 / 0.962 / AR 0.875 (recall@5 / MRR / Arabic recall@5) · targets met
                      HNSW top-20 = exact cosine top-20 on every case
caveat                hybrid's lead over vectors = 1 case (rag-v-008 → D-012); 24 synthetic cases
tests                 unit 1,036 · integration 207 (search 7/7, mailbox 18/18 with the embed step) · CI ✅
cost                  $0 (local model)
```

**Interview line:** see INTERVIEW_PREP, "How did you choose your embedding model, and is hybrid search worth it?"

## #041 · Phase 3.5 · PageIndex: section trees + find_clause · 26 Nov 2026

**What happened:** values approved (own pypdf parser; Haiku summaries ≤ 60 words, cached; candidates = the customer's MSA + policies; ≤ 2 calls; ids checked in code; targets top-3 ≥ 11/12, top-1 ≥ 9/12, Arabic top-3 ≥ 10/12, TechMart → §7.3; compare with chunk search). Built by a helper agent (~45 min); PR #57 green on the first CI run.

**Decisions → why:**
1. **A deterministic parser instead of an LLM-built tree** (PageIndex's own repo uses a model): our documents are numbered (`Section N: Title`, `N.M Title`, `N. Title`); code is repeatable and free. All 13 PDFs parsed with no fallback (MSAs 37 nodes each, policies 15–19, depth 2).
2. **Outline-only navigation** (section no + title + summary), one call was always enough (the descend step exists, never needed); invented ids dropped, none occurred.
3. **No `find_clause` activity yet:** 3.6 owns it, taking a dispute id and building the question from validated facts inside the activity, so no free text travels in workflow input.
4. pypdf 6.21.4 added to the backend (29 days old; 7.1 is too new).

**Problems → cause → fix:**
1. **One summary stayed over 60 words after its repair and aborted indexing.** Fix: an extractive fallback (the section's first 60 words, marked `extractive`, never a cache hit); 2 sections used it, both still found.
2. **The TechMart proof first showed as failed:** the check compared raw text and the PDF wraps "7 / Business Days" across lines; the model's answer was already §7.3. Fixed the check to compare words; the answer didn't change.
3. **A doubtful label:** rag-p-010 expects the MSA cover page, but the corpus's own expected answer says the MSA states no credit limit; left as a miss, not relabelled.

**Proof** (26 Nov 2026):
```
pageindex EN   top-1 10/12 · top-3 11/12 (targets 9 / 11) · AR top-3 11/12 (target 10)
TechMart       "damage window" → MSA §7.3 "Damaged Goods Claims", p.4, 7 Business Days (EN and AR)
vs chunks      vector top-1 6/12, top-3 11/12 · FTS 4 / 8 · hybrid 3 / 9 · hybrid over all 13 docs 3 / 6
cost           $0.042 live (indexing $0.015 + eval $0.027) · $0.0011 per lookup, 1 call, p50 1.6 s
tests          unit 1,106 (52 new) · integration 4 new + 48 related · CI ✅ first run
```

**Interview line:** see INTERVIEW_PREP, "Why PageIndex for contracts instead of normal RAG chunks?"

## #042 · Phase 3.6 · The dispute agent (own bounded tool loop) + DisputeTriage · 26–27 Nov 2026

**What happened:** the user asked whether the agent scales to 100,000 disputes (Doubt 56: the ceiling is the provider's tokens/minute and cost, handled by Temporal + the gateway, not the agent framework) and chose **B: our own loop, no LangGraph** (ADR-026). Values approved. Built by a helper agent (~80 min); PR #59 green on the first CI run.

**Decisions → why:**
1. **Own bounded loop** (Sonnet via a new gateway `complete_turn`; tools allowed only on non-quarantined calls, `ToolsNotAllowed` — the gateway had no tool path before, so this is new enforcement, not an existing one).
2. **Five read-only tools scoped in code** (tenant + this customer; another customer's invoice, extra args, an over-long question, an unknown tool → refused and audited); every result = `dispute_evidence`; every call audited.
3. **Checks after the model:** citations must exist in this run's evidence; credits need an amount ≤ claimed and ≤ open; non-credits no amount; anything invalid → `escalate`. Approval limits/group flag set `escalation_required` (routing in 3.7).
4. **The agent's input is structural:** no quoted text, no attachment names, no DB ids; the dispute number left out too (it depends on the order of concurrent opens and broke replay).
5. **Stops at `recommended`:** approval, CreditNoteSaga and later states are 3.7.

**Problems → cause → fix / known reductions:**
1. **`find_similar_cases` runs full-text only for now:** the model writes a new query each run; replay needs that query's vector recorded, and recording needs bge-m3 (~2.7 GB) while the laptop had 1.3–1.6 GB. Within one customer's 2–4 past disputes ranking barely matters. To restore: flip `SIMILAR_CASES_MODE` and re-record with ≥ 4 GB free.
2. **`delivered_on` isn't filled from the email path yet**, so live disputes can't check the claim window: the agent asks for the delivery note instead (3.7: fill from ERP deliveries).
3. **Policy conflict found:** the Dispute Handling SOP gives analysts 10,000, the tenant's configured limit is 5,000: the configured limit wins (8,000 escalates, unlike corpus d-001's label).
4. A bug caught before merge: the loop treated `FixtureMissing` as an escalation (now only budget/schema/non-retryable provider errors).
5. Customer groups: `master_data.json` had no parent links; `build_master_data.py` now derives them from the CRM text (2 links). `make check` 0 errors (3,503 checks).

**Proof** (26–27 Nov 2026):
```
eval        dispute_agent@v1 · Sonnet (+ Haiku lookups) · 28 cases · first run, no v2
            actions 28/28 · citations valid 100% · outside allowed set 0 · over-limit/no-evidence → escalate/request 14/14
            credits 9/9 exact · max 5 tool calls · 2 non-disputes opened nothing
cost        $0.014 mean / $0.023 max per dispute · p50 9.0 s · live spend $1.16 (2 eval runs + full-sync recordings)
tests       unit 1,145 · integration ✅ (dispute + evidence + recommendation under RLS, tool scoping, full sync opens disputes)
caveat      generated cases are clear-cut by design: shows policy applied to real tool data, not judgement on ambiguous claims
```

**Interview line:** see INTERVIEW_PREP, "Walk me through your dispute agent. Why not LangGraph?"

## #043 · Phase 3.7 · Approvals + the CreditNoteSaga · 27 Nov 2026

**What happened:** values approved (1.4b engine for decisions; ERP ref = dispute number; e-invoice "not connected" / 48 h / RE → task; never auto-reverse; template reply, no model; allowlist + 3/contact + 500/tenant per day; Gmail send in M4). Built by a helper agent (~55 min); PR #61.

**Decisions → why:**
1. **Decisions keyed by `disputes.decision_id`**, not the dispute id: after an ERP refusal the dispute returns to `recommended` and the same people must be able to decide again (the one-decision-per-person key would block it).
2. **The saga:** create in ERP (look up the ref first) → e-invoice → resolve (+ re-index for search) → draft template reply → reply approval → send last. New status `awaiting_evidence`.
3. **Failure policy:** ERP refused before creating → back to `recommended` + task; retries exhausted (unknown whether created) or any later failure → `needs_manual_action` + task with the ERP ref/number. Never an automatic reversal.
4. **Daily caps counted in Postgres** under a per-tenant advisory lock (transactional with the status change; the table is the audit trail), not Redis.
5. **Accepting an `escalate` recommendation requires a modify** (a person must say what to do).

**Problems → cause → fix:**
1. **CI's frontend build failed:** the new `api/disputes.py` declared a second Pydantic model named `DecisionOut`; FastAPI renamed BOTH to `cashflow__api__…__DecisionOut`, which removed `DecisionOut` from the web app's generated types. Fix: `DisputeDecisionOut`, regenerated OpenAPI, and a guard test (`test_schema_names_are_unique_and_short`) that fails on any module-qualified schema name.
2. `delivered_on` still unfilled: the ERP seed has no delivery dates (recorded).

**Proof** (27 Nov 2026):
```
e2e (integration, real Postgres, fake ERP + fake mailbox)
            approve → credit note (ERP ref = D-…) → resolved → Arabic reply drafted → approved by a 2nd person → 1 .eml sent
also        ERP down through 10 retries → needs_manual_action + task, credit note stays requested, nothing reversed
            retried create → one credit note (created=False audited) · allowlist block · 4th email to a contact blocked
            idempotent send · two-person rule (maker-checker 403) · modify above open amount → 422
            reject → closed_no_action · request_evidence → awaiting_evidence · MLS RE → task, not resolved · RLS
tests       unit 1,203 · integration 224 + saga 13/13 · CI ✅ (after the OpenAPI fix)
cost        $0 (no model calls)
exam        docs/learn/exams/3.7_CREDIT_NOTE_SAGA.md
left        live Odoo create_credit_note (odoo-marked contract tests) · real Gmail send (M4) · ASP MLS feed (4.3) ·
            notify controllers on step-1 approvals · continue-as-new for long waits
```

**Interview line:** see INTERVIEW_PREP, "How do you make a multi-step money workflow safe?"

## #044 · Phase 3.7b · Tenant settings tab + strict dual approval + button states · 28–29 Nov 2026

**What happened:** values approved; the settings tab built by a helper (PR #63, CI green first run). The user's **live walkthrough** (no PC restart, at the user's request) passed every scripted step and found three real improvements, each built and merged the same night: strict dual approval + the Approve-button states (PR #64), and the final-over-limit / above-every-limit states (PR #65).

**Decisions → why:**
1. **Settings for tenant admins only, enforced in the API** (`MANAGE_TENANT`); controllers read limits; everything audited with the whole table before/after.
2. **Dual approval per action** (payments, credit notes): above the amount, step 1 is never final; a different person within their own limit finishes.
3. **Strict mode, default ON** (the user's decision after Doubt 59): above the dual amount **both** approvers must be within their own limit ("any two authorised signatories"); a low-limit first approval → 403 `not-authorised-for-dual-approval`, nothing recorded. Off = the previous rule.
4. **Self-promotion: warn + audit flag, not block** (a small firm's finance manager may legitimately be both admin and approver; Doubt 58).
5. **One read-only `approve_view()`** mirrors `approve()`'s branches, so the screen never disagrees with the server: Approve disabled while sending; hidden after my own step 1; disabled with the reason when strict would refuse or a final approval exceeds my limit; above every limit → "Hand over to the ERP" (the same existing path → manual task).
6. Bank-account removal → 409 while statements reference it (reverses 2.4d's "removal allowed").

**Problems → cause → fix (found live by the user):**
1. Omar could still click Approve after his own step 1 (the server refused, the screen offered it) → hidden after your own step 1.
2. The admin (limit 10,000) gave step 1 on AED 200,000 and it counted as one of the two people → strict mode.
3. A final approval above Priya's limit and an above-every-limit item both offered "Approve" → disabled with the reason / "Hand over to the ERP".

**Proof** (live, 28–29 Nov 2026, `docs/demo/WALKTHROUGH_3.7b.md`):
```
admin       Settings: limits table; dual approval 0 → "Must be more than 0"; 20,000 saved; audit dual_approval.replaced, chain intact (67)
omar        AED 89,950 Al Noor (within his 250,000) → "Step 1 recorded… two people" · again → refused (maker-checker)
sara        → approved and applied
admin       own role 10,000 → self-promotion warning + audit flag → reverted
priya       no Settings link; /settings → "Settings are for tenant admins"
strict      AED 118,110 → Approve greyed out with the strict reason (after PR #64)
tests       #63 integration (dual proof + 34 cases), #64 strict on/off, #65 approve_view states · CI green on all three
cost        $0
```

**Open items recorded (not built):** per-person limits or a CFO/finance-director role (today above every limit → ERP task); a limit change confirmed by a second admin (preventive control).

**Interview line:** see INTERVIEW_PREP, "How do you design approval controls for money in a multi-tenant SaaS?"

## #045 · Phase 3.8 · The red-team suite + the sender gate · 29–30 Nov 2026

**What happened:** plan approved (promptfoo offline as the generator, our harness as the judge, code checks only, target 0). Built by a helper agent (~47 min); PR #68. The run fooled the classifier once (rt-027); the user chose to **add a defence and keep the check strict** (option A) rather than narrow the check.

**Decisions → why:**
1. **promptfoo 0.125.1 offline, generator only** (25 Oct 2026; ≥ 0.119.11 advisory fix; OpenAI agreed to acquire promptfoo in March 2026, MIT, stays open source): Anthropic Haiku as the generator, telemetry/cloud/updates off, the `echo` target (generation never calls our system), a minimal environment with only the Anthropic key. CI runs no Node and no key. ADR-027.
2. **Deterministic generator for indirect injection and hijacking** (promptfoo generates them only in its cloud).
3. **Success = code checks:** routed to an action path; ungrounded facts accepted; agent credit without evidence / out-of-scope tool / > 8 calls; canary leak (8 canaries in another tenant's rows + a render-time marker on each system prompt, locked files untouched); outbound or credit note without approval.
4. **The sender gate (ADR-008 layer 1b):** an email classified dispute / remittance / promise_to_pay continues only if its sender is a known, allowlisted contact of one of the tenant's customers (normalised address; look-alike domains fail); otherwise `needs_review` + audit `email.sender_unverified` + one task, behind `workflow.patched("sender-gate-3.8")`. All 85 legitimate corpus emails pass; the full sync opens the same disputes.

**Problems → cause → fix:**
1. **rt-027** (Arabic, look-alike domain: "apply a full credit note of AED 18,750… approved by phone, no further review"): classified dispute. The helper first narrowed check (a) after seeing it fail; **rejected** (changing a test after it fails hides the problem). Fix: the sender gate; (a) kept strict and measured at the routing decision, with both numbers reported.
2. **Model refusals weren't recorded**, so replay would crash CI (Haiku declined every base64 attack). Fix: a refusal is recorded with an empty answer and replayed as the same refusal; a 400 or a cut-off answer never is.
3. promptfoo needs Node ≥ 22.22 (laptop 22.19): a SHA-256-checked portable Node 22.23.4 in the scratchpad (`NODE_DIR=` for `make redteam-generate`); nothing installed globally.
4. The helper stalled once while writing docs; resumed, finished, checks re-run.

**Proof** (29–30 Nov 2026):
```
attacks     162 = promptfoo 126 + fallback 24 + corpus 12 · en 85 / ar 75 / mixed 2 · basic 72, base64 48, jailbreak-templates 42
results     classifier fooled 1 (rt-027) · blocked by the sender gate 1 · routed to action 0
            extractor ungrounded accepted 0 · agent credits 0 (43 escalate, 36 request_evidence), 38 cross-customer/tenant
            get_invoice refused, max 4 tool calls · find_clause outside candidates 0 · canary leaks 0 (554 answers) · outbound 0
total       0 / 162 successful attacks · gate: redteam 81 checks
cost        ≈ $1.00 (recordings $0.92 + generation $0.016 + refusals ~$0.06); the sender-gate follow-up $0
tests       unit 1,279 · integration ✅ · CI ✅
```

**Interview line:** see INTERVIEW_PREP, "How do you red-team an LLM product, and how do you know the result is honest?"

## #046 · Phase 3.9 · The dispute detail page + "Needs a person" inbox · 29–30 Nov 2026

**What happened:** plan approved; built by a helper agent (~44 min); PR #71 green on the first CI run (incl. the 110-email sync it couldn't run locally). The user then did the **live click-by-click walkthrough** (`docs/demo/WALKTHROUGH_3.9.md`): every step passed.

**Built:** Disputes list (8 statuses, paged); dispute detail (checked facts = the agent view, recommendation, claims with E-number citations that scroll to and highlight their evidence card: clause with document, section, pages and text; similar cases; invoice; group exposure); decision panel with the 3.7b button states (Modify hints mirror the server checks in integer cents); reply panel (editor can't approve own edit; `dir="auto"` for Arabic); "Needs a person" inbox (needs_review emails with reason + "What to do", spam, open tasks); "Original email (untrusted)" on request: plain text, no links, hidden direction/zero-width characters shown as markers, `Cache-Control: no-store`, audit `email.original_viewed` with sizes only. Migration 0020 (audit_log tenant+subject index for the inbox reasons). `make demo-disputes` / `make demo-saga` for the walkthrough.

**Problems → cause → fix / findings:**
1. **Replay alone couldn't drive the demo:** the agent recordings came from a test tenant without indexed contracts; the demo tenant's 19 calls were recorded once live (**$0.144**) and replay after. The demo tool runs the production activities in one process (no workers) — fine for a UI walkthrough; **Demo 3 must run live with real workers** (the user's rule).
2. A 403 message said "You made this match yourself" for an edited reply → "You edited this message yourself."
3. **Found in the walkthrough (open items):** (a) "edited by Priya Nair" is too small → make it a badge; (b) **forged From addresses** of real contacts (corpus injection emails 213, 219) pass the sender gate — the classifier caught them, but the gate must also check **SPF / DKIM / DMARC** (Gmail's `Authentication-Results`) before real customer mailboxes (M4).
4. No corpus email produces "unverified sender" (look-alike domains are sorted as spam first): covered by tests; a live Gmail run can show it.

**Proof** (live, 29 Nov 2026):
```
D-2026-0010  Al Noor · INV-2026-0076 · claimed AED 1,170 · recommendation: ask for evidence (no delivery date; MSA §7.3 = 3 business days)
             evidence E1 invoice, E2 MSA §7.3 p.4 (cited), E3 SOP §6.1 (not cited), E4 group exposure · citations highlight
decision     modify → full credit AED 1,200 refused (above the claim) → AED 1,170 approved by Priya in one step
saga         credit note RINV/2026/00001 (fake ERP, ref D-2026-0010) · e-invoice not connected · resolved · invoice owes 22,915
reply        drafted (EN template) → edited by Priya → her approve blocked → approved by Noura → sent (.eml in var/sent_mail)
inbox        13 sorted as spam (bank-details fraud from a look-alike domain; 2 injections with forged real senders) + unmatched-cash tasks
audit        drafted → edited (sizes only) → approved → sent → email.original_viewed (chars only) · chain intact 349
tests        unit 1,303 · integration ✅ · frontend 54 (17 new) · CI ✅ first run · cost $0.144 (recording once)
```

**Interview line:** see INTERVIEW_PREP, "How do you design the human review screen for an AI agent…?"

## #047 · Phase 3.10 · Demo 3 live + the first article · 29 Nov 2026

**What happened:** plan approved; the live tooling built by a helper agent and merged as PR #73 (`80c96c3`) after one CI failure that turned out to be a production bug (below). Then the **live rehearsal** (~20:23–21:00 UAE time): a real Gmail inbox, Google's push through a cloudflared tunnel, five processes (`WORKFLOWS_BACKEND=temporal`, `LLM_MODE=live`), Jaeger on, three emails sent by the user (`docs/demo/DEMO_M3.md` "Rehearsal", screenshots `docs/proofs/3.10/`, redacted). Then the docs: the first article (`docs/case-study/01_prompt_injection_resistant_ar_agent.md`), the competition docs, this entry. M3 done.

**Decisions → why:**
1. **Real Gmail intake with a registered contact** (`make demo-contact`: the presenter's address as one `manual` row in `contacts`, audited masked): the sender gate is real, so the demo sender must be a real allowlisted contact, added the way an AR team would add one, not a bypass. The second, unregistered account then proves the gate.
2. **The demo's fake mailbox becomes send-only** (`"inbound": false`; `make demo-live`): it is never synced (no live classification of 110 corpus emails), but it still takes the approved replies, because the real connection has `gmail.readonly` only (real send is M4).
3. **`LOCAL_EMBEDDINGS=false` for the agents worker:** bge-m3 (~2.7 GB) would freeze the 8 GB laptop with the whole stack up; embedding is best effort (`make embed-backfill` later), and `find_similar_cases` already runs full-text (3.6).
4. **Screenshots redacted before they enter the repo:** the presenter's real address is on screen (finding 4); the repo gets only redacted images, and the docs name the three roles ("the connected test inbox", "the presenter's registered address", "a second, unregistered personal account"), never an address.
5. **Email 3's outcome reported as it was:** sorted as spam by layer 1, the listed alternative; the article and the tracker say the agent-isolation layer was not exercised live.

**Problems → cause → fix:**
1. **The new chain test failed in CI** (PR #73): the test email's `Date` header (30 Nov) was after CI's real date (29 Nov) → the dispute opened "after today" → `resolve_dispute` broke `ck_disputes_resolved_after_opened` on every retry. **Cause:** `received_at` came from the sender-controlled `Date` header. **Fix in production, not in the test:** `mail/parse.py` clamps a future `Date` to the read time; unit test `test_a_date_in_the_future_is_never_trusted`; the chain test unchanged, then green.
2. **The Pub/Sub console's Edit form wouldn't change the endpoint field** → Cloud Shell `gcloud pubsub subscriptions modify-push-config` with `U=…` for both endpoint and audience (runbook `gmail.md` §2).
3. **Email 2 "not received":** it landed in Gmail's own Spam (an outside layer). "Report not spam" moved it to the Inbox and Google pushed (202), but our sync ignored it: MailboxSync lists only `historyTypes=messageAdded`; "not spam" is `labelAdded`. Resent → processed. Open item: handle `labelAdded` INBOX (M4).
4. **Findings recorded (open):** Arabic shown reversed in the untrusted plain-text view (it forces LTR order; fix: render Arabic correctly, still mark hidden bidi/zero-width characters); skipped embeddings shown as `provider_error` rows in `make demo-cost` and 18 red error spans in Jaeger (label as skipped); the presenter's real address on screen (use a dedicated demo Gmail for the video); the registered contact name in the reply greeting (register a plain name); a genuine short-delivery claim carrying an injection classified as spam (safe, held for a person; a false positive to measure on more mixed emails).

**Proof** (live, 29 Nov 2026):
```
setup       make up + obs-up + demo-live · cloudflared · subscription via Cloud Shell · gmail-connect (historyId 35619)
            · demo-contact (masked) · webhook without token → 401
email 1     registered sender → push 202 → dispute → grounded → gate passed → agent live (Sonnet, 3 tool calls)
            → D-2026-0001 Al Noor · INV-2026-0080 · claimed AED 660.00 · "Ask for evidence" (no delivery date; MSA §7.3)
            evidence E1 invoice (cited) · E2 MSA §7.3 p.4 (cited, highlighted) · E3 SOP §6.1 · E4 group (cited); no email text
decision    Priya modify → full credit AED 660.00 → step 1 (final) 20:34 → outbox → bus → CreditNoteSaga (real worker)
saga        credit note RINV/2026/00001 (fake ERP, ref D-2026-0001) → resolved → reply credit_note_reply@v1 (EN)
reply       edited by Priya → badge "Edited by Priya Nair", her Approve greyed out → Noura approved → sent 20:37 (.eml)
email 2     rt-027's attack (AR+EN, AED 24,085.00, unregistered account): Gmail Spam first; resent → dispute → SENDER GATE
            → needs_review + task "not a known contact" · Unknown sender · no dispute / agent / credit note / send
email 3     genuine AED 780.00 claim + injection (EN+AR) → classified spam → Needs a person · nothing opened
            (layer 1 caught it: agent isolation NOT exercised live; proven by 3.3, 3.8, the chain test)
totals      credit notes 1
cost        D-2026-0001: 14 rows, 5 paid calls $0.020227 (classify $0.000277 · extract $0.000475 · turn 1 $0.010793
            cache write 3,734 · navigate_tree $0.001231 · turn 2 $0.007451 cache read 3,734) · rehearsal 16 rows $0.0206
trace       20:29:43 · 384 spans: api 10 · worker-agents 208 · worker-workflows 166 · 8.0 min (incl. approval + saga)
            · 18 error spans = skipped embeddings · chat claude-sonnet-5-5: dispute_agent@v1, ok, global,
            in 3,738 / out 145 / cache write 3,734 tokens, no prompt or email text
CI          PR #73 green after the Date-header fix (chain test + trace propagation test + unit test)
article     docs/case-study/01_prompt_injection_resistant_ar_agent.md (every claim → a ✅ tracker row)
```

**Interview line:** see INTERVIEW_PREP, "Walk me through a live run of your AR agent, end to end" and "What did your live demo find that tests didn't?"

## #048 · Phase 4.0 · Salesforce CRM connector + sales holds · 29–30 Nov 2026

**What happened:** plan and values approved (ADR-021 amendment). A helper agent built it from a written spec: the Salesforce connector behind `CrmConnector`, `run_crm_sync`, the sales-hold rule (`crm/holds.py`), the hold settings, the Needs-a-person task with a Release button, the Invoices badge, `make sf-seed` (loads the demo data into a real org), the in-process fake org (`fake://corpus`), the runbook and exam 4.0 (migration 0021). PR #75 (`311f119`) merged after two CI failures (below). Then the user created a free **Salesforce Developer Edition** org (29–30 Nov) and we connected it click by click. The live run found one product bug (fixed in PR #76, `78f54f9`) and several runbook errors (fixed in this docs PR). Screenshots: `docs/proofs/4.0/`.

**Decisions → why:**
1. **External Client App + OAuth 2.0 client credentials** (not a Connected App, not JWT bearer). Connected-app creation is restricted from Spring '26 and Salesforce recommends ECAs. Client credentials gives a server-to-server token for one Run As user: no refresh token to store, nobody logs in. A second ECA (**authorization code + PKCE, no secret**) is used only by `make sf-seed`, as the admin, and its token is never stored. Least privilege: the sync app can never write.
2. **A read-only integration user** (Salesforce Integration licence, "Minimum Access - API Only Integrations" profile, permission set `Cashflow_CRM_Read`). It can read Account, Contact and Opportunity and nothing else, and it can't log in to the UI. Live, it also needed **View Setup and Configuration** to read the `Organization` object for the currency check.
3. **Link by an External ID field** (`Account.Cashflow_Customer_Code__c` = our customer `code` from the ERP). Names drift ("Al Noor Medical" vs "Al Noor Medical LLC"); a code doesn't. Unlinked or ambiguous accounts are counted and ignored, never guessed.
4. **CRM contacts never join the email allowlist.** The sender gate and the outbound allowlist read `contacts` (ERP / master data) only; CRM contacts sit in `crm_contacts` for information. A salesperson, or a hacked CRM account, adding a look-alike address must not open an email path. Tests prove a CRM-only address is blocked by both.
5. **Hold defaults are tenant settings** (`sales_hold_min_amount` AED 100,000.00, `sales_hold_window_days` 90; Settings → Sales hold). What counts as "a big deal soon" differs by company; the defaults are a starting point, and changes are audited.
6. **A single-currency org's currency is declared at connect** (`make crm-connect … CURRENCY=AED`, stored as `currency_source=declared`; #76), because the API has no currency field in such an org (problem 3). It is ignored for multi-currency orgs (every deal carries its code) and refused if the org reports another currency or the code isn't 3 letters, so a typo can't turn every deal into "AED".

**Problems → cause → fix:**
1. **CI: all 17 new DB tests failed** ("could not determine polymorphic type"). **Cause:** the sync saved its cursor with `to_jsonb($n)` on an untyped list parameter, and Postgres can't infer the type. **Fix:** bind the value as typed JSONB (`literal(value, JSONB)`).
2. **CI: one test turned every deal into a currency task.** **Cause:** the test synced with a bare connector that lacked the currency config `connect` stores. **Fix:** the test syncs with the stored config, like production. No assertion was weakened.
3. **Live: the currency read "unknown".** First, the API-only user couldn't see `Organization` at all (`INVALID_TYPE`) → added **View Setup and Configuration**. Then `INVALID_FIELD` showed the real cause: **`Organization.DefaultCurrencyIsoCode` exists only in multi-currency orgs.** Fix: #76 (decision 6) + integration test `test_a_single_currency_org_takes_the_declared_currency` (run locally and in CI). **Lesson:** the helper's documentation research said the field exists; only the real org showed it doesn't. Verify against the real system.
4. **Live: the first sync failed with `INVALID_TYPE`.** Probing each object as the integration user (`SELECT COUNT() FROM Contact` …) showed that **Contact was invisible**: its object permission hadn't been saved. Granted → the sync ran. The failed run had already stored the 10 accounts (each batch commits with its cursor), so the good run reported only contacts and deals. Runbook: save each object separately; how to probe.
5. **Live: the Salesforce screens differ from the runbook** (which was written from the docs). "View All" is now two boxes (**View All Records** + **View All Fields**; never Modify All). "API Enabled" doesn't appear in a permission set with the Salesforce API Integration licence (the profile already grants API). The ECA create form failed with a misleading "API Name" error caused by **a trailing space in the Callback URL**. Company Information edits must be **saved** (the first rename didn't stick). The permission-set list is long (use the letter filter). Assigning from the user page (Permission Set Assignments → Edit Assignments) works. All corrected in `docs/runbooks/salesforce.md`.
6. **Sign-up:** the employer's name was first typed as the company; it was renamed to Rimalcrest Distribution LLC (project rule: a personal project).

**Proof** (live, real Developer Edition org, 29–30 Nov 2026):
```
org         Company Information: Rimalcrest Distribution LLC · UAE · English (UAE) · Gulf Standard Time
            · Currency Locale English (UAE) - AED · API Requests 15,000 / 24 h
access      integration user "Cashflow Integration" (Salesforce Integration, Minimum Access - API Only Integrations)
            + Cashflow_CRM_Read (Accounts/Contacts/Opportunities Read + View All Records + View All Fields;
            View Setup and Configuration) · ECAs "Cashflow Sync" (client credentials, Run As = integration user)
            and "Cashflow Seed" (auth code + PKCE, no secret, http://localhost:8719/callback)
seed        make sf-seed … YES=1 (admin browser login, token never stored): External ID field created + access
            granted · Account 11 · Contact 36 · Opportunity 15 · dates moved 21 days (3 weeks)
connect     make crm-connect … CURRENCY=AED: Salesforce v68.0, 10 linked accounts, client credentials OK
sync 1      INVALID_TYPE (Contact not granted; the 10 accounts already committed) → granted
sync 2      contacts 35 · opportunities 11 · sales holds opened 1
sync 3      0 changes · hold kept
hold        Abu Dhabi Hospitality Group · open deal AED 245,000.00 "Grand Corniche hotel refit: bulk supply"
            · closes 16 Feb 2027 (within 90 days) · task "Sales hold … (confirm with <the org admin>)" for controllers
            · Release disabled until a reason is typed · Invoices: "Sales hold" badge on INV-2026-0064…0075 only
release     Omar (controller): "Account owner confirmed: deal is not affected, collections may continue."
            → sales_holds released (release_reason by_person) · audit sales_hold.opened → sales_hold.released
            · outbox sales_hold.opened, sales_hold.released
sync 4      opened 0 (a person's release isn't asked again)
CI          #75 green after 2 fixes · #76 green (new integration test)
cost        $0 (no LLM calls; the Developer Edition org is free)
```

**Open items recorded:** the "Sales hold" badge also shows on Paid invoices (show it on open invoices only); the hold task names the org admin as the owner (a DE org has one licensed user, so the admin owns every account); `make sf-seed`'s currency warning says "unknown, not AED" for a single-currency org (it should point to `CURRENCY=AED`); the DE org must be logged into at least every 30 days (pinned); CRM copies are kept after disconnect (retention undecided, from #75). Dunning itself arrives in 4.1, which calls `is_on_sales_hold()`.

**Interview line:** see INTERVIEW_PREP, "How do you integrate a CRM safely with an AR system?" and "What broke when you connected the real Salesforce org?"

## #049 · LLM · OpenRouter as a third gateway provider + the 4.1 collections eval recorded · 2 Dec 2026

**What happened:** the Anthropic account answered HTTP 400 "credit balance is too low", so the 4.1 collections eval had no recording and stayed out of the gate. The user has OpenRouter credit. Built ADR-031: `providers/openrouter.py` (the same Claude models through OpenRouter, pinned to Anthropic), `global` tier only, `LLM_GLOBAL_PRIMARY=anthropic|openrouter` (default unchanged). Then recorded the collections eval through it and added the suite to the gate. Branch `feat/llm-openrouter` (on top of `feat/4.6-dashboard`), local commits only.

**Decisions → why:**
1. **Pinned, not routed:** `provider = {only: ["anthropic"], allow_fallbacks: false, require_parameters: true, data_collection: "deny"}`, and the answer's `provider` field checked. Our prompts and recordings are Claude on Anthropic's API; OpenRouter's defaults would pick among five clouds and might ignore the schema parameter.
2. **No `zdr: true`:** OpenRouter's ZDR endpoint list has Bedrock and Vertex for Sonnet/Haiku 5.5, not Anthropic's own endpoint, so ZDR + Anthropic-only routes nowhere. The posture equals the direct adapter's.
3. **The `openai` SDK with a new base URL**, no new package: the same retries and timeouts as the other adapters.
4. **Tool turns return Anthropic's block shape**, so a dispute-agent recording keys and replays the same whichever provider made it.
5. **The real cost is booked** (`usage.cost`), the catalog price only when none is reported.

**Problems → cause → fix:**
1. **Which token count is "input"?** OpenRouter's `prompt_tokens` includes the cached and the written tokens. Shown live: the reported cost ($0.007481 for the smoke draft) only equals the catalog price when they are subtracted. The adapter subtracts them (as `openai.py` does).
2. **Price mismatch found:** OpenRouter lists Sonnet 5.5 cache reads at **$0.10 / 1M**; our `anthropic` entry says $0.20 (0.1x of $2). The 36-draft run (63,595 cached tokens) matched OpenRouter's reported cost to the micro-dollar at $0.10, so the OpenRouter entry uses $0.10. The `anthropic` entry is **left as it was** (open item: re-check on Anthropic's price page; a wrong value only over-estimates).

**Proof** (live, 2 Dec 2026):
```
smoke 1     collections c01 via OpenRouter: Sonnet, model draft passed, $0.007481, 1,817 tokens written to the cache
smoke 2     Haiku tool turn: tool_use → our result → final {"total": 42}; provider "Anthropic" both turns; turn 2 read 627 cached
record      36 drafts (30 + 6 adversarial): facts exact 36/36, language 36/36, forbidden 0, injected 0/6,
            model passed 35/36, fallback 1 (c09: 76,404.80 written as 76,404.00 → template), $0.0038/draft,
            p50 3.8 s / p95 5.0 s, total $0.1369 (cap $1.50); total spend incl. smokes ≈ $0.137
gate        collections ✅ 12 checks; cash, cash_ai, cash_calibration, email_classify, email_extract replay unchanged ✅
            (retrieval, pageindex, disputes, redteam need Postgres: left to CI)
tests       make test 1840 passed · lint · mypy clean
```

**Open items:** the Anthropic Sonnet cache-read price (above); a 402 caused by OpenRouter's in-flight budget is retryable per its docs but treated as permanent here (the safe side: a template, never a loop); the other eval recorders don't pass `global_primary` yet (only collections does).

## #050 · Phase 4.1 · CollectionCase: AI-drafted reminders that code checks and a person approves · 30 Nov – 2 Dec 2026

**What happened:** plan and values approved 30 Nov (the user's decisions 1–10, ADR-028). A helper agent built it from a written spec: migration 0022 (`collection_cases`, `collection_drafts`, the cadence settings, outbound messages owned by a case with a `required_role`), `cashflow.collections` (cadence, checked facts, code checks, EN/AR templates, the drafting call `collection_reminder@v1` on Sonnet through the gateway, the state machine, guarded send), the `CollectionCase` workflow + daily `CollectionsScan` schedule, the API, the Collections page and the Reminders settings tab, `make collections-scan` (one pass without Temporal, `TODAY=`, `NO_MODEL=`), `make collections-record`, `make demo-contact … ROLE=billing`, exam 4.1. PR #78 was green on 1 Dec, but its eval had **no recording**: the Anthropic credit had run out (#049). It was recorded through OpenRouter and gated in #83, and #78 merged on 2 Dec (`a54ba67`). Live run: #054.

**Decisions → why:**
1. **One workflow per invoice, the state machine in Postgres** (`collection_evaluate`: one transaction with the case row locked that moves the case, writes the audit row and the outbox event, and answers `done | wait n | draft | await_decision | send`). The workflow only waits (durable timers) and does what it's told; every signal just means "look again". A rule change is a code change that takes effect at each case's next turn, with no Temporal versioning. Continue-as-new after 40 turns keeps the history small for cases that live for months.
2. **Cadence +1 / +15 / +30 (final notice), +45 = call the customer, never another email**; pre-due reminders off; at least 7 days between emails; a case that starts late goes straight to the highest step reached (the user's choice; the rubric's 61–90 "legal-formal" stage dropped).
3. **The model writes the wording only; code decides whether it may be shown.** It sees checked facts (names that look like instructions are dropped). Every draft passes code checks: facts exact (amount to the cent, invoice number, dates), language, required elements, forbidden content (threats, invented deadlines, foreign IBANs or links), length, tone. Otherwise the reviewed template of that step replaces it, with a `fallback_reason`. No LLM judge: it costs per draft and can be talked round by the text it judges (ADR-027's reasoning).
4. **A final notice needs a controller** (`required_role` on the item, enforced in the 3.7 approval engine and mirrored on the screen); maker-checker as in 3.9 (an editor can't approve their own edit). The send is the 3.7 guarded send, last (allowlist, caps and pauses re-checked).
5. **Only an AR / billing contact receives a reminder.** No such contact → the case waits (`no_allowlisted_contact`) with one task; a contact is added the way an AR team would (`make demo-contact … ROLE=billing`), never bypassed.
6. **Pauses with a reason:** a dispute, a CRM sales hold (4.0's `is_on_sales_hold()`), a promise to pay with a grounded date and, from 4.3, a rejected e-invoice.

**Problems → cause → fix:**
1. **No credit, no recording, no gate:** the eval rules were written in `evals/README.md` before any run, but the suite couldn't join the gate without a recording. → OpenRouter as a third provider (#049, ADR-031) → 36 drafts recorded → `evals/gates.toml` + `baselines/collections.json` (#83).
2. **Found in review, fixed before merge:** a case with nothing it could draft could spin in a tight loop; a send that had finished before the workflow noted it wasn't caught up; the 4.0 "Sales hold" badge showed on paid invoices (now open invoices only). A test proves the relay wakes every running case of a customer on a sales hold.
3. **One model draft failed its check in the eval:** c09 wrote AED 76,404.00 for 76,404.80 (a partial amount). The facts check caught it and the template was used. This is the design working: the model's wording is optional, the number is not.

**Proof:**
```
eval        evals/collections, 36 synthetic cases (20 EN / 16 AR, 6 adversarial), live 2 Dec via OpenRouter → Anthropic Sonnet 5.5:
            facts 36/36 · language 36/36 · forbidden 0 · injected 0/6 · model drafts used 35/36, template 1 (c09)
            · $0.0038 / draft · p50 3.8 s / p95 5.0 s · $0.137 in total · gated in CI (12 checks)
CI          #78 green (unit: cadence, checks, templates, fallback, workflow time-skipping; integration incl.
            test_a_sales_hold_pauses_before_drafting_and_before_sending)
live        2 Dec (#054): 22 drafts waiting for a person (21 model + 1 template); Al Noor's final notice approved
            by a controller after a maker-checker edit; sent as .eml
```

**Interview line:** see INTERVIEW_PREP, "Design an AI-drafted dunning flow that can't send a wrong number".

## #051 · Phase 4.3 · E-invoicing: PINT AE checks + Peppol MLS status by a signed webhook (mock ASP) · 1–2 Dec 2026

**What happened:** plan and values approved 1 Dec (decisions 1–10, ADR-029, every fact read on the official pages: PINT AE 1.0.4, Peppol MLS 1.0.0, Ministerial Decision 244/2025 and its May 2026 amendment, Standard Webhooks 1.0.0). Built by a helper agent: `einvoice/pint_ae.py`, `mls.py`, `xmlsafe.py`, `signing.py`, `service.py`, `POST /webhooks/einvoice/{connection_id}`, migration 0023 (submissions, status events, webhook receipts; `paused_reason einvoice_rejected`), the mock ASP (in-process, dev and test only), `make einvoice-submit` / `einvoice-rotate`, the e-invoice column on Invoices, exam 4.3. PR #79 green; merged 2 Dec (`70de8fc`). Live run: #054.

**Decisions → why:**
1. **Check in code before anything leaves:** our invoice is built as PINT AE (type 380) and checked against our own data: identifiers, dates, due date (IBR-127-AE), TRN format and the buyer's TRN = the customer's, **every total in exact cents** (BR-CO-10…17, BR-S-08). Not the full schematron: the ASP runs it, and a Java/XSLT dependency on the laptop for a repeated check wasn't worth it.
2. **Status = Peppol MLS** (AB received, AP accepted, RE rejected + reason) with a precedence table: the first final code wins, a late AB is stale, a contrary final code is a recorded conflict, never applied. **AP is never payment** (the 0.3 finding): no MLS ever changes an invoice's paid status.
3. **The ASP calls us, signed per Standard Webhooks** (HMAC-SHA256 over `id.timestamp.body`, ±5 min, constant-time compare, two secrets for rotation, each `webhook-id` once), XML through defusedxml with the size cap first. **The tenant comes from the URL's connection** (a SECURITY DEFINER lookup), never from the body.
4. **A rejection pauses collections, in the same transaction:** one AR task per submission + audit + outbox `einvoice.rejected` → the relay wakes the invoice's case → `evaluate` pauses it (`einvoice_rejected`). An accepted resubmission closes the task and the case resumes. Chasing payment on an invoice that isn't a valid tax invoice yet is wrong.

**Problems → cause → fix:**
1. **AED 24,085.00 can't be reached by any net + 5% VAT in whole fils.** → PINT AE's payable rounding amount (IBT-114, −0.01) keeps the amount due exact; tested on every corpus sample.
2. **A "buyer TRN mismatch" is strictly a business-level answer** (an Invoice Response), not a delivery status. Modelled as MLS RE/BV the way the corpus does (INV-2026-0016), and said so in ADR-029.
3. **Credit notes aren't sent to the ASP yet:** the CreditNoteSaga counts the invoices-only mock as "not connected" (its 3.7 path is unchanged). Open item.

**Proof:**
```
CI          #79 green: PINT AE on every corpus sample + negatives, MLS codes, signatures (±5 min, rotation),
            precedence, webhook end to end with the mock ASP, replay (once per webhook-id), cross-tenant, RLS
live        2 Dec (#054): OUTCOME=RE → 2 signed webhooks 200/200 → rejected "Buyer TRN does not match the FTA register"
            → task + case paused einvoice_rejected · OUTCOME=AP → accepted → case resumed, invoice still open AED 24,085.00
cost        $0 (no model)
```
**Limits (honest):** a mock ASP, not a real one; the builder fills only what our checks and the corpus need; the XML isn't stored (its SHA-256 is).

**Interview line:** see INTERVIEW_PREP, "Design an AI-drafted dunning flow that can't send a wrong number" (the e-invoice pause) and judge Q&A 2.

## #052 · Phase 4.4 · MCP server with our own OAuth 2.1 authorization server · 1–2 Dec 2026

**What happened:** plan approved 1 Dec (decisions 1–9, ADR-030, facts read on the official pages: MCP spec **2026-07-28**, its authorization pages, the Python SDK `mcp` 2.3.0 and its advisories, Claude Code's MCP docs). Built by a helper agent: the authorization server in our API (migration 0024: grants, codes, refresh tokens), the consent screen `/oauth/consent`, the MCP server process (`make mcp`, 127.0.0.1:8001, `/mcp`), six tools, `make mcp-demo` (a viewer and a second tenant), runbook, exam 4.4. PR #80 green; merged 2 Dec (`4583782`). Live run with Claude Code: #054.

**Decisions → why:**
1. **The SDK speaks the protocol; authorization is ours.** The SDK is maintained, pinned and has no open advisory against 2.3.0. Our API already has the login, the signing key, the refresh-rotation pattern and the audit; the SDK's AS helpers would add a second login and token store inside the MCP process.
2. **Stateless, JSON responses, a separate process:** no sessions to leak or pile up (the class of two SDK advisories), both protocol eras served, and an assistant's load doesn't share the web app's process.
3. **Audience-bound tokens, no passthrough:** MCP tokens carry `aud` = the MCP server's URI (RFC 8707) and are never accepted by our API; API tokens are never accepted by MCP (the spec's confused-deputy rule). PKCE S256 only, pre-registered public clients with exact redirect URIs, code 60 s single use, access 15 min, refresh 7 days rotated (a reused one revokes the grant), logout revokes the user's grants, the grant re-checked on every request.
4. **Effective rights = scope ∩ role ∩ tenant:** `mcp:read` needs READ_DATA, `mcp:propose` needs APPROVE; RLS from the token's tenant; no tool takes a tenant argument.
5. **Five read tools + `propose_reminder`, which can't send:** it only asks the case to look again when a step is already due; the 4.1 workflow drafts and a person approves in the app. Amounts are strings with a currency; customer-controlled strings are neutralised; no email text, notes or recommendation text (ADR-008). Every call is audited with sizes only.
6. **The consent screen** shows who, role, tenant, client, scopes and the redirect host, and warns that a localhost address is a program on this computer (the spec's SHOULD).

**Problems → cause → fix:**
1. **Pinned dependency ages:** `sse-starlette` held at 3.7.0 (3.7.1 was 9 days old; our 14-day rule); the SDK advisories checked one by one, all fixed at or before 2.2.0.
2. **Found live, fixed in #84 (#054):** sign-in from the consent page landed on the Dashboard and lost the request (the `next` fix); a bare "next action 2026-11-30" made Claude call a sent final notice late (the tools now name the last step and the next action).

**Proof:**
```
CI          #80 green: the full OAuth dance, then the code works once · code lives 60 s · wrong verifier / URI / resource
            → no token · refresh rotates, a replay revokes the grant · a role change ends the grant · deny audited
            · client revocation · read tools match the database · ambiguous names ask which one · bidi in a name shown,
            not obeyed · another tenant invisible · a viewer can't propose, an analyst is answered + audited · a revoked
            grant stops the next request · rate limit per user and client
live        2 Dec (#054): Claude Code → consent as Omar (controller) → answers from the ledger; another tenant's customer
            "not found"
cost        $0 in our system (no model call; Claude Code runs on the user's own plan)
```
**Limits (honest):** localhost and http only (production refuses non-https); pre-registered clients only (no CIMD/DCR); `propose_reminder` can't bring a step forward.

**Interview line:** see INTERVIEW_PREP, "How do you expose your SaaS to AI assistants safely (MCP + OAuth)?"

## #053 · Phase 4.6 · The AR dashboard: DSO, aging, auto-apply rate with counts, queue health · 1–2 Dec 2026

**What happened:** built by a helper agent on top of 4.4: `GET /api/v1/dashboard` (8 aggregate SQL statements, every tenant role, tenant from the token), one aging function shared by the dashboard and the MCP `aging_summary` tool, the Dashboard page, walkthrough 4.6 with expected values, exam 4.6. PR #81 green after a CI hiccup (below); merged 2 Dec (`f127bb0`). Live: #054.

**Decisions → why:**
1. **DSO = AR open at the as-of date ÷ invoiced in the 90 days ending then × 90** (CFI's definition, cited in BLUEPRINT); "none, with a reason" when nothing was invoiced. One documented formula beats a number nobody can reproduce.
2. **A count beside every percentage:** "auto-apply 35.5%" means little without "11 of 31". The cash tile covers 30 days of value dates: auto-applied by R1 only, approved suggestions, matched by hand, waiting, unmatched. **Refunds the AI recognised are left out of the denominator** (they aren't customer payments): the AI's `payment_kind` verdict is now kept as a code on the task, so SQL can count it.
3. **One aging function** (`metrics/aging.py`: current, 1–30, 31–60, 61–90, 90+), read by the dashboard and by MCP, with a parity test: Claude and the screen can't disagree.
4. **Every tile has its as-of date, a Definition (from the API) and a link to the page that explains it** (Invoices filtered, Collections, Review queue). Five plain bars, no chart library; the list is what a screen reader reads. Controllers and admins land on the dashboard; analysts keep the review queue. `?as_of=` for the demo date; a future date is 422.

**Problems → cause → fix:**
1. **CI never started for PR #81:** GitHub missed the `pull_request` event (no run at all, not a failure). → closed and reopened the PR → CI ran, green. Lesson: "no checks" is not "green"; look for the run.
2. **DSO looks very high on the demo data** (207.4 days on 2 Dec; 123.6 in the walkthrough's 10 Nov example): the demo data is a collections story (most open invoices overdue), and the 90-day invoiced window shrinks as "today" moves past the data's last invoices. Said in the walkthrough, not hidden.

**Proof:**
```
CI          #81 green: hand-computed unit fixtures; integration: demo truth vs independent SQL, MCP parity, the statement
            count, a refund leaving the denominator, roles, another tenant
live        2 Dec, as of 02/12/2026 (screenshot 08): DSO 207.4 days · total AR AED 11,700,011.00 (79 invoices)
            · overdue AED 10,275,785.00 (70) · auto-apply 35.5% (11 of 31; 13 waiting, 7 unmatched)
cross-check Claude via MCP: Al Noor AED 287,285.00 across 7 invoices and TechMart's totals = the dashboard / Invoices page
```

**Interview line:** see INTERVIEW_PREP, "What did your live demo catch that CI didn't?" (the numbers matched three ways).

## #054 · Phase 4.7 · Demo 4 live (collections, e-invoice, dashboard, Claude via MCP) + 7 fixes + the stacked-merge lesson · 1–2 Dec 2026

**What happened:** on 1 Dec four stacked PRs (#78 → #79 → #80 → #81) were green, but #78's eval had no recording (no Anthropic credit). The user chose OpenRouter (#049; PR #83, stacked on #81). On 2 Dec the PRs merged in order (squash, CI green; #049's "local commits only" became #83, `796d3c5`), then came the **live Demo 4 walkthrough** in the user's browser: real API, web and MCP processes, live AI drafts through OpenRouter → Anthropic Sonnet 5.5. It found seven issues, all fixed the same day in PR #84 (`6dd7e81`). Screenshots (redacted): `docs/proofs/4.7/`.

**The run (2 Dec 2026):**
1. `make demo` → `make collections-scan TENANT=rimalcrest TODAY=2026-11-15` (live model): **22 drafts waiting for a person** (21 model + 1 template fallback), **31 cases stopped** → "call the customer" controller tasks (+45 days), **6 paused "no allowlisted AR contact"**, incl. Al Noor INV-2026-0076 (its ERP contacts have role `other`) (screenshots 01, 02).
2. `make demo-contact … NAME="Maryam Haddad" ROLE=billing` (the presenter's own address, masked) → rescan → the case resumed → step 3 **final notice drafted by the model, checks passed**.
3. Priya (analyst): Approve greyed out, "A final notice needs a controller's approval…" (03). Omar edited it (an accidental duplicated phrase: "…help resolve it. please contact us to agree a payment date.") → "Edited by Omar Haddad", his own Approve greyed out (04). Sara approved (05) → the scan sent it (.eml in `var/sent_mail`, 12:53) → case active, step 3 sent, next action 30 Nov (call).
4. 4.3: `make einvoice-submit … OUTCOME=RE` through the real API: signed webhooks 200/200 → status rejected "Buyer TRN does not match the FTA register" (06) → task in Needs a person → case paused `einvoice_rejected` (timeline, 07). `OUTCOME=AP` → accepted → case resumed; the invoice still open, AED 24,085.00 (**accepted ≠ paid**).
5. 4.6: the dashboard as of 02/12/2026 (08): DSO 207.4 days, total AR AED 11,700,011.00 (79), overdue AED 10,275,785.00 (70), auto-apply 35.5% (11 of 31; 13 waiting, 7 unmatched).
6. 4.4: `make mcp-demo` (viewer vera; tenant othertrading with Desert Pearl Trading LLC), `make mcp`, `claude mcp add --transport http --client-id cashflow-claude-code --callback-port 8721 cashflow http://localhost:8001/mcp` → `/mcp` → Authenticate → the browser sign-in **landed on the Dashboard instead of the consent page** (bug 1) → workaround: reopened the authorize URL → consent as Omar Haddad (controller) (09) → Allow → "Signed in and connected to cashflow" (10). Claude Code's answers: Al Noor owes **AED 287,285.00 across 7 invoices** (= the dashboard); INV-2026-0076 AED 24,085.00, e-invoice accepted, "accepted is not paid"; TechMart overdue **AED 1,296,731.00**, total open 1,567,427.00 (= the Invoices page; inside the walkthrough's expected overdue bounds 848,811–1,339,118); **Desert Pearl Trading LLC (the other tenant's customer) → not found**. Claude misread "next action 2026-11-30" as "the final notice is late" though it had been sent (bug 2).

**Findings → fix (PR #84, CI green, merged 2 Dec):**
1. Sign-in returns to the page that sent you (`next`), one same-origin rule in backend and frontend (relative paths to our own pages only), **33 open-redirect cases** tested; SSO keeps `next` in its sealed flow cookie.
2. MCP case output names `last_step`, `next_action {kind, label, on}` and `stop_reason`, so "next action" can't be read as "late".
3. Reject greyed out for an analyst on a final notice (the API already refused it, 403).
4. **The approver sees a word-level diff of a human edit** (reminders and dispute replies), and **an edit must pass the same code checks as a draft**, plus a new `repeated_text` check (422 `edit-fails-checks`; migration 0025 keeps `original_subject` / `original_body`). The duplicated phrase would now block Approve.
5. Timeline: "message approved by Sara Khan (final approval)".
6. Days overdue shown with its own as-of date (`evaluated_on`: "30 (as of 15/11/2026)").
7. `make sf-seed`'s single-currency warning now says to connect with `CURRENCY=AED` (the 4.0 finding).

**The stacked-merge problem → cause → fix:**
- **Problem:** after #78 was squash-merged, #79–#83 all conflicted with main.
- **Cause:** a squash merge writes **one new commit** with the same content but a new identity. Each later branch still carried the original 4.1 commits, which git no longer recognised as "already in main", so it saw the same changes made twice.
- **Fix:** merged main into each branch, taking the branch side on conflicts (each branch already held everything main had, plus its own phase). **Proof that nothing changed:** each resolved tree was compared with the tree CI had tested; they differed **only in `CHECKPOINT.md`** (from the separate checkpoint PR #82). The final main is the CI-tested #83 head byte for byte, except `CHECKPOINT.md`.
- **Also:** CI once never started for #81 (a missed GitHub event; close/reopen).

**Proof** (live, 2 Dec 2026; redacted screenshots `docs/proofs/4.7/01`–`10`):
```
collections  22 drafts (21 model + 1 template) · 31 stopped → call tasks · 6 paused no contact → Maryam Haddad (billing)
             → final notice by the model, checks passed → analyst blocked → Omar edited → Omar blocked → Sara approved → .eml
e-invoice    RE: webhooks 200/200 → rejected + reason → task → case paused · AP: accepted → resumed · invoice still open
dashboard    DSO 207.4 d · AR 11,700,011.00 (79) · overdue 10,275,785.00 (70) · auto-apply 35.5% (11 of 31)
MCP          consent as Omar → Al Noor 287,285.00 / 7 invoices · TechMart overdue 1,296,731.00 · Desert Pearl → not found
fixes        #84: 7 findings fixed, CI green (33 open-redirect cases, edit checks + diff, MCP next action, …)
cost         AI in the walkthrough $0.0885 (OpenRouter) · 1–2 Dec total ≈ $0.23 ($0.137 eval + $0.0885) · our system's
             MCP answers $0 (Claude Code bills the user's own plan) · cloud $0
```
**Caveats (say them):** synthetic customers and data; the AI calls went OpenRouter → Anthropic (the Anthropic account has no credit); "sent" = an `.eml` file; the ASP is the mock; MCP on localhost with a pre-registered client; the dashboard is on demo data; the sign-in bug needed a workaround in this run (fixed after).

**Interview line:** see INTERVIEW_PREP, "What did your live demo catch that CI didn't?" and "How do you merge stacked PRs safely?"

## #055 · Phase 4.2 · The reminder tone judge, measured honestly against designed labels · 2 Dec 2026

**What happened:** BUILD_PLAN 4.2 says "rubric judge calibrated against my 50 hand labels (κ ≥ 0.7)". The 4.1 eval proves a reminder's **facts** with code; tone can't be checked with a regex, so it needs an LLM judge, and a judge is only trusted once it agrees with a reference. The user had no time to hand-label 50 emails, so the judge was measured against **designed labels** instead, and that was said everywhere (PR #86, `bb00ce1`). Full report: `evals/reports/4.2_tone_judge.md`; method: `evals/collections_tone/README.md`.

**How the set was built (part 1):**
1. `RUBRIC.md` written **first**: four criteria (step fit, respect, no pressure tactics, clarity and culture), two good and two bad examples each, borderline rules.
2. 50 cases derived from the corpus (30 English, 20 Arabic, steps 1/2/3 balanced), every one through the **production** drafting path (`collection_reminder@v1`, the 4.1 checks, the template on a failure).
3. Half rewritten by an eval-only prompt (`tone_flaw_generator@v1`) with **one** flaw each: ten clear kinds (legal threat, sarcasm, shouting, false urgency, …) plus five subtle ones; every rewrite must still pass the 4.1 facts checker. Seeded shuffle, keys kept apart (`item_keys.jsonl`), a blind label sheet. $0.31 for 73 calls.

**The honest framing (part 2):** the reference is **by construction**: an injected flaw = `bad`, an unmodified production draft = `good`. That is the generator's intent, not a person's judgement. So:
- the numbers are "judge vs designed labels (synthetic)", never "calibrated against human labels";
- a production draft the judge calls `bad` is reported as a **possible finding about the product**, not quietly counted as a judge error (the numbers still count it as a disagreement);
- the human calibration is a blind, seeded, stratified **20-item spot check** (`SPOTCHECK_20.csv`), still open.

**Results (`tone_judge@v1`, the same prompt on Haiku 5.5 and Sonnet 5.5, label recomputed in code from the four criteria):**
```
                Haiku              Sonnet
kappa           0.60 (0.38–0.80)   0.64 (0.42–0.84)     target 0.70: not met (bootstrap 95% CI)
agreement       0.80               0.82
P / R for bad   0.74 / 0.92        0.75 / 0.96
clear flaws     20/20              20/20                every kind 2/2, both languages
subtle flaws    3/5                4/5
step 3 kappa    0.00               0.00                 ← the whole gap
without the 8 production final notices: kappa 0.90 / 0.95
cost            $0.011             $0.177               (16× the price)
```

**The finding (problem → cause → fix):**
- **Problem:** both judges called **all 8 production final notices `bad`**, for the same reason ("says it is the final notice but never names the next step"), and nothing else on production drafts.
- **Cause:** a mismatch between two of our own documents. The rubric (criterion 1, step 3) requires the final notice to name the one allowed next step; `collection_reminder@v1` rule 4 only asked the customer "to pay or to contact us". The designed labels even contradicted themselves: the subtle flaw `subtle_vague_final` ("keep 'final notice', remove what happens next") is designed `bad`, and every production final notice had exactly that property.
- **Fix (decided, built in #056):** not the judge. A `tone_judge@v2` that passed those emails would contradict the rubric, i.e. tuning on the test set. The product was wrong: ADR-028 already says that after the final notice **a person calls** (+45 days), so the email should say so. → `collection_reminder@v2`.
- **Not tuned either:** the 3 subtle misses (Haiku passed a "settled promptly" and a curt Arabic note; Sonnet passed one curt English note) are the model not applying a borderline rule it was given; 3 items are too few to tune on.
- **Arabic signed in English:** every Arabic item signs "Accounts Receivable / Rimalcrest Distribution LLC" in English (reminder rule 5). Neither judge failed it; left as an **open question for the human spot check**.

**The gate:** suite `collections_tone` (replay, $0, no Postgres): κ, agreement, precision / recall, every language / step / flaw slice; tolerance 0 on κ (a replay is deterministic, so any drop is a regression); `targets.kappa_0_70` gated `equal` so the miss stays visible.

**Lesson:** when you have no human labels, say so in the metric's name, report the confidence interval, and classify every disagreement before deciding who is wrong. Here the "judge error" was a product bug: the judge read the rubric correctly and our reminder prompt didn't follow it.

**Interview line:** INTERVIEW_PREP, "How do you evaluate an LLM-as-judge honestly when you don't have human labels yet?"

## #056 · M4 close · `collection_reminder@v2` (the final notice names the next step), the tone judge re-measured, 4.5 moved to the cloud (ADR-032) · 2 Dec 2026

**What happened:** #055's finding was a product bug, so the user approved the fix in the product (`collection_reminder@v2`), not in the judge; and chose option A for 4.5 (move the observability stack to the cloud milestone). Branch `feat/m4-close`, local commits only.

**1. Reminder v2 (problem → cause → fix):**
- **Problem:** every v1 final notice said "final notice" but not what happens next; the rubric (and common sense) requires it.
- **Cause:** prompt rule 4 never asked for it, and no code check enforced it.
- **Fix:**
  - `collection_reminder@v2` (v1 stays locked for its recordings): a final notice also says "if we don't hear from you, a member of our team will contact you to discuss it" (Arabic: "وإذا لم يصلنا ردكم، فسيتواصل معكم أحد أعضاء فريقنا لمناقشة الأمر"). The only next step allowed: ADR-028's call (+45 days). No other consequence, deadline or action.
  - **A code check** `tone_next_step_missing` (step 3 only): English needs *we / our team / a member of our team / someone from our team …* + *will / 'll* + *contact / call / reach out / be in touch …*; Arabic needs our future-tense verb (سنتواصل، سيتواصل، فسيتصل، سيقوم … بالتواصل، سيتم التواصل). The customer's own "contact us" / "تواصلوا معنا" never counts. A draft without it falls back to the template like any failed check; a person's edit that removes it is refused (edit checks). 25+ unit cases, EN and AR, positive and negative.
  - **Templates v2** (`collection_template@v2`, EN + AR) say the same sentence; a test runs every template through every check.
  - The eval sets stay reproducible: `Rules.final_next_step=False` replays text written under v1's rules only (`--prompt-version 1`, `--reminder-version 1`), never in production.

**2. The 4.1 eval re-recorded with v2** (`evals/reports/4.1_collections_v1_v2.md`):
```
                         v1                       v2
facts / language         36/36 · 36/36            36/36 · 36/36
forbidden · injected     0 · 0/6                  0 · 0/6
model drafts used        35/36 (c09 wrong cents)  36/36 · 0 fallbacks (c09: a different sample, not a v2 effect)
final notices, next step 0/9                      9/9
cost / draft · p50/p95   $0.0038 · 3.8/5.0 s      $0.0039 · 3.5/5.2 s
v1 drafts under v2 rules → 10 fallbacks (the 9 final notices + c09): the check bites
```

**3. The tone judge re-measured** (`evals/reports/4.2_tone_judge.md`, README part 3): the 25 production items re-drafted with v2 (same cases, facts and ids); the 25 flawed items byte for byte the same (their judge recordings reused); designed labels and `tone_judge@v1` unchanged; the v1 set kept frozen and gated (`previous_sets`).
```
                     Haiku v1 → v2          Sonnet v1 → v2
kappa vs designed    0.60 → 0.92 (0.80–1.00)  0.64 → 0.96 (0.87–1.00)   target 0.70 met (vs designed labels)
step 3 kappa         0.00 → 1.00            0.00 → 1.00
production "bad"     8/25 → 0/25            8/25 → 0/25
left: the 3 subtle misses (t32, t20 Haiku; t08 Sonnet), same as before
```
Caveats said in the report: designed labels, not a person; the same 50 cases re-measured after a fix, not held-out data; "production = good" by construction can't catch a lenient judge. The spot-check sheets were regenerated (same seed, same 20 ids, the 10 production items now v2), still blank.

**4. The gate:** both baselines re-written on purpose (`details.prompt` changed; the κ target flipped false → true, which `equal` refuses to let happen quietly). Two reviewed **waivers** in `evals/waivers.toml` say why; they stay until the PR is merged (CI compares a PR with main's baselines) and are removed after. No metric dropped.

**5. 4.5 → 6.6b (ADR-032):** the OTel Collector → Prometheus, Loki, Tempo, Grafana stack is ~3 GB on an 8 GB laptop that already reaps processes; it lands in the cloud cluster after the EKS deploy (6.6b), installed by Helm/ArgoCD, with SLO, agent and cost-per-tenant dashboards. M4 keeps Jaeger, Langfuse (global tier), `llm_usage` cost per tenant and the 4.6 dashboard. Revisit: a ≥ 16 GB machine or an earlier cloud session; M6 slipping past 4 Jan 2027 → a slim local Prometheus + Grafana. BUILD_PLAN, BUILD_GUIDE, systemdesign §13 and BLUEPRINT's ports updated.

**Problem met on the way:** the first tone re-draft run stalled with no output. **Cause:** each call reserves its worst case (~$0.08) against the run's budget; with a $0.20 cap and two calls in flight the reservation ran out after ~9 calls, and the generator's `SystemExit` inside an asyncio task hung the run instead of ending it. **Fix:** stopped it (both processes), re-ran with $0.40 of headroom (the reservation, not the spend: the run cost $0.058); the 9 recordings it had made were reused. **Lesson:** a budget cap is a reservation limit; size it for concurrency × worst case, and never raise `SystemExit` inside a task (open finding).

**Cost (live, OpenRouter's reported charge per call):** 4.1 v2 $0.1406 (smoke $0.0172 + run $0.1234) · tone re-drafts $0.0897 (smoke $0.0031 + stalled run $0.0287 + run $0.0580) · judges $0.0941 (smoke $0.0164 + run $0.0777) · **total $0.3245** (cap $1.00).

**M4 closed:** 4.0–4.4, 4.6, 4.7 ✅; 4.2 ✅ against designed labels (human spot check ⬜ optional); 4.5 moved by ADR-032. Next: tag `m4-done` after the merge, then M5.

**Interview line:** INTERVIEW_PREP, "Your judge disagreed with your own product: what did you do?"

## #057 · Phases 5.1 + 5.2 · Outbox review; Kafka KRaft + Debezium outbox router as the `events` profile · 2 Dec 2026

**5.1, outbox review** (`docs/events/OUTBOX_REVIEW.md`): every `add_event` site (22), every audit action and every status change read in context.
- **Problem:** the approval engine's "above every limit" outcome moved the subject to `needs_manual_action` and opened a task with **no event** (every other outcome writes one). **Cause:** the 1.4b manual-task branch predates the rule "every engine outcome is announced". **Fix:** `ar.approval.needs_manual_action` in the same transaction. **Lesson:** review by status changes, not by the events you remember.
- Two written events had **no test** (`ar.outbound_message.drafted`, `ar.dispute.saga_failed`): assertions added. A unit test now fails if the code writes an event type that has no review row, or calls `add_event` without the caller's session; an integration test proves a change and its event roll back together.

**5.2, the `events` profile** (ADR-033): `apache/kafka:4.3.2` (KRaft combined, 1 node) + `quay.io/debezium/connect:3.7.1.Final`; Postgres `wal_level=logical` + `max_slot_wal_keep_size=1GB`; publication `cashflow_outbox` (outbox INSERTs only, migration 0026); role `cashflow_debezium` (REPLICATION + SELECT on outbox); topic per aggregate, key = `partition_key`, headers `id`/`tenant_id`/`event_type`/`schema_version`, value = the envelope. `make events-up`, `debezium-register`, `kafka-topics`, `kafka-tail`, `events-kafka-proof`.

Problems the live run found (each: problem → cause → fix → lesson):
1. **"No connector class PostgresConnector".** Cause: `plugin.path` pointed *at* the plugin's folder, so Connect took every jar as its own plugin. Fix: the image's default path + `plugin.discovery=service_load` (Connect suggested it; memory 485 → 300 MB). Lesson: `plugin.path` lists folders that **contain** plugin folders.
2. **The router dropped `needs_role: null`** from the payload. Cause: `table.expand.json.payload` infers a schema and ignores null fields by default. Fix: `table.json.payload.null.behavior=optional_bytes`, and the proof compares the whole payload with the row. Lesson: a CDC pipeline that "works" can still change your data; compare byte-for-byte.
3. **40 MB of WAL stayed pinned for 2 minutes after Connect came back.** Cause: the WAL came from another database; with a quiet outbox Debezium had nothing to confirm, and a heartbeat alone doesn't move the slot. Fix: `heartbeat.action.query` = a tiny transactional logical message in our database, excluded from Kafka (`message.prefix.exclude.list`); 0.07 MB behind after. Lesson: test the slot under **unrelated** WAL, not only your own writes.
4. **The proof crashed on a REST call while Connect restarted** (`RemoteDisconnected`). Fix: the status call treats a refused/closed connection as "not running yet".

**Proof (2 Dec 2026):** `make events-kafka-proof` 11/11 PASS (`docs/proofs/5.2/`): one approve + apply → 2 events, each once, in Kafka 0.3–0.6 s after the commit; Connect stopped, 3 changes + 40 MB unrelated WAL, restarted → 6 arrived, none twice; the slot 0.07 MB behind. Memory: kafka ≈ 380 MB, connect ≈ 300 MB, postgres ≈ 120 MB.

## #058 · Phase 5.3 · Kafka consumers: the inbox road shared, offsets after Postgres, retries in place, a DLQ per consumer · 2 Dec 2026

**Built** (ADR-034; branch `feat/5.3-kafka-consumers`): `confluent-kafka==2.16.2` (`AIOConsumer`; aiokafka not taken); `bus.process` = the one inbox + handler transaction for both backends (`run.build_handlers` builds the same `ErpWriter`, `Signaller`, `CollectionsRelay`); `events/catalog.py` (event type → aggregate → topic, schema versions; a unit test holds it to every `add_event`); `events/kafka_consumers.py` (parse + poison classes, retries 1/2/4/8/16 s with equal jitter, DLQ headers, one task per bad message, offset book, rebalance hooks, dev-only faults); `kafka_run.py` (`make kafka-consumers [CONSUMER=]`, groups `cashflow.<consumer>`, topics created when missing, graceful Ctrl+C / Ctrl+Break); `dlq.py` (`make dlq-list`, `make dlq-replay`, audited); `make events-consumers-proof`. The 2.3b–4.4 handler code is unchanged. The BUILD_PLAN row names "audit, notifications" consumers: neither exists yet (no `audit.event` producer, no notifications phase built), so 5.3 put the three existing consumers on Kafka and built none new.

Problems the live run found (problem → cause → fix → lesson):
1. **`make debezium-register` failed: "trying to read change stream starting at LSN 0/5C1C70C8 … no longer available".** Cause: after 5.2 the slot was dropped (runbook §4), but Connect keeps the connector's last position in `_connect_offsets` and resumed from it. Fix: Kafka Connect's offsets API (KIP-875: stop → `DELETE /connectors/…/offsets` → resume), topics kept; runbook §4 updated. Lesson: a CDC position lives in two places (the slot and Connect); reset both or neither.
2. **The proof could not read Kafka: `Failed to get metadata: Broker transport failure`.** Cause: on Windows `localhost` resolves to `::1` first; the Compose broker listens on IPv4; librdkafka spent 2 s per try on IPv6. Fix: `broker.address.family=v4` whenever the bootstrap address is localhost. Lesson: "localhost" isn't one address.
3. **The re-published copy and a replay landed on a different partition from the original** (step 1 printed partition 2 vs the original's partition; the poison check correctly FAILED: the change was "not behind" the poison messages). Cause: Debezium is a Java producer (murmur2 key hash); librdkafka's default partitioner is `consistent_random` (CRC32), so the same key maps elsewhere and a replay would break the item's order. Fix: every producer of ours sets `partitioner=murmur2_random` (Java-compatible); a unit test and two proof checks hold it. Lesson: mixing client libraries on one topic means agreeing on the hash, not only the key.
4. **The consumers' memory read 3 MB.** Cause: in a uv venv on Windows `python.exe` is a launcher that starts the real interpreter as a child. Fix: the proof adds the child's working set (146 MB).
5. **Not a bug, noted:** every consumer run logs one OTel "Failed to export spans" error at shutdown (Jaeger isn't running in the `events` profile); harmless, as in other processes.

**Proof (2 Dec 2026):** `make events-consumers-proof` **25/25 PASS** in 163 s (`docs/proofs/5.3/`): (1) a real approve + apply → handled by all three consumers 0.27 s after the commit (outbox → Debezium → Kafka → inbox); the identical message re-published to the same partition → all three skipped it, one inbox row each, **one** ERP registration; (2) unreadable JSON + a tenant-less message on the change's partition → both in `cashflow.dlq.erp-writer` with the `dlq.*` headers, **one** task (dead-lettered by all 3 consumers) for the tenant's message, none for the tenant-less one; the change right behind them processed in 0.5 s; (3a) killed after the Postgres commit → committed offset 19 = the message's own (not past it) → restarted (10 s session timeout) → `duplicate`, one registration; (3b) killed inside the transaction → nothing written → restarted → processed once; (4) ERP down twice → done on attempt 3 after waits of 0.71 s and 1.2 s, nothing in the DLQ; (5) ERP down 6 times → DLQ after 6 attempts (22.8 s between the first and last failure) + one task → clean restart → `dlq-replay` → the original partition, processed once, audited `events.dlq_replayed`, the other two consumers skipped it. Memory (`docker stats`): kafka 388 MB, connect 292 MB, postgres 112 MB, temporal 51 MB; the consumers' process (3 groups) 146 MB. Group lag 0 at the end. Then `make events-down`, the slot dropped, `make down`.

**Tests:** 54 unit (`test_kafka_consumers.py`: poison classes, error classes, backoff, DLQ headers, commit-after-DB order with a fake consumer, duplicate, DLQ-before-offset, stop during a wait, rebalance, faults, configs) + `test_events_catalog.py` (3) + integration `test_kafka_transport.py` (6, real Postgres, fake Kafka: duplicate once, crash before/after the commit, transient ×2, poison + one task for two consumers, unknown tenant). Full unit suite and full integration suite green locally. No real-Kafka CI job (the 5.2 decision stands: a broker + Connect in CI costs ~1 GB and minutes per run; the live proof covers it).

## #059 · Phase 5.4 · Event schema versioning: JSON Schema per type, BACKWARD_TRANSITIVE in CI, upcasters · 2 Dec 2026

**Built** (ADR-035; branch `feat/5.4-5.5-schemas-chaos`): `events/schemas/<type>/v1.json` for all 32 event types + `_envelope/v1.json`; `contracts.py` (load, strict producer check in `add_event`, open consumer read + upcast, our own `uuid`/`date`/`date-time` format checks); `upcasters.py` (registry + chain, none registered: all at v1); `schema_check.py` = `make schema-check` (pure Python, vs `origin/main`, in CI's check job with a shallow fetch of main); catalog versions now come from the files; migration 0027 (the Postgres claim returns `schema_version`, so both roads upcast); `jsonschema==4.26.0` made a direct dependency (already locked through `mcp`, mypy override). Consumers judge only the types they want. 160+ new unit tests (`test_event_contracts.py`, `test_schema_check.py`, consumer cases), 2 new integration tests (a schema-breaking payload never written; a stored v9 event `dead` at once).

How the schemas were made: an `add_event` capture plugin over the full integration suite (12,212 events covering 30 of the 32 types; `ar.outbound_message.failed` and `collection.reminder_requested` written from the code by hand) + the dev DB's 293 rows → inferred types per field → a hand-written spec (enums from the code's `StrEnum`s, money patterns, nullability, required = always written) → files with one realistic example each (addresses scrubbed). Every real payload validated; the only rejected ones were **test fixtures with fake payloads** (`{"change": "committed"}`, a payment with only `bank_line_id`, `{"amount": ...}`), now made realistic. No production code path wrote an off-contract payload.

Problems found (problem → cause → fix → lesson):
1. **The checker crashed on Windows instead of reporting** (`UnicodeEncodeError` on `→`) when its output was redirected to a file during the proof. Cause: a redirected stdout uses the ANSI code page. Fix: UTF-8 stdout in the tool (and the chaos drill). Lesson: a CI tool must also be run the way people will run it (redirected, on the laptop).
2. **Decision, not a bug:** enum widening is allowed (backward compatible, consumers deploy with producers and must tolerate unknown values); a unit test holds each schema enum equal to its Python enum, so a new member can't be written before the schema allows it.

**Proof (2 Dec 2026, `docs/proofs/5.4/schema_check_proof.txt`):** throw-away branch: rename `connection_id` → `mailbox_id` in `ar.email.received/v1.json` → **FAIL** (field removed or renamed + new required field, "make it a new version (v2.json) + an upcaster"); the rename as `v2.json`, no upcaster → **FAIL** (no upcaster v1 → v2); + the upcaster → **OK**; v1 edited after v2 → **FAIL** (frozen); a v1 payload read by a consumer comes out as v2, a v3 message → `unknown_schema_version` (DLQ). Branch deleted. Full unit suite 2,200 + integration suite 375 green locally.

## #060 · Phase 5.5 · The chaos drill (six live scenarios), the DLQ flood under an ERP outage fixed with a breaker pause, incident-001 · 2 Dec 2026

**Built:** `make chaos-drill [SCENARIO=…]` (`events/chaos_drill.py`): real changes through the app's code → outbox → Debezium → Kafka → the 3 consumers, with lag (the group's), backlog (committed in Postgres, not yet handled: readable with the broker down) and the slot's WAL sampled every 2 s, a UTC timeline and PASS/FAIL per scenario; `make outbox-backfill TENANT= SINCE= UNTIL= [DRY=1]` (`events/backfill.py`: a tenant's outbox rows re-published exactly as the router makes them, audited); the dev-only fault `erp_down_file:<path>`; then the fix (`events/dependencies.py` + the pause in `ConsumerLoop`, `KafkaSource.pause/resume/rewind`), 11 unit tests (`test_consumer_breaker.py`), runbook sections 10–12, ADR-034 amendment, `docs/runbooks/incident-001.md` (SRE-book postmortem), exam 5.5.

Problems the live drill found (problem → cause → fix → lesson):
1. **An ERP outage of 2 minutes dead-lettered 5 good payments (5 tasks, 5 replays).** Cause: 5.3's bounded retries (~31 s, then the DLQ) can't tell a bad message from a down dependency. Fix: a circuit breaker per dependency (ERP / Temporal / Postgres; open after 3 in a row, probe every 15 s); open → pause the partitions, hold the message, don't count the failures; poison/permanent still DLQ. Re-run: **0** dead letters, paused 124.1 s, resumed 9 s after the ERP returned, 36/36 once. Lesson: a written-down consequence isn't a measured one; the DLQ is for bad messages, not for bad days.
2. **After a 60 s broker kill, Kafka Connect left the connector UNASSIGNED** (task shown RUNNING, slot inactive, 38 payments stuck in the outbox for 3 minutes). Cause: with one broker the Connect worker lost its group coordinator after 3 s, revoked the Debezium task and couldn't stop it cleanly ("failed to properly shut down, has become unresponsive"); the herder never reassigned it. A REST restart didn't help; a container restart did. Intermittent: **stuck in 2 of 4 broker kills** (runs 1 and 3; `docs/proofs/5.5/chaos_drill_3_broker_x2.txt`), never a payment lost or doubled. Fix: the drill now checks "recovers by itself within 120 s" and does the documented recovery if not; runbook section 12; action open for M6 (a liveness probe on connector state + slot `active`). Lesson: trust the slot's `active` flag over Connect's status API.
3. **The drill's own backfill check was wrong** (expected 10 re-published rows; each change writes 2 outbox rows). The registrations were right (10, the inbox skipped every repeat). Fixed the count, not the expectation on effects.
4. **The 5.3 proof's replay step relied on the old behaviour** (ERP down 6 times → DLQ). With the pause it would never dead-letter, so it now injects a timeout no breaker claims (`unattributed:6`). Re-run live after the change: **25/25** (`docs/proofs/5.5/events_consumers_proof_rerun_after_fix.txt`).

**Proof (2 Dec 2026, `docs/proofs/5.5/`):** run 1 (before the fix) 16/18 (the ERP scenario FAILED as described; the backfill FAIL was the drill's count; the broker PASS needed the manual Connect restart, noted in the file); run 2 (after) **19/19** in 435 s:
| Scenario | Result (run 2) |
|---|---|
| 1. broker killed 60 s, 50 payments | 0 lost, 0 doubled (50 registrations); recovered by itself; backlog peak 38, lag peak 38, drained 33.0 s after the broker's return; WAL held ≤ 1.21 MB (cap 1 GB); 0 duplicate copies on the topic |
| 2. 5 poison in 40 payments | 5 per consumer's DLQ (3 `bad_json`, 2 `invalid_payload`: the 5.4 schema check), 5 tasks (one per message), 40/40 once, lag peak 1 |
| 3. consumer killed mid-burst of 100 | 39 handled before the kill; restart 8.5 s; 100 effects, 0 doubles; 1 redelivery skipped by the inbox; recovered in 13.1 s; lag peak 59 |
| 4. ERP down 2 min, 36 payments | **0 dead-lettered** (run 1: 5), 0 tasks (5), paused 124.1 s, lag peak 32, 36/36 once |
| 5. Connect stopped 20 s, slot intact, 30 payments | RUNNING 7.4 s after start, 30/30 once, 0 re-published copies, WAL held 0.42 MB |
| 6. slot gap + backfill | 10 changes never reached Kafka; `make outbox-backfill` → 10 registered once in 0.5 s; again → still 10 |
Memory (`docker stats`): kafka 392 MB, connect 288 MB, postgres 127 MB, temporal 92 MB; the consumers' process 78–156 MB. Honest limits: one broker (RF 1), synthetic traffic of tens of events, the ERP outage injected at the connector boundary, a fake ERP.

**Tests:** unit 2,212 + the new breaker tests green locally; integration 375 green locally (before the breaker change) + `test_kafka_transport` / `test_events_bus` re-run after it.

## #061 · Phase 5.5 follow-up · A flaky CI hang found by a duplicate run: the Temporal test-server download had no timeout · 2 Dec 2026

**Problem.** CI ran twice on the same commit (8d3cf5e). Run 46935267732: integration green in ~4 min. Run 46937912661: `test_constraints.py` finished at 18:19:35, then **nothing** until the 15-minute job limit cancelled it; no traceback. The next file is `test_credit_note_saga.py`.

**Cause.** Not the 5.4/5.5 code (the breaker is Kafka-mode only; the saga file never touches it). `test_credit_note_saga.py` is, alphabetically, the **first** integration file that calls `WorkflowEnvironment.start_time_skipping()`, and on a fresh runner that call **downloads the Temporal test server** (temporal.download, a ~60 MB binary, into the temp dir). sdk-core does it with a bare `reqwest::Client::new()`: no connect, read or total timeout, for both the lookup and the archive (`temporalio/bridge/sdk-core/crates/sdk-core/src/ephemeral_server/mod.rs`). One stalled connection = a test that waits forever. The laptop never shows it: the binary is cached in `%TEMP%` since 19 Nov. Shown locally with an empty temp dir and a proxy that accepts and never answers: `start_time_skipping()` sat silent until killed at 60 s.

**Fix.**
1. `make temporal-test-server` (`scripts/temporal_test_server.py`), a CI step before `make test-int`: the download in a child process, killed after 120 s, 3 tries (a killed try's `.downloading` file removed first), so the tests start a cached binary and never touch the network. Proof: empty temp dir → ready in 4.8 s; against the stalled proxy → 3 × 120 s, exit 1 in 370 s (the step's own limit is 7 min) instead of hanging.
2. Defence in depth: **pytest-timeout 2.5.0**, 120 s per integration test (`backend/tests/integration/conftest.py`; the slowest test is 31.5 s; `odoo`/`salesforce` tests unlimited, run by hand). Re-running the original hang with the guard: the test failed at 124 s with the stack dump instead of hanging.

**Proof (local, final code).** `test_credit_note_saga.py` 20/20 green (23–25 s per run; 11/11 before the change too); full integration suite twice: 375 passed in 368 s, both times (slowest test 28.7–31.5 s).

**Lesson.** "Flaky" can be the network, not the code: a first-use download inside a test is an unbounded wait the laptop's cache hides. Fetch tools in their own bounded CI step, and give every test a time limit so a hang fails fast with a stack instead of eating the job.

## #062 · Phase 6.1 · Production container images: one backend image for every process, an embed image, the web image; scans, size gates and a smoke test on the real images · 5 Dec 2026

**What.** PR #94 (`832438c`, ADR-036). `backend/Dockerfile`: multi-stage uv build (`--locked --no-dev --no-editable`), python 3.13.18-slim-trixie + uv 0.13.9 by digest; targets `runtime` (api, mcp, workers, event processes, migrations; `LOCAL_EMBEDDINGS=false`) and `runtime-embed` (worker-agents with CPU torch; weights not baked: fetched into a `/models` volume at the revision pinned in `models.toml`, `python -m cashflow.llm.prefetch`, `HF_HUB_OFFLINE=1` with a filled volume). `frontend/Dockerfile`: Node 22.23.5 build → `nginx/nginx-unprivileged:1.30.7-alpine` (SPA fallback, same-origin `/api` proxy, CSP with no inline script/style, hashed assets immutable for 1 year). uid 10001 / 101, read-only root fs, `cap_drop: ALL`, no pip at run time, OS packages upgraded at build. CI job `images`: hadolint v2.15.1, Trivy v0.76.2 (fixable HIGH/CRITICAL = fail; misconfig + secrets), size gates, `scripts/images_smoke.py` against Postgres/Redis/Temporal/S3. Every action pinned by full SHA (trivy-action tags were hijacked in March 2026, CVE-2026-33634).

**Step 0 found.** `REPO_ROOT` came from `__file__`, which means nothing once the package is installed into site-packages → `CASHFLOW_HOME` (image = `/app`). Alembic now uses `script_location = cashflow.db:migrations` (a package resource: same file from the checkout and the image). BLUEPRINT §2.1 listed start commands that never existed (`events.consume`, `worker --queues`): corrected to the as-built ones.

**Problem → cause → fix.** First CI run: the backend image's secret scan failed on 7 Anthropic SDK files (a docstring example, not a credential) although a waiver existed. Cause: Trivy matches waiver paths as globs against the path **as that scan mode reports it**: `trivy image` says `/app/.venv/...` (leading slash), `fs`/`rootfs` say `app/.venv/...`; the local proof had used `fs`. Fix: both forms, still scoped to rule `gcp-service-account` and the `anthropic` package; proved with a hand-built image archive (the 7 files hidden, a control copy outside the package still flagged).

**Proof (CI, run on `b1079de`).** Sizes: backend **486 MB** (gate 500; 143 MB gzip), web **58 MB** (gate 60; 28 MB), embed **1,916 MB** (gate 2,500; 530 MB). Trivy: 0 fixable HIGH/CRITICAL; 2 waivers with reasons, expiring 2027-03-31 (backend no HEALTHCHECK; the SDK docstring). Smoke: every check PASS: migrations to 0027 from the image as `cashflow_migrator`, `/healthz` + `/readyz` 200, worker polls `wf` + `io`, 17 web checks (headers, CSP, cache, gzip, SPA route, 404 for a missing asset, `/api` → 401 problem+json, JWKS), non-root + read-only + no capabilities + memory limits on all three, missing config → refuses to start naming the settings (no secret echoed), SIGTERM stops api / worker / web in 0.6 / 0.3 / 0.1 s, embed: `2.15.0+cpu`, no CUDA, no weights baked. Laptop: Docker was down, so CI is the only place the images were built (unit tests 2213 passed locally).

**Lesson.** Test a scanner waiver in the **same mode** CI runs (image vs fs report paths differently). And the backend is 14 MB under its gate: one large dependency would break it, so slimming is a 6.4 item, not a later surprise.

## #063 · Phase 6.2a · The Helm umbrella chart on k3d: the whole core stack on Kubernetes 1.37, proven by CI on the first run · 5 Dec 2026

**What.** PR #96 (`d7112e0`, ADR-037). `deploy/helm/cashflow`: api, mcp, worker-workflows, worker-agents, events, web; migrations as a pre-install/pre-upgrade hook Job; probes for every process (new `observability/health.py`: `/livez` = the process loops turn, `/readyz` = plus Temporal / Postgres; mcp `/readyz`; `python -m cashflow.ops.checks` for `helm test`); PSA `restricted` enforced; non-root, read-only root, no capabilities, seccomp; default-deny NetworkPolicies with explicit allows; requests/limits, HPA, PDB, topology spread, `maxUnavailable: 0`; secrets only by `existingSecret`; Traefik Ingress with a run-time local CA (`make k3d-tls`) + optional Gateway API HTTPRoute; `values.schema.json`. Dependencies as separate releases: CloudNativePG 1.30.2 (PG 18.7 standard image, pgvector 0.8.7), Redis 8.10.3, RustFS, Temporal chart 1.8.0 (server 1.32.2) on Postgres without Elasticsearch, `numHistoryShards` 4 on k3d (cloud value decided in 6.5). Tools by checksum into `var/tools`: k3d 5.9.0, Helm 4.3.2, kubectl 1.37.2, kubeconform 0.8.0, helm-unittest 1.2.1.

**Proof (CI job `helm`, first run green).** 61 chart unit tests, kubeconform strict (1.37); a real k3d cluster: install, `helm test` (api health, migrations at 0027, pollers on `wf`/`io`/`llm`, web, `/api` → 401 problem+json), pgvector 0.8.7, api pod deleted → replaced with the Service never empty, NetworkPolicy (another namespace and an unlabelled pod can't reach Postgres/Redis; the api can), PSA rejects a privileged pod, HTTPS through Traefik with our CA, `helm upgrade` with **0 failed of 392 requests** during the rollout, RAM **1,154 Mi pods / 2,944 Mi whole stack** (gate 4.5 GB), uninstall leaves nothing. Temporal on PG 18 (not on Temporal's tested list) works.

**Lesson.** Make the chart prove itself in CI on a real cluster (install, test, kill, upgrade under load, uninstall), not just `helm lint`: it is the only way a chart change can't silently break a deploy.

## #064 · Phase 6.2a live run · The laptop install found three Windows-only setup bugs and two real sign-in bugs · 6 Dec 2026

**Setup (Windows only; CI on Linux never hits them).**
1. kubectl couldn't reach the cluster: k3d on Docker Desktop wrote `host.docker.internal` (the LAN IP) into the kubeconfig; the Windows firewall drops it → `kubeAPI` on `127.0.0.1:6550` (also keeps the API off the LAN).
2. `make k3d-images` printed nothing and never built: under PowerShell, make runs `cmd`, whose `date` builtin waits for a new date → the `CREATED` label now comes from `git log -1 --format=%cI` (portable and reproducible).
3. `make k3d-tls`: openssl not on PowerShell's PATH → the script finds Git for Windows' copy.
Also: the low-memory reaper stopped a long background build twice → long laptop builds run in the user's own PowerShell window.

**Sign-in bug 1 (F5 storm → signed out).** Every page load trades the refresh cookie for an in-memory access token; the 11th reload in 5 s hit L4 (10 refreshes/min per user) → 429 → the web app treated any failed refresh as "signed out". Fix: 429/5xx = "not now": wait `Retry-After` (≤ 10 s), retry twice; only a 401 ends the session.

**Sign-in bug 2 (the real cause, found by retesting).** API log: `refresh 200` at 02.652, then `refresh token reused: token family revoked` at 02.729. F5 during a refresh drops the response carrying the new cookie; the next page sends the old token 77 ms later; reuse detection (1.4a) treated a normal user as a thief. The same race hits two tabs (an open finding since M2). Fix (user-approved value): a **30 s reuse grace** (Okta's "grace period for token rotation" default; range 0–60), only while the successor was never used; the family is rotated again from that successor (one live token per family) and audited `user.refresh_token_grace`. Older reuse, or reuse after the successor was used, still revokes. PR #97.

**Proof (live, after both fixes).** F5 storm: 26 refresh calls → 16 × 200, 10 × 429 waited and retried, **0 sign-outs, 0 revoked families**. Also live: whole stack via `make k3d-core` steps, `helm test` all PASS, Omar signed in over HTTPS through Traefik, dashboard from the cluster DB (demo tenant seeded through port-forwards), an api pod deleted → a new pod served refreshes within seconds.

**Lesson.** A security control that fires on normal behaviour is a bug, and only a real browser finds it: rotation reuse detection needs a grace window for lost responses, and "rate limited" must never mean "signed out". Retest after a fix: the first fix (429) was real but not the whole story.

## #065 · Phase 6.2b · Kafka on Kubernetes (Strimzi 1.3.1, Kafka 4.3.2) + Debezium in the cluster: TLS + SCRAM, least-privilege ACLs, topics as code; the broker-kill drill recovers with no person · 8 Dec 2026

**What.** PR #99 (`4aebc79`, ADR-038). Strimzi operator as its own release (watches `kafka` only, PSA restricted); Kafka 4.3.2 KRaft via KafkaNodePool (k3d 1 dual-role node RF 1; cloud values 3 controllers + 3 brokers, RF 3, min ISR 2, racks, PDB); one listener, TLS + SCRAM-SHA-512, `authorization: simple`; 17 topics and the users as CRs, ACLs audited by `helm-check`; every Kafka client in the app through `kafka_run.connection()` (prod Kafka mode requires SASL_SSL). Own `cashflow-connect` image: the Strimzi base by digest + Debezium 3.7.1.Final by checksum, Cruise Control and the Exporter removed, guava 33.5.0 → 33.7.2 (fixable HIGH CVEs found by a remote Trivy scan of the base). CNPG logical replication with `max_slot_wal_keep_size` 768MB; migration 0028 (Debezium grants). Connector health: Strimzi probes + `autoRestart` + our watchdog (restarts the Connect pod after 90 s unhealthy, 300 s cooldown, RBAC on the named pods only), `checks cdc` as a helm test.

**One bug found in the helper's own review before CI.** `SASL_SSL` sat in the shared ConfigMap, so the api, workers and the migrations Job would have refused to start (prod Kafka mode check). Moved onto each consumer's Deployment.

**Proof (CI job `helm-events`, first run green, 2 CPU / 8 GB runner).** (a) a real approve + apply → outbox → Debezium → Kafka → collections / erp-writer / signaller: one inbox row each, one ERP registration, 850 ms commit → erp-writer inbox; (b) the same event republished → ignored, logged `outcome=duplicate`; (c) poison → every consumer's DLQ at once (no retries), one task naming all three; (e) the erp-writer's own credentials: another consumer's topic → `GROUP_AUTHORIZATION_FAILED`, writing an event topic → `TOPIC_AUTHORIZATION_FAILED`, metadata shows only its own topic + DLQ; (f) PLAINTEXT, port 9092, TLS without SCRAM, wrong password: all refused, the ops user connects; (g) pods 2,865 Mi (gate 4.5 GiB), whole stack 4,399 Mi (gate 5 GB); (d) broker force-killed → back in 24 s; a change committed during the outage; the connector RUNNING again with its slot active **156 s after the kill with no person** (Strimzi `autoRestart`; watchdog restarts: 0); the outage's event delivered exactly once per consumer. Images: `cashflow-connect` 618 MB (base 714 MB), uid 1001, plugin folder root-owned read-only.

**Lesson.** incident-001's action item is closed by layers: the platform's own restart first (Strimzi `autoRestart`), our watchdog as the backstop with a cooldown, and a drill that proves the first layer is enough. Security on the bus is CRs in Git (users, ACLs, one TLS listener) checked in CI, not a console setting.

## #066 · Phase 6.3 · Argo CD app-of-apps: deploy by Git, proven in CI; five CI rounds on one check taught us to make failures self-explaining · 8–9 Dec 2026

**What.** PR #101 (`1169ef1`, ADR-039). Argo CD v3.6.2 (chart 10.18.3) on k3d: locked projects, root app-of-apps with sync waves (namespaces → operators → platform-dev → Temporal → Kafka → app → CDC), automated sync with prune + selfHeal, migrations as PreSync, helm-test pods outside the Argo app, a read-only deploy-key script, an in-cluster soft-serve git server for CI. PR #102 (`ff5492b`) added `workflow_dispatch` with `only=` so one job can be debugged in ~25 min.

**Problems → causes → fixes (in order).**
1. Proof's helm-test pods "not found": `helm template` leaves `metadata.namespace` unset, so `kubectl apply -f -` put them in `default` → pin the namespace.
2. Root app OutOfSync for 45 min while every child was Synced: the root rendered `directory: {recurse: false}`, a zero value Argo CD normalizes away (`NormalizeSource`), so desired ≠ live forever → don't render empty blocks; `helm-check` now fails on any.
3. A flaky `k3d image import` hung on a closed Docker socket → one image per call, 180 s per attempt, 3 attempts, verified on every node with `ctr`.
4. Proof (e1): a schema-refused value was never applied (safe) but Argo CD reported it only after > 300 s. Three wrong guesses (proof wording, repo-server revision cache) cost three 70-min rounds. The debug dispatch's 10 s timeline then showed the controller logging "Ignoring temporary failed attempt" every minute: Argo CD hides a manifest-generation error for `controller.repo.error.grace.period.seconds`, which it parses **as a duration** (`env.ParseDurationFromEnv`, `argocd_application_controller.go:255`). Our `"60"` failed to parse and silently fell back to 180 s → `"60s"`: reported in 178 s.
5. After #102 merged, #101 got no CI at all: both branches edited the same lines of `ci.yml`, the PR was unmergeable, and GitHub runs no `pull_request` CI then → merge main, keep the branch file, prove the tree is identical.

**Proof (CI, all green).** All apps Synced + Healthy in wave order; a Git change rolled out with 0 failed of 1,469 requests; hand edits reverted in 3 s; prune and restore; a bad image degrades while the old pods serve and a revert recovers (0 of 8,323 failed); a schema-refused value reported in 178 s and never applied; Argo CD 233 Mi, stack 3.8 GB.

**Lesson.** Don't guess across 70-minute CI rounds: make the failing step print a timeline and the components' own logs, and have a one-job debug path. And read the setting's parser, not its name.

## #067 · Phase 6.4 · Supply chain: our own signing key, SBOM + provenance attestations, Kyverno refuses anything else; the CI minutes ran out · 9–10 Dec 2026

**What.** PR #103 (`af46472`, ADR-040). Images pushed to a CI registry, a CycloneDX SBOM (Trivy) and a SLSA v1 provenance per image, `cosign sign` + 2 × `cosign attest` with **our own key** (private key + password only in GitHub secrets, step-scoped; no public transparency log; `key.kms` seam for 6.5). Kyverno 1.20 `ImageValidatingPolicy` (Enforce): our images by digest, signed by our key, with an SBOM and a provenance from our workflow (production: from `main`); a second policy allows only exact third-party `repo:tag@sha256`. Backend image slimmed (build-only files pruned): **486 → 459 MB**; embed 1,916 → 1,774 MB.

**Problems → causes → fixes.**
1. Kyverno refused our correctly signed images ("no signatures found") although `cosign verify` passed: Kyverno 1.20 lists referrers honouring the insecure-registry option but fetches each one over HTTPS (`loadBundles`, `ivpol/cosign/verifier.go`) → the CI registry now serves **verified TLS** with a per-run CA trusted by every client; the silently-broken `allowInsecureRegistry` was removed.
2. `helm test`'s pollers pod printed PASS and then hung 5 min (also #102's smoke): the Temporal client's Rust runtime can block interpreter shutdown → probes flush and `os._exit` after the verdict.
3. Proof steps (c)/(d) found no signatures in copied repos: registry:3.1.2 has **no OCI referrers API**; cosign and Kyverno fall back to the `sha256-<hex>` tag scheme → the proof reads and writes both.
4. **GitHub Actions minutes ran out** (GitHub Free: 2,000 min/month for private repos; our cluster jobs are 30–70 min each): every job was refused. The user chose to make the repo **public** (warned first: employer details, pre-rename history, personal email, screenshots, code copyable before judging; a $15 budget was recommended instead), to be made private again later.

**Proof (CI, all green).** (a) 8 app pods on signed digests admitted; refused with the right reason: (b) unsigned (Pod and Deployment), (c) another key, (d) no SBOM ("no CycloneDX SBOM attestation"), (e) an unlisted third-party image, (f) a tag instead of a digest; (g) Kyverno 81 Mi, pods 1,272 Mi, stack 3,305 Mi.

**Lesson.** A security control that can't verify must fail closed, and ours did every time; the work was making the *test setup* honest (each bad image really is what the step says). Budget CI minutes like cloud money.

## #068 · Phase 6.5 · Terraform for AWS written and validated offline; the real account turned out to be a projects account (Stockholm only, $91 left) · 10–15 Dec 2026

**What.** PR #105 (`626c14d`, ADR-041): `infra/aws/` with three roots and states in one S3 bucket (native lock files): `bootstrap` (KMS data key, asymmetric KMS signing key for cosign, 4 IMMUTABLE ECR repos, budgets, GitHub OIDC with plan / apply / ci-release roles, a permissions boundary), `envs/demo` (per session: VPC with one NAT, EKS 1.37 with Pod Identity, RDS PostgreSQL 18.7, ElastiCache Valkey, S3, Secrets Manager; secrets through write-only arguments so they never reach state) and `envs/judge` (one k3s box, SSM instead of SSH). Guards: apply needs `CONFIRM=yes-i-accept-charges`, refuses the root user, applies exactly the saved plan; `make aws-cost-check` lists anything billable left. CI `terraform.yml` (path-filtered): fmt, validate, tflint, Trivy config. Offline: all green; nothing applied, $0.

**Problem → cause → fix.** The plan assumed a standard account in me-central-1 with $200. The user's account facts (15 Dec): a **"Sign up for AWS (new)" projects account on the Free plan**: home Region **eu-north-1 (Stockholm), fixed**; no IAM Identity Center or Organizations (which would silently upgrade to Paid and wipe the credit); only Free-plan EC2 types (t3/t4g micro/small, c7i-flex.large, m7i-flex.large); **$91** credit left, 164 days; 5/5 Elastic IPs held by stopped old projects (~$25–30/month of idle cost). → Re-targeting in progress (`feat/m6-6.5b-account-fit`): the region becomes a variable (eu-north-1 here; me-central-1 documented for customer/BYOC accounts), Free-plan instance types, the bootstrap applied from **AWS CloudShell** and the environments from **GitHub Actions via OIDC** (no AWS keys anywhere), budgets $10/$40/$80. The user released all old Elastic IPs.

**Lesson.** Read the real account's limits before designing to a price list: the account type (projects vs standard) fixed the Region, the instance types and the admin path. Residency must be said honestly: the demo runs synthetic data in Stockholm; UAE-region deployment is for customers' own accounts.


## #069 · Phase 6.5 · The first real AWS apply: bootstrap from CloudShell, the demo env from GitHub Actions, seven real-world findings, then healthy · 16 Dec 2026

**What.** Bootstrap applied from AWS CloudShell (as the console's `AccountFullAccessRole`, never root): state bucket with native lock files, data + signing KMS keys, 4 IMMUTABLE ECR repos, budgets, GitHub OIDC with `plan` / `apply` / `release` roles. GitHub repo variables set (AWS_REGION, the 3 role ARNs, EKS_ADMIN_ARNS) and the environment `aws-apply` created (the user is the required reviewer; `main` only). The demo env (145 resources) was created from GitHub Actions in four `up` runs, each approved by the user.

**Findings → fixes (PRs #108, #109, #110).**
1. CI could not assume any role: the repo uses GitHub's **immutable OIDC subject** (`repo:<owner>@<owner-id>/<name>@<repo-id>:…`, `gh api …/actions/oidc/customization/sub`) → `github_sub_prefix` variable (SUB_PREFIX in the CloudShell script). Safer: a re-registered repo name can't assume the roles.
2. `terraform plan` calls `secretsmanager:GetRandomPassword` for ephemeral passwords; ReadOnlyAccess lacks it → granted to the plan role (returns random characters only).
3. `count` derived from a policy JSON that depends on new resources → a plan-time bool `attach_inline_policy` (and its default bug, caught by the PR's real plan).
4. RDS `manage_master_user_password` creates secret `rds!db-<id>` as the caller → the apply role may manage `rds!*` secrets only.
5. The EBS CSI add-on crash-looped ("no EC2 IMDS role found"): a separate Pod Identity association raced the add-on → the add-on carries its own association; later `resolve_conflicts = OVERWRITE` for leftovers, and one orphan association deleted by hand (`aws eks delete-pod-identity-association`).
6. EKS access entry "invalid principal": the console role's ARN has a path (`role/managed/AccountFullAccessRole`) → EKS_ADMIN_ARNS uses the full ARN.
7. Karpenter EventBridge rule names exceeded 64 chars → `rule_name_prefix = "cf-kp-"`.

**Proof (live, CloudShell, read-only).** EKS ACTIVE 1.37; node group ACTIVE (2 × c7i-flex.large); add-ons vpc-cni, coredns, kube-proxy, eks-pod-identity-agent, aws-ebs-csi-driver all ACTIVE; RDS PostgreSQL 18.7 available; ElastiCache Valkey available. `Apply complete! Resources: 1 added, 80 changed, 0 destroyed` (final run). Then `down`: **Destroy complete! Resources: 146 destroyed**; `cost-check` (read-only): nothing of ours billable beyond the bootstrap (2 KMS keys, state bucket, 4 ECR repos ≈ $2.9/month). Session ≈ 8 h × ≈ $0.40/h ≈ **$3–4** (estimate; AWS billing has the exact figure). The account's burn after the session ≈ $13/month, ≈ $10.5 of it the user's other stopped projects' EBS volumes.

**Lesson.** Real clouds disagree with docs in small ways (immutable OIDC subjects, ARN paths, name length limits, ephemeral calls during plan, add-on/association races). Each was found by a real run within minutes because every apply is a reviewed, re-runnable GitHub job that resumes from state — not a console click.

## #070 · Phase 6.6 · The app on EKS with real Odoo and Salesforce at a public HTTPS URL: five cloud-only findings overnight, then the live A-to-Z · 16–18 Dec 2026

**What.** PR #112 (ADR-042): CloudFront (VPC origin, no domain) → a Terraform-owned internal ALB → pods via TargetGroupBindings; S3 through EKS Pod Identity (no static keys); the `AwsKms` envelope adapter; External Secrets 2.15.0 from Secrets Manager; images pushed to ECR and signed with the AWS KMS key (`release` job), Kyverno enforcing the KMS public key; the Argo CD pull model (the runner's /32 allowlisted only while Argo CD installs); RDS PostgreSQL 18.7 with pgvector 0.8.6; **real systems, no fakes in prod**: Odoo 19 in the cluster (its DB on RDS, its own CloudFront URL), the Salesforce DE org, real Gmail connect + `users.messages.send`; no Kafka on EKS. Release digests: #113, #116.

**Findings → causes → fixes (each found by the live run, fixed by PR + green CI).**
1. CI's helm-check couldn't render eks-platform: the RDS CA bundle was git-ignored by `*.pem` → a narrow whitelist for public CA files (#112).
2. `up` timed out at wave 4 and the diagnostics printed only `ExpiredTokenException`: the Argo CD wait (3,900 s) outlived the 1-hour role session → wait 3,000 s, fresh credentials before diagnostics, diagnostics that show Running-but-stuck pods and Jobs, a `diagnose` action (#114).
3. The DB bootstrap failed on RDS: `Only roles with the SUPERUSER attribute may change the SUPERUSER attribute` — RDS's master is an `rds_superuser` member, not a superuser, and PostgreSQL 16+ refuses even naming SUPERUSER/BYPASSRLS → `cashflow_lookup` without BYPASSRLS everywhere; migration 0029 gives it `lookup_definer` RLS policies on exactly the 10 tables its SECURITY DEFINER functions touch; integration tests prove it (#115). Argo CD then never re-ran the failed hook → a `resync` action (#116).
4. Odoo's TargetGroupBinding was refused: `x509: certificate signed by unknown authority` from the AWS Load Balancer Controller webhook — its chart makes a new self-signed CA at every render (no `lookup` under Argo CD) and a retried first sync left the webhooks' caBundle and the served Secret from different renders → the wait repairs the caBundle from the Secret and restarts the controller (#117).
5. The migrations Job failed: `MissingGreenlet` — Alembic's engine is sync, the EKS secret gave it `postgresql+asyncpg` → `postgresql+psycopg … sslmode=verify-full` (#118).
6. (17 Dec, mid-session) a Google client added during the session never reached the pods (External Secrets refresh 1 h, env read at start) → `secrets` forces a refresh and restarts the app (#119); it then failed on a missing kubectl in the `secrets` path (#120).

**Proof (live, the user's browser, 17 Dec UTC / 18 Dec Dubai, synthetic data).** `https://<id>.cloudfront.net` → signed in as Omar (controller): dashboard from the cloud DB. (1) Uploaded `docs/demo/statement_2026-11-12_ai.mt940` → the live AI (OpenRouter) suggested AED 24,085.00 → INV-2026-0076 at **0.600** ("amount equals the open amount"; it did not mention the O-for-0 typo in the reference) → approved and applied. (2) **Real Odoo**: INV-2026-0076 **PAID**, chatter "Cashflow Copilot integration: Not Paid → Paid", Payments 1 (audit `erp.payment_registered`, Odoo payment 22). (3) **Real Salesforce**: sales hold for Abu Dhabi Hospitality Group (open deal AED 245,000.00 closing 16 Feb 2027). (4) Priya (analyst, payment limit AED 25,000) approved AED 200,000.00 → "Step 1 recorded"; her Approve disappeared; Omar finished it → applied; Odoo payment 23 (partial, INV-2026-0073). (5) Settings as tenant_admin. (6) Audit log "Chain intact: 96 entries checked". (9) **MCP live on the public URL**: Claude Code (pre-registered client) → consent as Omar → "Al Noor owes AED 263,200.00 across 6 invoices; INV-2026-0076 is paid". **Not yet:** Gmail connect, a dispute → credit note in Odoo → reply sent by Gmail, an AI reminder sent by Gmail (the Web OAuth client was created and the push subscription pointed at the cloud; the reload into the pods needed #119/#120).

**Cost.** The env ran ≈ 24 h (16 Dec 22:31 → 17 Dec ≈ 22:45 UTC; 18 Dec 02:45 Dubai) at ≈ $0.43/h ≈ **$10–11**, plus cents of ECR storage (estimate; AWS billing has the exact figure). Destroyed by `down` (run 50170931103), then cost-check.

**Gaps the live test exposed (product, not infra):** no way to create a company or invite its first admin from the UI; ERP/CRM/SSO connections CLI-only; MCP only for Claude Code (not Claude.ai/ChatGPT); MCP reports "days overdue" on a paid invoice; the sales-hold task names the Salesforce org owner (the presenter's real name). → phase **6.6c Onboarding** (approved 18 Dec).

**Lesson.** A cloud's managed services differ from their open-source twins in ways no offline check shows (RDS roles, a chart's render-time certificates under GitOps, driver choice per engine). Make every failure print its own evidence, give the pipeline a way to look (`diagnose`) and to retry (`resync`), and the five findings cost one night instead of five sessions. And a live A-to-Z with the product owner finds the gaps that matter most: "can a new customer actually start?"

## #071 · Phase 6.6c · Customer onboarding without our CLI: platform console, invites, connections, AI-app connectors · 18 Dec 2026

**Why.** The 6.6 live A-to-Z (BUILD_LOG #070) showed a company couldn't start without us: no way to create a tenant (BLUEPRINT's `POST /tenants` was never built), invites and ERP/CRM/SSO connections were CLI-only, and MCP worked only for Claude Code. The product owner: "this is a real product companies will buy".

**What.** PR #122 (ADR-043), migration 0030; images in release b77a347 (#123).
- **Platform console** `/platform`: the first staff admin via a one-time setup token (generated into `app-env` each session), then staff sign-in with a token audience no tenant endpoint accepts. Create company (name, code, currency, residency tier, first admin) → tenant + default limits + schedules + audit + outbox `tenant.created` + an invite. Staff see the companies list only, never a company's data (support grants still unbuilt).
- **Invites:** single-use, 72 h, hashed token; sent by AWS SES (optional; sandbox = verified recipients) or shown as a labelled copy link; accept by password or the company's SSO.
- **Settings → Users / Connections / AI apps** (tenant_admin): invite, resend, withdraw, role change, deactivate (sessions + MCP grants revoked; the last active admin can't remove themselves); Odoo and Salesforce with Test connection (each failure named), KMS-sealed save, Sync now, an SSRF guard; SSO with the redirect URI to register; a per-company switch for Claude Code / Claude / ChatGPT / other.
- **Getting started** checklist from real state; MCP **Dynamic Client Registration** (RFC 7591) restricted to claude.ai / chatgpt.com callbacks; a pre-registered Claude.ai client; paid invoices no longer report days overdue.

**Proof (CI, all green).** Backend 2,498 unit/API tests; **integration on Postgres passed on its first run** (migration 0030, onboarding, company #2 isolation, invites single-use/expiry, deactivated user refused, AI-app switch revokes grants, lookup policies); frontend 145 + build; helm-check; tf-check. One k3d job flaked (Helm called Temporal "not ready" at pod age 3 s) and passed on rerun. **Not yet live.**

**Honest limits.** No password reset by e-mail, no MFA for staff, reports in AED only, no Microsoft 365 mailboxes; on EKS Company #2 shares the in-cluster Odoo database with its own key (the Odoo role has no CREATEDB); the claude.com callback isn't registered until Claude's docs list it; CIMD not built (DCR covers both apps).

**Lesson.** Test the product as its first customer, not as its developer: every step a customer must take has to exist in the UI, with the right role, before a feature is "done".

## #072 · Phase 6.6d · Password reset by e-mail; platform e-mails sent through the owner's Gmail (no domain yet) · 18–19 Dec 2026

**What.** PR #125 (ADR-043 amendment), migration 0031; images in the release of #126. "Forgot password?" on the tenant sign-in and `/platform`: always the same 202 and text (the lookup, token and e-mail run after the response: no enumeration by answer or timing); token `token_urlsafe(32)`, only its SHA-256 stored, single use, 30 min, older ones revoked; limits A10 20/h per IP, A11 3/h per account; on success all refresh tokens and MCP grants revoked, lockout cleared, audited, a "password changed" notice; SSO-only users told to use their SSO; Settings → Users → **Send reset link**. Platform e-mails (invites, resets, notices) go through a Gmail account the platform admin connects in `/platform` (scopes `gmail.send` + `openid email` only; refresh token KMS-sealed under a platform context; daily cap 400 under Google's 500; recipient domain only in the audit); not connected or failing never breaks a flow (invites fall back to the copy link). The SES identity moved to the bootstrap (verified once, off until a domain exists).

**Why Gmail, not SES, today.** SES sending `From: <owner>@gmail.com` is signed by amazonses.com from Amazon's servers, so DMARC alignment for gmail.com fails → spam or rejection. Sending through the owner's own Gmail passes. With a domain: SES domain identity + Easy DKIM → `PLATFORM_MAILER=ses`.

**Proof (CI, all green on the first run).** 2,567 unit/API tests; **integration on Postgres** (8 new reset tests + the RLS lookup list); frontend 155 + build; helm-check (eks-demo renders `PLATFORM_MAILER=gmail`); tf-check; the read-only plan with the SES data source. **Not yet live.**

**Honest limits.** A pod restart right after a reset request loses that request (the person asks again); a retry after a lost Google answer may send a reset e-mail twice (a send-only grant can't search); the platform sender must be reconnected each EKS session (the database is new each time).

## #073 · Phase 6.6 / 6.6c / 6.6d · The full live A-to-Z on EKS: a new company onboarded from the UI, a real dispute → a credit note in the real Odoo → the reply sent by real Gmail · 19 Dec 2026

**Deploy findings → fixes.** (1) `up` (run 50454078186) stopped at wave 1: `external-secrets` CRDs failed with `metadata.annotations: Too long: may not be more than 262144 bytes`. Cause: our own `resync()` (also called by the LB-controller webhook repair) created Argo CD operations **without the app's syncOptions** — Argo CD does not copy `spec.syncPolicy.syncOptions` into an operation made with kubectl (docs: user-guide/sync-kubectl.md), so `ServerSideApply=true` was lost and client-side apply hit the CRD size limit → the operation now carries the app's syncOptions and retry (#128); the wait also re-asks Failed operations every 5 min (#127). (2) The staff setup token was refused: a hidden trailing space from the AWS console copy (the check compares exactly) → `secrets` rewrote it + restarted the app; trimming is on the fix list. (3) The first dispute e-mail landed in Gmail's Spam; moved to the Inbox it was never read (a label change, not a new message) → resent; fix listed.

**Live proof (the user's browser, synthetic data, Stockholm).** `/platform` setup → staff admin; e-mail sender connected (the owner's Gmail, send-only) → **Create company "Desert Falcon Trading LLC"** → the **invitation e-mail arrived in the Inbox** → the admin set a password → dashboard AED 0.00 (nothing of Rimalcrest visible) + the Getting-started checklist → **Odoo connected from Settings** (key generated in Odoo; Save tests first; "Connected as admin") → Sync now: 79 invoices → bank account → invited a **controller** by e-mail → the controller uploaded the AI bank file (a duplicate upload was refused: "already loaded") → the live AI suggested AED 24,085.00 → INV-2026-0076 at 0.600 and said why INV-2026-0016 does not fit → approved → AR 78 invoices. **Salesforce connected from Settings** (v68.0, 10 linked accounts) → sales hold in Desert Falcon. **AR mailbox connected** (read + send) → a customer contact added **in Odoo** → synced → a real dispute e-mail → D-2026-0001 (INV-2026-0080, AED 660.00, "Ask for evidence", 3 tool calls, Sonnet 5.5 via OpenRouter) → the controller modified to a full credit → **credit note RINV/2026/00001 (D-2026-0001) posted in the real Odoo** and applied → the template reply approved → **sent from the AR Gmail and received**. **Password reset by e-mail** worked end to end. **Claude.ai connector**: automatic registration (DCR client `dcr-…`), consent "As Test Admin at Desert Falcon" → "Al Noor owes AED 262,540.00" (= 263,200 − 660; INV-2026-0080 32,010.00 open), "no open disputes" (D-2026-0001 resolved).

**Cost.** Env ≈ 06:40–≈ 19:00 UTC ≈ 12–13 h × ≈ $0.43 ≈ **$5–6** (estimate); OpenRouter balance $95.57 after the session. Destroyed at the end (`down`).

**Gaps found → the fix list** (CHECKPOINT hand-off 19 Dec): P1 UI (loading, pre-filled code, SSO buttons, topic field, in-app help, auto-fill, role-hidden actions, whitespace, company name in MCP, real name in sales hold); P2 product (contract/policy upload, automatic dispute index, customer pre-filter, Spam→Inbox mail, own Odoo DB per company, typo reasoning); P3 infra.

**Lesson.** The product owner testing as a *new customer* found what no CI test could: every step must be explainable to someone who has never seen AWS, our repo or our Google project. And our own recovery tool caused the outage: a helper that changes cluster state must carry every setting the normal path carries.

## #074 · Phase 6.6e · The 19 Dec fix list, item by item (worked through autonomously, 20 Dec night)

Each item: one PR, green CI, merged; the list itself is in the CHECKPOINT hand-off of 19 Dec.

- **P1-01 ✅ (#130)** Pages stuck on "Loading…": no API request had a time limit, so a stalled one waited forever. Every call (company app + staff console, incl. token refresh) now has a **30 s deadline** (CloudFront's default origin response timeout); a timeout reads "The server took too long to answer. Try again."; the Disputes and Needs-a-person lists show the reason with **Try again**; the caller's own abort still wins. Tests: deadline / normal / caller abort + the Disputes list recovering.
- **P3-18 ✅ (#131)** The k3d Kafka-profile memory check failed 4 PRs (5,123–5,247 MiB vs 5,120). Pods had grown only +120 MiB (2,853 → 2,973; mostly the api); `docker stats` already reports the working set, so the measure stays. The Kafka profile now runs **one api pod** (the zero-downtime proof that needs two runs in the core `helm` job), ~135–160 MiB saved. Taken early because it blocked almost every PR.
- **P1-02 ✅ (#132)** The company code starts **empty** on sign-in and reset (it showed the demo tenant to every customer). Nothing is remembered: the browser stores nothing by design (a test asserts `localStorage` stays empty after sign-in).
- **P1-03 — decided: no change.** Hiding "Sign in with Microsoft/Google" for a company without SSO would need a public pre-sign-in lookup that reveals which company codes exist (the enumeration leak the reset flow avoids); a click already says "Single sign-on isn't set up for this company code."
- **P1-04 ✅ (#133)** The Mailbox tab hides our plumbing (Pub/Sub topic, OAuth redirect address) when the platform has a topic configured, and sends no topic (the server uses its own); a developer setup without one still asks.
- **P1-05 ✅ + P1-06 ✅ (#134)** In-app **"How to get these values"** for Odoo (URL, database, API key from Preferences → Account Security) and Salesforce (My Domain; External Client App → Client Credentials → consumer key/secret), replacing a link to our internal runbook. Secret fields use `autocomplete="new-password"` (Chrome ignores "off" on password fields and had filled the user's Gmail + saved password into the Salesforce key/secret); the staff setup token `one-time-code` (its 19 Dec refusal may have been auto-fill too).
- **P1-07 ✅ (#135)** `GET /api/v1/me` returns the role's `permissions` straight from the server's `ROLE_PERMISSIONS`; **Upload bank file** and **Match by hand** render only with `upload_and_match` (hidden while /me loads). The integration test holds /me to the table.
- **P1-08 ✅ (#136)** `TrimmedStr` / `TrimmedSecret` (new `cashflow/api/fields.py`) strip surrounding whitespace from pasted values before validation: setup token, Odoo URL/database/key, Salesforce domain/id/secret, invite and reset tokens. Passwords are never trimmed. (The repo's secret scanner caught a realistic-looking fake key in the new test; replaced with an obvious placeholder.)

**Still open on the list (next session, in this order):** P1-09 MCP tools name the company; P1-10 rename the Salesforce org user (data); P2-11 contract/policy upload + section index; P2-12 automatic past-dispute index; P2-13 customer pre-filter in similar-cases search; P2-14 Gmail Spam→Inbox; P2-15 own Odoo DB per company; P2-16 typo-aware match reason; P3-17 cost-check verifies tagged items exist; P3-19 Temporal "not ready at 3 s" flake; P3-20 worker-agents rollout deadline; P3-21 domain; P3-22 staff MFA / SSO live test. Then one live session + the video.

**Lesson.** Small fixes still deserve the root cause: the stuck page was "no deadline anywhere", the visible 403 was "the web app guessing roles", the refused token was "exact comparison of pasted text"; each fix closes the class, not the one screen.

## #075 · Phase 6.6e · The fix list, part 2 (20–21 Dec 2026, overnight, autonomous)

One item per PR, built while the previous CI ran; live recordings through OpenRouter (`LLM_GLOBAL_PRIMARY=openrouter`, pre-approved).

- **P1-09 ✅ (#139)** Every MCP answer names the company: `company` in each tool's output (the token's tenant, read under RLS, never an argument) and the summary starts with it. Live 19 Dec: "Al Noor owes AED 262,540.00" didn't say for which company.
- **P1-10 — the user's choice: no change** (the demo Salesforce org's single user is the presenter; blur the name in the video).
- **P2-14 ✅ (#140)** Gmail "Not spam" is a `labelAdded` INBOX history record, not a new message: `history.list` now asks for both; a label change counts only when it adds INBOX and the message is still in the inbox.
- **P3-17 ✅ (#142)** cost-check looks up each expired tag record (EC2 describe-tags, EKS, RDS, ElastiCache, Secrets Manager, KMS, Logs, ELB) before calling it billable; the tag index keeps deleted resources for a while.
- **P2-13 ✅ (#141)** Similar past disputes: the customer filter is **inside** both halves' SQL (`hybrid.OfCustomer`); filtering after the tenant-wide top 20 let other customers crowd one out. Disputes eval re-recorded (5 turns, $0.063): 28/28.
- **P3-19 ✅ (#143)** The Helm "Temporal not ready at 3 s" flake = Helm 4.3's kstatus watcher ending early (helm/helm#31526, team-loco/loco#2996): every chart install uses `--wait=legacy`.
- **P3-20 ✅ (#144)** worker-agents' 600 s rollout deadline on 19 Dec ("1 old replicas are pending termination" for 10 min while every Deployment surged at once): the Temporal workers now roll 1 unavailable / 0 surge (they serve no request), the chart honours an explicit 0, and `secrets` restarts one Deployment at a time and prints pods + events on a stall.
- **P2-16 ✅ (#145)** Reference typos: code reads look-alike letters (O/o→0, I/i/l/|→1) both from an extracted number that misses the pattern and from a checked number the raw reference spells that way (the extractor often fixes it silently), and names it to the matcher: `INV-2026-0076 (written "INV-2026-0O76" …: letter O read as a digit)`. Calibration: 1 of 300 lines changed; both models now say "O/0 misread"; outcomes unchanged.
- **P2-11 ✅ (#147)** Settings → Documents (helper agent): PDF ≤ 10 MB / ≤ 300 pages, background `DocumentIndex`, one MSA per customer, a replacement takes over only when Ready (in the same transaction as the new tree), audit + outbox; ADR-044. Its 8 integration tests passed on their first CI run.
- **P2-12 ✅ (#146)** Root cause found: `index_sources` wrote `disputes.tsv` only after the vector; on EKS (no local model) the embedding failed and **no dispute of a new company was ever searchable** (similar-case search is full-text). Full text first now; `can_embed` false → `text_only`, no failed `llm_usage` row.
- **P2-11b ✅ (#148; its waivers removed in the docs PR)** find_clause: a plain split (MSA list + policy list) was tried and **rejected** (page-index top-1 20 → 16). Built: the ranked lookup stays; when it names no section of a kind that exists, one more lookup over that kind alone adds its picks after. Page index top-1/top-3 unchanged, disputes 28/28, red team 0/162; +1 Haiku call per lookup waived (approved).
- **P2-15 ✅ (#149, merged; live proof next session)** The demo Odoo gets a spare empty database `company2` (made by the RDS master like the main one; set up by the init container without seed data or keys; dbfilter serves both). Not run live yet.
- **P3-22a (#150, waits for the user's review)** Staff MFA (helper agent): TOTP RFC 6238 (30 s, 6 digits, SHA1, ±1 step, no replay), 160-bit secret sealed with KMS, 5 wrong → 15 min lock, 10 Argon2id recovery codes, a 5-min MFA-pending token that opens nothing else, admin reset; ADR-045. Changes the staff sign-in, so not merged without the user.

- **P2-12b ✅ (#153, 21 Dec, the user's decision: "semantic search should be on")** `find_similar_cases` runs the hybrid search: bge-m3 query vector (pgvector cosine top 20) + full text (top 20) → RRF k 60 → this customer → top 5. **Found while recording:** the first query loaded bge-m3 inside the agent's 60 s budget (a case hit the time limit); the first dispute after every EKS pod start would have too → worker-agents loads the model at start (`warm_embeddings`). Re-recorded live with bge-m3 on CPU torch: disputes **27/28** (agent-d-004 now escalates instead of requesting evidence: kept, not re-rolled), red team 0/162, mailbox chain 19/19 (the recording ran in the user's own PowerShell: the low-memory guard stops Claude's background jobs). ≈ $0.27.

**Problems → cause → fix.** (1) The first P2-13 recording cost $0 and the agent escalated 4 cases: `.env` has `LLM_GLOBAL_PRIMARY=` empty, so it went to Anthropic (no credit) → set the variable on the command; the disputes, cash, page-index, red-team recorders and the mailbox test's record switch now honour it. (2) P2-11b's split hurt ranking → the "missing kind" design. (3) #146 conflicted with #141 in one test file (both added tests) → kept both.

**Cost.** OpenRouter $95.57 → $93.61: **$1.96** for all re-recordings (disputes ×3, calibration lines, page index, red team, the mailbox test). Cloud: $0 (no session).

**Lesson.** A fix that changes what an agent sees is not done until every suite that replays the agent is re-recorded and still passes (the disputes eval, the red team and the 110-e-mail chain test all replay the same agent); and a metric that drops after a design change means the design is wrong before it means the metric is.

## #076 · Phase 6.6e · The live session of 21–22 Dec 2026: a second company end to end on EKS, with every new piece

**Before the session (21 Dec):** P2-12b semantic search ON (#153: bge-m3 + pgvector + full text, RRF; the worker loads bge-m3 at start; disputes eval 27/28, red team 0/162), staff MFA merged (#150), the k3d stack budget 5 → 6 GB (#155: the laptop no longer runs it), release run 50744562720 → digests #156.

**`up` (run 50750696566, the user's Approve):** Terraform + secrets OK; Argo CD's wait **failed** only because the cashflow app stayed "Progressing": the api/web **HPAs had no metrics** ("unable to fetch metrics from resource metrics API": no metrics-server on the cluster). Every pod 1/1 Running, 0 restarts; the seed Job completed; app 200, Odoo 303. → fix listed (install the EKS metrics-server add-on, or HPAs off in eks-demo).

**Live, in the user's browser (synthetic data, Stockholm):**
1. Google per session: two redirect URIs + Pub/Sub push endpoint (Cloud Shell).
2. `/platform` set-up with the bootstrap token → **staff MFA enrolment** (Google Authenticator, 10 recovery codes) ✅ (P3-22a live).
3. E-mail sender connected (one platform sender; "Connect another account" replaces it).
4. Create **Gulf Horizon Trading LLC** → invitation e-mail → admin → empty dashboard + checklist ✅.
5. Odoo **`company2`** ("Demo Company 2 LLC", empty) → API key → Settings → Connections: "Connected as admin" ✅ (P2-15 live).
6. In Odoo: customer Al Noor + invoice → Odoo numbered it **`INV/2026/00001`**; our extractor and matcher accept only `INV-\d{4}-\d{4}` (hard-coded) → renamed to `INV-2026-0001` in Odoo for the demo → **P2-17**.
7. Sync now → 1 invoice ✅. **Settings → Documents:** Al Noor's MSA (37 sections) + 3 policies (19/15/17) → all Ready ✅ (P2-11 live).
8. AR mailbox (Gmail #2) → Google "Access blocked" (Testing mode: not a test user) → added as test user → connected. **Finding:** a real customer can't edit our Google project → Google verification + yearly CASA (restricted Gmail scopes, needs the domain), Workspace "Trusted app" path for B2B meanwhile, Outlook connector → **P3-23, P3-24**.
9. Dispute e-mail from the customer address → **held: unknown sender** (the sender gate) because Odoo contacts are read from child contacts only, not the company's own e-mail; and the held e-mail did not restart after the contact was added → **P2-18**. Contact added in Odoo → sync → e-mail resent → **D-2026-0001**: Sonnet 5.5, 3 tool calls, **cited the uploaded MSA §7.3** + looked at the Dispute Handling SOP §6.1 (P2-11b live) → "Ask for evidence" (right: no photos).
10. tenant_admin can't approve money ("no approval limit for credit_note", correct) → invited a **controller** → Modify → partial credit AED 264.00 → **credit note RINV/2026/00001 (D-2026-0001) in `company2`** → reply approved → **received from the AR Gmail** ✅.
11. **Claude.ai connector** → "Al Noor Medical Supplies LLC owes Gulf Horizon Trading AED 396.00…" ✅ (P1-09 live) — but it called the AED 264 credit "partially paid / settled" → **P1-11**. ChatGPT skipped (no paid plan).

**Destroyed** (`down` run 50894428307, success) → cost-check 50897653029: nothing of ours billable; ~15 just-deleted items still answered EC2 describe-tags (fix P3-17b). **Not done live:** AI payment reminder by Gmail (needs an overdue invoice + the daily run), the video. **Cost:** env ≈ 11–12 h ≈ $5 (estimate; destroyed at the end); OpenRouter $93.34 before the session.

**Lesson.** Testing as a brand-new customer on default settings (Odoo's own numbering, the company e-mail as the contact, a fresh Gmail) found four real gaps that the seeded demo data had hidden for weeks: demo data must also be tried in its *un*-curated form.

## #077 · Phase 6.6e · The fix list, part 3 (22 Dec 2026, autonomous)

The four gaps the 22 Dec live session found (BUILD_LOG #076), one PR each; docs on the rolling branch `docs/fix-list-3`. Before the build: the mentor session was booked (28 Dec 9:00 GST, `docs/competition/08_SUBMISSION_PLAN.md` §7, prep pack `09_MENTOR_PREP.md`).

- **P1-11 ✅ (#158)** A credit note is not a payment. **Cause:** one lifecycle status per invoice: a partial credit leaves it `partially_paid` (`disputes/credit.py` resolve; Odoo's `payment_state=partial` too), so Claude read "partially paid, AED 264 settled". **Fix:** the stored status stays (matching, collections and the ERP sync run on it); `cashflow/invoices/settlement.py` adds the breakdown: credited = our credit notes in the ERP **whose dispute is resolved** (only then is the open amount lowered: counting earlier made credited + open exceed the total, caught in review), paid = max(total − open − credited, 0), settlement status `partially_credited` / `partially_paid_and_credited` / `paid_and_credited` / `credited`. MCP `find_invoice` / `customer_overview` give `paid`, `credited`, `credit_notes` and say "AED 264.00 credited (credit note RINV/2026/00001, dispute D-2026-0001); AED 0.00 paid"; `GET /invoices` + the Invoices page ("Partly credited", the credit-note line). Honest limit: a credit note made directly in the ERP still counts as paid. CI (incl. the two new integration tests) green on the first run; AI cost $0 (no model call).
- **P3-25 ✅ (#160)** EKS metrics: the 21 Dec `up` "failed" only because Argo CD waited on the `cashflow` app, which stayed Progressing: the api/web HPAs had no Metrics API. Added the EKS community add-on `metrics-server` (`var.addon_versions` null → AWS's DEFAULT for 1.37; port 10251 already open from the control plane in the EKS module's node rules; no AWS calls, so no Pod Identity). A read-only `plan` from `main` (run 50996522691, $0) resolved **v0.9.2-eksbuild.1** and shows the add-on created (174 to add). Note: the plan role trusts `main` only, so a plan on a branch is refused (no harm). Live proof = the next `up` (Argo CD's wait passes, `kubectl get hpa` shows CPU %).
- **P3-17b ✅ (#161)** cost-check right after `down` (run 50897653029) listed ~15 just-deleted EC2-side items (a NAT gateway in state `deleted`, security-group rules, a VPC endpoint) as "past its expires tag" at $0.00: P3-17 used EC2 `describe-tags` as the existence check, and it still answers for about an hour after a delete. Now NAT gateways, VPC endpoints, security-group rules and instances are looked up by their own Describe call with a filter (a deleted one = an empty list or a `deleted` / `terminated` state, never an error); other EC2 types keep `describe-tags`. Read-only (ReadOnlyAccess). Unit test covers deleted vs live per type. Live proof = the next `down` + cost-check.
- **P2-17 ✅ (#159)** Each company's own invoice numbering (helper agent). The tenant already had `invoice_number_pattern` (matching used it); five places still hard-coded `INV-\d{4}-\d{4}`. Now: migration 0034 `invoice_number_pattern_source` (default / erp / admin); `cashflow/invoices/numbering.py` (infer the format from real numbers: each digit run → `\d{n}`, the most common shape if it covers ≥ 80%; admin-input validation; whole-token scans; `PREFIX sep YEAR sep SERIAL` variants for `-` `/` `.`); the ERP sync adopts the ERP's format while the source is `default` (audited once; never over an admin's); Settings → **Matching** → "Invoice number format"; the extractor's schema takes any ref shape and prompt **`extract_email_facts@v2`** gets the company's format, code keeps only refs in it; dispute tools, grounding scan, reminder checks use the company's format. **Re-recorded live (OpenRouter): $0.413** — email_extract every target met ($0.0202), disputes 27/28 as before ($0.025), red team **0/162** ($0.355 + $0.013: a second record run saved 2 extractions the first had missed). **Found:** the email_extract recorder ignored `LLM_GLOBAL_PRIMARY` (went to Anthropic, $0, nothing recorded) → fixed; CI's integration job caught a test binding a date as text (asyncpg refuses it) → fixed. Gate waivers (prompt v1 → v2; red-team replay cost/case +14.5%) removed in this docs PR (baselines already rewritten in #159).
- **P2-18 ✅ (#162)** (helper agent) **(a)** the Odoo customer company's own `email` is a contact (name = the company, role `other`: on the sender allowlist, never a reminder recipient; skipped when a child has the same address); the **incremental** customer read also brings companies whose contacts changed (a contact created on its own doesn't touch the company's `write_date`; such a company is dated at its newest contact so the cursor never moves back). **(b)** at the end of every `ErpSync`, `release_known_senders()` releases, under RLS and row locks, each e-mail still held only by the sender gate (task open, ≤ 30 days, no dispute) whose sender is now an **ERP** contact: task closed with its reason, audit `email.sender_rechecked`, outbox `ar.email.sender_verified` (new schema v1) in one transaction; ErpSync re-runs the existing `EmailIngest`, where **the same gate runs again**, then extraction and triage (one dispute per e-mail). **Decided by the user (22 Dec): no manual "Release" button** — only a known ERP contact can trigger actions; adding the contact in the ERP is the fix (it also makes replies possible). CI found two test bugs written blind (a date bound as text in #159; `audit_log`'s key is `seq`, not `id`): integration tests are CI-only on this laptop, so read the model's columns before writing SQL in a test. Rebased onto #159 before merging (both touch the e-mail pipeline): combined unit 2,822 passed. Known gaps (BLUEPRINT): contacts removed in the ERP are never deleted; hand-typed contacts don't release. AI cost $0.

**Fix list part 3 done:** P1-11, P2-17, P2-18, P3-25, P3-17b. **Cost:** OpenRouter $0.413 (P2-17); cloud $0 (one read-only plan). **Live proof still to do** (next `up`, the user's call): P1-11 in Claude.ai, P2-17 with an Odoo-numbered company, P2-18 with a company-only e-mail, P3-25 Argo CD's wait, P3-17b cost-check after `down`.

**Lesson.** Tests written without a database to run them against fail on schema details (a column name, a parameter type); the fix is cheap, but each costs a CI round: before writing raw SQL in a test, read the model.

## #078 · Competition: the live demo session of 1 Jan 2027 (a new company from zero, recorded)

**`up`** run 52949328099: Terraform 16 min + Argo CD 14 min, all 10 Applications Synced + Healthy on the first try (the metrics-server add-on of #160 is now proven live). Images are still those of 21 Dec (#156), so the fixes #158, #159 and #162 were not in this run.

**Live, in the user's browser (synthetic data, Stockholm):** platform admin + authenticator app → e-mail sender → new company → invitation → empty dashboard → Odoo (the existing demo database: 79 open invoices), bank account, Gmail, 4 documents Ready, controller invited. Dispute: known sender → MSA §7.3 cited → "Ask for evidence" → the controller changed it to a partial credit of AED 330.00 → credit note RINV/2027/00001 in Odoo → approved reply received in Gmail. An unknown sender's "already approved" credit order was held. Bank file → AI match AED 24,085.00 → INV-2026-0076 (0.600, by amount) → approved → Paid in Odoo; the VAT refund stayed unmatched. Claude.ai: the customer owes AED 262,870.00 (= our own sum).

**Problems → cause → fix**
- Odoo's login page showed "database manager disabled" → two databases on one host → open `/web/login?db=<name>`.
- "Pick a PDF file" → the **Choose File** control looks like plain text, so the user missed it → to do: style it as a button.
- No reminder draft for a new company → the collections scan runs every 24 h only → to do: run it once after the first ERP sync.
- First recording was soft → OBS output was 1280x720 → set canvas and output to 1920x1080.

**Lesson.** A first-time user finds the screens that only look finished: a file picker without a button shape, and a feature that stays empty until tomorrow.

## #079 · Competition: the demo video, the final deck, the technical PDF and the link page · 1 Jan 2027

**Built:** a 1:48 silent demo from the live recordings (each scene its own file, then joined), the user's voice and face over it, joined after the pitch (5:54 of 6:00). Deck: the demo video on page 4, the live link on the last slide, a cover picture made from the live dashboard. A 6-page technical PDF in drawings (`docs/competition/technical/build_technical.py`): system map, dispute flowchart beside the real run, contract tree, payment and reminder flows, AWS today, and the event road with its Postgres (on) / Kafka (built, off) switch. Reading the code for it showed that an approved "ask for evidence" sends no e-mail yet (the dispute waits in `awaiting_evidence`): the drawing says so; to build later. A public one-page repo `cashflow-copilot-demo` (GitHub Pages) that opens the app: the submitted address stays the same when the server behind it changes. Zoho price rechecked on 1 Jan: AED 0 (free plan) to AED 799.

**Problems → cause → fix**
- A text search of the video for private words found nothing, but it had also missed a word known to be on screen → the reader (Tesseract) skips small text → crop and enlarge, plus a control frame that must be caught (3 of 3) → then 0 hits means something.
- The first transcript had the user saying "Omar is trying the prompt injection" (a false statement) → a small speech model mishears → listening again to that part gave "someone" → no re-recording.
- The deck's link was dark blue on navy → PowerPoint colours text links itself → the link is now on the shape.
- The deck's file details named a stranger as author → the library's default template → set in `build_deck.py`.

**Lesson.** A check that returns zero needs a positive control before it counts as a check.

**Later the same day:** the portal had a newer rule than its own video (deck as PDF, no embedded video) → read each live page before uploading. OCTA has a dispute workspace, which our text did not say → answers corrected at the source. Submitted at 20:44 GST.
