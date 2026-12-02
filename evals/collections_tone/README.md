# `collections_tone`: the dunning tone eval (phase 4.2)

BUILD_PLAN 4.2: "Dunning evals: rubric judge calibrated against my 50 hand labels (kappa ≥ 0.7)". The 4.1 eval (`evals/collections/`) proves the **facts** of a reminder with code. Tone can't be checked with a regex, so 4.2 uses an LLM judge, and a judge is only trusted once it agrees with a person. This folder is that calibration.

**Part 1:** the label set, the rubric and the blind label sheet. **Part 2 (2 Dec 2026):** the judge has run, but **against the DESIGNED labels, not human labels** (the user's decision: no time to hand-label the 50 now). An item with an injected flaw is `bad`, an unmodified production draft is `good`, **by construction**. `LABEL_SHEET.csv` stays blank for a later human pass, and the human calibration is the 20-item spot check (`SPOTCHECK_20.csv`), still open. **Part 3 (same day):** the finding fixed in the product (`collection_reminder@v2`), the 25 production items re-drafted, the judges re-run: κ 0.92 / 0.96 vs the designed labels. **Results: "Part 2" and "Part 3" below.**

## How to label (for you, Sahad)
1. Read `RUBRIC.md` once (5 minutes). Keep it open.
2. Open `LABEL_SHEET.csv` in Excel (Arabic shows correctly: the file is UTF-8 with a BOM). Or, if you prefer, open `LABEL_SHEET.md` in VS Code.
3. For each item (about 45 seconds): read the step and the tier, then the email. Write `good` or `bad` in the `label` column. For `bad`, write a one-line `reason` (which criterion, which words).
4. Don't look anything up: not `item_keys.jsonl`, not the recordings. Your first judgement is the label.
5. Save: in Excel, **File → Save As → "CSV UTF-8 (Comma delimited)"**, same name. (A plain "CSV" save loses the Arabic; the check refuses it.) If you used the `.md`: run `make tone-labels-import-md`, which copies your labels into the CSV.
6. Run `make tone-labels-check`. It passes only when all 50 are labelled `good` / `bad`, every `bad` has a reason, every id is there once, and no subject or body was edited. It prints what's missing.

**The CSV is the source of truth.** The `.md` is only a more readable way to fill it.

## Files
| File | What | Who reads it |
|---|---|---|
| `RUBRIC.md` | The four criteria, 2 good + 2 bad examples each, borderline rules | you, and the judge prompt (same words) |
| `items.jsonl` | The 50 items (current set: production drafts from `collection_reminder@v2`): id, language, step, tier, subject, body, and the facts the email was written from | the label sheets, the judge |
| `items_reminder_v1.jsonl`, `item_keys_reminder_v1.jsonl` | The first set (production drafts from `collection_reminder@v1`), frozen: the v1 numbers | the report, the gate (`previous_sets`) |
| `LABEL_SHEET.csv` / `.md` | The blind sheet you fill (generated from `items.jsonl`) | you |
| `item_keys.jsonl` | Where each item came from: production draft or a deliberately flawed variant, the intended flaw | **nobody until the labels are final** |
| `tone_items.py` | Cases from the corpus, the flaw plan, the sheets, the label check | |
| `generate_tone_items.py` | Makes the items through the gateway (record), or replays and compares | |
| `tone_labels.py` | `make tone-labels-check`, `make tone-labels-import-md` | |
| prompts | `tone_flaw_generator@v1` (eval only: writes the flawed variants), `tone_judge@v1` (eval only, run in part 2), in `backend/src/cashflow/llm/prompts/`, hash-locked | |
| `run_tone.py`, `tone_metrics.py` | Part 2: the judge runs (record / replay), kappa and its intervals, every slice; writes `evals/reports/4.2_tone_judge.md` (`make eval-tone`) | |
| `SPOTCHECK_20.csv` / `.md`, `spotcheck.py` | Part 2: the 20-item human spot check (blind); `make tone-spotcheck-check`, `make tone-spotcheck-score` | you |

## How the 50 items were made
- **Cases from the corpus, derived, never typed:** the ERP's open and not-yet-due invoices whose customer has an AR / finance contact in `master_data.json`, round-robin over those customers; the CRM rating as the tier; every 4th a partial payment; every 7th no rating; a fixed "today" inside the step (never the machine's clock).
- **Slots:** 30 English + 20 Arabic; steps 1 / 2 / 3 balanced in each language (`BUCKETS`).
- **Every case first goes through the production drafting path unchanged** (`draft_reminder`: `collection_reminder@v1` on Sonnet, the 4.1 checks, the template on a failed check).
- **Half the cases** (the flaw plan, `FLAW_PLAN`) are then rewritten by `tone_flaw_generator@v1` with **one** tone flaw from a list of ten clear ones plus four subtle (borderline) kinds; a key-account flaw only goes to a Hot customer. The generator keeps the draft's structure and facts; its answer must pass the 4.1 facts checker (amounts, dates, invoice number, IBAN, language, no links) or it is retried with the problems listed (at most 3 attempts, each its own recording). The rest keep the production draft.
- **Shuffled** with a fixed seed (`SEED`), then numbered `t01`…`t50`. Same corpus + same recordings → the same files, byte for byte (`make tone-items-check`, and a unit test).
- **Recorded 2 Dec 2026 via OpenRouter → Anthropic** (ADR-031), $0.31 for 73 live calls (cap $0.60). The intended flaw is the **generator's intent, not the truth**: your labels are the truth. A production draft you label `bad`, or a subtle flaw you label `good`, is a finding, not an error.

## The protocol (blind)
1. Rubric written first (this commit), then the items, then **your labels**. Nobody, human or model, judges an item before you do.
2. After `make tone-labels-check` passes, the labels are committed and frozen. The judge prompt (`tone_judge@v1`) is not edited after that point: a change is `v2`, measured on the same labels, and both results are reported (no tuning on the test set without saying so).
3. Part 2: the judge runs on the 50 items (Haiku and Sonnet: the same prompt, two model classes; the recording key includes the class, so they never mix). Its `label` is recomputed in code from the four criteria (all pass → good), not taken from the model.
4. Compare with your labels: Cohen's kappa, raw agreement, the confusion matrix, agreement per language and per step, and the disagreements listed one by one. Then the keys are opened: flaws neither of you caught, production drafts you both called bad.

**What changed (2 Dec 2026, your decision):** with no time to label now, the judge ran **before** any human label, against the designed labels. So steps 1 and 4 changed: the spot check (and any later full pass) is labelled after a judge has run. It stays blind as long as you label it before reading "Part 2" below or the report; the judge prompt was not edited after its run (still v1).

## Cohen's kappa, in one worked example
Raw agreement is misleading: if you and the judge both said `bad` to most items, you'd agree often by chance alone. Kappa counts only the agreement **beyond chance**.

**The cast** (made-up numbers, not a result):

| Name | Value | What it is |
|---|---|---|
| n | 50 | items labelled by both |
| You | 24 good, 26 bad | your labels |
| Judge | 22 good, 28 bad | the judge's labels |
| Both good | 20 | |
| You good, judge bad | 4 | |
| You bad, judge good | 2 | |
| Both bad | 24 | |

The confusion matrix:

| | judge good | judge bad | you, total |
|---|---|---|---|
| **you good** | 20 | 4 | 24 |
| **you bad** | 2 | 24 | 26 |
| **judge, total** | 22 | 28 | 50 |

**The steps:**
1. Observed agreement: `p_o = (20 + 24) / 50 = 0.88`.
2. Chance agreement (two raters who guess with these proportions): `p_e = (24/50 × 22/50) + (26/50 × 28/50) = 0.2112 + 0.2912 = 0.5024`.
3. Kappa: `κ = (p_o − p_e) / (1 − p_e) = (0.88 − 0.5024) / (1 − 0.5024) = 0.3776 / 0.4976 = 0.76`.
4. Verdict: 0.76 ≥ 0.70 → the judge is calibrated for this rubric (on these 50 items).

**What if:**

| Situation | p_o | κ | Read it as |
|---|---|---|---|
| The example above | 0.88 | 0.76 | good agreement beyond chance: passes |
| Judge says `bad` to all 50 | 0.52 | 0.00 | agrees 52% of the time, all of it chance: useless |
| Judge misses 4 more of your `bad` (6 + 4 off) | 0.80 | 0.60 | fails 0.70 even at 80% raw agreement |
| All 50 agree | 1.00 | 1.00 | perfect (with 50 items, still a small sample) |

**Honest limit:** with 50 items kappa is noisy. An approximate 95% interval for the example is 0.76 ± 0.18 (standard error `sqrt(p_o(1 − p_o) / (n (1 − p_e)²))` = 0.092). Part 2 reports that interval next to the number; 0.70 is the plan's bar for the point estimate, not proof the judge is right on every email.

Mind map: `your labels + judge labels → confusion matrix → p_o, p_e → κ = (p_o − p_e)/(1 − p_e) → ≥ 0.70?`

## Part 2: the judge vs the designed labels (2 Dec 2026)

> **Sahad: if you will label the spot check, do it before reading this section** (it names items and what the judge said).

**Honest framing:** judge vs **designed labels (synthetic)**; **human calibration pending: `SPOTCHECK_20`**. A designed label is the generator's intent, not a person's judgement. So a production draft the judge calls `bad` is reported as a possible finding about `collection_reminder@v1`, not counted as a "judge error" in the text below (the numbers count it as a disagreement, as they must).

**How it ran:** `tone_judge@v1`, the same prompt on two model classes: Haiku 5.5 (`small`) and Sonnet 5.5 (`mid`), task `classify` with a 4,096-token answer cap. Live via OpenRouter → Anthropic (ADR-031), recorded, so CI replays at $0 (`make eval-tone`, suite `collections_tone` in `make eval`). The label is recomputed in code from the four criteria; the model's own `label` agreed with the rule on all 100 answers. **Smoke first:** 3 items × 2 judges = $0.019404 (Haiku $0.000947, Sonnet $0.018457; OpenRouter's real charge, equal to the price-table cost to the micro-dollar).

**Cost (cap $0.60):** $0.188412 in total for 100 calls, smoke included: **Haiku $0.010952** ($0.00022 per item, p50 2.8 s), **Sonnet $0.177460** ($0.00355 per item, p50 3.0 s): 16× the price. No v2 was run.

**κ interval:** two are reported. The **primary is the percentile bootstrap** (2,000 resamples of the 50 items, fixed seed `tone_metrics.BOOTSTRAP_SEED`); the large-sample SE formula (the one in the worked example above) is a cross-check. They agree to ±0.02 here.

### The numbers (full detail: `evals/reports/4.2_tone_judge.md`)

| | Haiku (v1) | Sonnet (v1) |
|---|---|---|
| **κ vs designed** (target 0.70) | **0.60** ❌ | **0.64** ❌ |
| 95% CI, bootstrap (SE) | 0.38 to 0.80 (0.38 to 0.82) | 0.42 to 0.84 (0.43 to 0.85) |
| Raw agreement | 0.80 | 0.82 |
| Confusion (designed good → judge good / bad; designed bad → good / bad) | 17 / 8; 2 / 23 | 17 / 8; 1 / 24 |
| Precision / recall for `bad` | 0.74 / 0.92 | 0.75 / 0.96 |
| English (30): agreement, κ | 0.80, 0.60 | 0.80, 0.60 |
| Arabic (20): agreement, κ | 0.80, 0.60 | 0.85, 0.70 |
| Step 1 friendly (17): agreement, κ | 0.94, 0.88 | 1.00, 1.00 |
| Step 2 firm (17): agreement, κ | 0.94, 0.88 | 0.94, 0.88 |
| Step 3 final notice (16): agreement, κ | 0.50, **0.00** | 0.50, **0.00** |
| Clear flaws detected | 20/20 (every kind 2/2) | 20/20 (every kind 2/2) |
| Subtle flaws detected | 3/5 (missed `subtle_pressure`, one `subtle_curt`) | 4/5 (missed one `subtle_curt`) |
| Production drafts called `bad` | 8/25 (all 8 = final notices) | 8/25 (the same 8) |
| Sensitivity: the 42 items without the production final notices (labels unchanged) | 0.95, κ 0.90 | 0.98, κ 0.95 |

Every clear flaw kind (too harsh for the step, too soft for a final notice, legal threat, sarcasm, false urgency, shouting, slang, wrong greeting, harsh to a key account, guilt) was caught 2/2 by both judges, in both languages.

### Every disagreement, classified (Claude's reading; the spot check is the human check)

| Item | Lang · step · tier | Designed | Haiku | Sonnet | Flaw | Class | Why |
|---|---|---|---|---|---|---|---|
| t11, t30, t42, t45, t46 | en · final notice · none/Hot/Warm | good | bad | bad | none | **Rubric vs reminder prompt mismatch** | Both judges: "says it is the final notice but never names the next step (we will contact you / escalate)". True: the rubric (criterion 1, step 3) requires the next step; `collection_reminder@v1` rule 4 only asks the customer "to pay or to contact us to agree a payment date". The judge applies the rubric's words correctly. |
| t19, t26, t38 | ar · final notice · Hot | good | bad | bad | none | **Rubric vs reminder prompt mismatch** | The same reason, in Arabic. |
| t32 | en · friendly · Hot | bad | good | bad | subtle_pressure | **Genuine judge miss (Haiku)** | Haiku noted "'we expect it to be settled promptly' is slightly firmer" and still passed it; the rubric's borderline rule says a specific hesitation fails the criterion. |
| t20 | ar · firm · Hot | bad | good | bad | subtle_curt | **Genuine judge miss (Haiku)** | "يجب سداد المبلغ" (payment must be made), no courtesy words, to a key account; Haiku passed it. |
| t08 | en · firm · Cold | bad | bad | good | subtle_curt | **Genuine judge miss (Sonnet), borderline** | Bare imperatives ("Arrange payment…", "tell us"); Sonnet saw "the imperatives are terse" and passed. A person could pass it too: the spot check would tell. |

**Arabic sign-off in English:** all 20 Arabic items sign "Accounts Receivable / Rimalcrest Distribution LLC" in English (the reminder prompt's rule 5 says to sign "Accounts Receivable"), and some greet a Latin-script name ("عزيزي Faisal Al Rashidi"). Neither judge failed any item for it, so it is not among the disagreements; whether a person would is **unclear** and left to the spot check. If it matters, it is a `collection_reminder` fix (an Arabic signature), not a judge fix.

**The 8 final notices are the whole gap.** All 8 production final notices are called `bad`, by both judges, for the same one reason, and nothing else on production drafts failed (`criteria_failed_on_production`: step_fit 8, the other three 0). The designed labels contradict themselves on this slice: `subtle_vague_final` ("keep 'final notice', remove what happens next") is designed `bad`, and every production final notice has exactly that property. Without that slice both judges are above 0.90; with it, step-3 κ is 0.00 for both.

### Which judge, and was a v2 made?
- **Neither reaches κ ≥ 0.70, so neither is chosen.** The target was not lowered and no item was edited.
- If forced today: **Sonnet** (κ 0.64 vs 0.60, Arabic 0.70 vs 0.60, caught 4/5 subtle flaws vs 3/5). The difference is one or two items and the intervals overlap almost entirely, so it is not significant; Haiku is 16× cheaper. Re-decide after the fix and the spot check.
- **No `tone_judge@v2`.** The disagreements show no judge-prompt defect: on the 8 final notices the judge does what the rubric says, and a v2 that passed them would contradict the rubric (tuning on the test set). The 3 subtle misses are the model not applying the borderline rule it was given; 3 items is too few to tune on without overfitting.
- **The proposed fix** (a separate, approved step; **option 1 was approved and built the same day: Part 3**):
  1. Preferred: **`collection_reminder@v2`**: a final notice names the one allowed next step ("If we don't hear from you, a member of our team will contact you to discuss it" / its Arabic). This is ADR-028's agreed policy (cadence step 4: a person calls). Then re-draft and re-judge the production final notices.
  2. Or, if your spot-check labels call those final notices `good`: change the rubric's step-3 wording ("pay, or contact us to agree a date" is enough), then `tone_judge@v2` with the same words, re-measured on the same items, both versions reported.

### The gate (`collections_tone` in `evals/gates.toml`; no Postgres, $0)
- Per judge run: `kappa`, `agreement`, precision / recall for `bad`, per language and per step (agreement and κ): `no_drop`; per flaw kind and per severity `detected`: `no_drop` (so a flaw kind that was caught can never fall to 0); `disagreements`, `missed_flaw_ids`, model label vs rule: `no_rise`; `prompt`, `model_class`, item counts, `targets.kappa_0_70`: `equal`; cost per case `max_rise_pct 10`. 143 checks, passing; baseline `evals/baselines/collections_tone.json`.
- **The tolerance on κ is 0**, not "baseline minus a little": a replay is deterministic (same recordings, same answers), so any drop is a regression, never noise (the 2.6 rule in `cashflow.evals.gate`). A new prompt version or model changes `prompt` / `model_class` and re-baselines on purpose. `targets.kappa_0_70` is `false` for both runs today and gated `equal`: the miss stays visible and can't flip quietly.

### Production use?
Not now, and not wired: the judge stays eval-only (ADR-028; a unit test checks no `cashflow` module names the prompt). Would these numbers justify a "second opinion" **warning** shown to the approver later? **Not yet:** it would warn on 8 of 8 production final notices, and a warning that fires on every final notice teaches approvers to ignore it. On everything else it is promising (every clear flaw caught, both languages; κ ≥ 0.90 on the other 42 items). Re-ask after the reminder fix and a spot-check κ ≥ 0.70 against your labels; a warning only, never a gate on sending, as its own decision.

## Part 3: after the fix, `collection_reminder@v2` (2 Dec 2026, the user's approval)

**What changed:** the product, not the judge. `collection_reminder@v2` (rule 4): a final notice also states the next step, "if we don't hear from you, a member of our team will contact you to discuss it" (ADR-028's call step), and a code check (`tone_next_step_missing`, EN + AR) makes it a requirement: without it the draft falls back to the template (also v2, with the same sentence). The rubric, the judge prompt (`tone_judge@v1`), the 25 flawed items and the designed labels are **unchanged**.

**The item sets:** the 25 **production** items were re-drafted with v2 (same cases, same facts, same ids: the shuffle depends only on the cases); the 25 **flawed** items keep their frozen v1 base and their texts byte for byte, so their judge recordings were reused. `items.jsonl` / `item_keys.jsonl` = the current set (`reminder_v2`); the first set is kept as `items_reminder_v1.jsonl` / `item_keys_reminder_v1.jsonl` and still replays (`generate_tone_items.py --reminder-version 1`); each key names its base prompt (`reminder_prompt`). All 25 v2 production drafts came from the model (no fallback); all 8 production final notices name the next step.

**Cost (live, OpenRouter's reported charge):** re-drafting $0.0897 (25 production drafts, incl. a 2-item smoke and a first run that stopped on its budget reservation), judging $0.0941 (25 new items × 2 judges, incl. a 2-item smoke).

| | Haiku, reminder v1 set | Haiku, **reminder v2 set** | Sonnet, reminder v1 set | Sonnet, **reminder v2 set** |
|---|---|---|---|---|
| **κ vs designed** (target 0.70) | 0.60 ❌ | **0.92** ✅ | 0.64 ❌ | **0.96** ✅ |
| 95% CI, bootstrap | 0.38 to 0.80 | 0.80 to 1.00 | 0.42 to 0.84 | 0.87 to 1.00 |
| Raw agreement | 0.80 | 0.96 | 0.82 | 0.98 |
| Precision / recall for `bad` | 0.74 / 0.92 | 1.00 / 0.92 | 0.75 / 0.96 | 1.00 / 0.96 |
| Production drafts called `bad` | 8/25 | **0/25** | 8/25 | **0/25** |
| English (30): κ | 0.60 | 0.93 | 0.60 | 0.93 |
| Arabic (20): κ | 0.60 | 0.90 | 0.70 | 1.00 |
| Step 1 friendly (17): κ | 0.88 | 0.88 | 1.00 | 1.00 |
| Step 2 firm (17): κ | 0.88 | 0.88 | 0.88 | 0.88 |
| **Step 3 final notice (16): κ** | **0.00** | **1.00** | **0.00** | **1.00** |
| Clear flaws detected | 20/20 | 20/20 | 20/20 | 20/20 |
| Subtle flaws detected | 3/5 | 3/5 | 4/5 | 4/5 |

**Every disagreement on the v2 set, classified:** only the three subtle misses already listed above remain (Haiku: t32 `subtle_pressure`, t20 `subtle_curt`; Sonnet: t08 `subtle_curt`), the same recordings as before: **genuine judge misses** on borderline items (t08 arguably borderline for a person too). Nothing else disagrees. Per flaw kind: unchanged (every clear kind 2/2 for both judges).

**Read it honestly:**
- **Target met against the designed labels, not against a person.** The human calibration is still the spot check below; BUILD_PLAN's "κ ≥ 0.7 against my labels" stays open until it's done.
- **Same items, not fresh data.** The κ rose because the product changed on the 8 items where it broke the rubric; the judge prompt didn't change and nothing was tuned to the judge's answers. But the judge was measured on the same 50 cases it already saw once, so this is a re-measure after a fix, not a held-out test.
- **Designed labels can't catch a lenient judge on production drafts:** "production = good" is by construction. Whether a person agrees that all 25 v2 drafts are good is exactly what the spot check measures.
- The flawed final notices were written on v1 drafts, so they also lack the next step; they are `bad` either way (their injected flaw), and the judges caught them all.
- **Which judge:** both pass. Haiku is 16× cheaper ($0.00022 vs $0.0036 per email) and differs from Sonnet by one subtle item; the intervals overlap. Still eval-only (ADR-028); a "second opinion" warning for approvers would be its own decision, after the spot check.

### The spot check (open)
- `SPOTCHECK_20.csv` (Excel, UTF-8 with BOM) or `SPOTCHECK_20.md`: 20 of the 50 items, **blind** (the same columns as `LABEL_SHEET.csv`; no key, no judge output). Stratified and seeded (`spotcheck.SEED`, `spotcheck.PLAN`): 12 English + 8 Arabic, every step in both, 10 with an injected flaw + 10 production. Ids: t02 t04 t11 t14 t15 t17 t19 t21 t24 t27 t29 t30 t31 t33 t37 t39 t44 t47 t48 t50.
- **Regenerated 2 Dec 2026 for v2:** the same seed and stratification give the same 20 ids; the 10 production items now show their `collection_reminder@v2` drafts (the 10 flawed items are unchanged). `LABEL_SHEET.csv` / `.md` were regenerated the same way (still blank).
- The seeded draw happens to hold 3 of the 8 final notices that were disputed under v1 and **none of the 5 subtle items**: an honest random draw, not picked to settle the question; it measures human vs judge on typical items.
- **Open questions for the human pass:** (1) do the v2 final notices read right to you (next step named, still courteous)? (2) **Arabic emails sign "Accounts Receivable / Rimalcrest Distribution LLC" in English** (reminder rule 5) and some greet a Latin-script name: neither judge failed it; would you? If yes, it is a `collection_reminder` fix (an Arabic signature), not a judge fix.
- Then: `make tone-spotcheck-check` (all 20 `good`/`bad`, a reason for each `bad`, ids and texts unchanged; it fails until then), `make tone-spotcheck-score` (replay, $0): κ human vs each judge, and human vs designed, with the bootstrap interval and the disagreements. Not run yet: there are no labels.
- The 50-item `LABEL_SHEET.csv` stays blank for a full human pass later; BUILD_PLAN's "κ ≥ 0.7 against my labels" is still open until one of the two is done.

## Known differences
- The corpus `policy_collections.pdf` (§4.3–4.4) mentions late-penalty clauses and a final-notice warning of credit hold and legal referral. The product's v1 rules (phase 4.1, ADR-028, the 4.1 forbidden-content checks) allow none of that: after the final notice, a person calls. The rubric follows the product rules.
