# `collections_tone`: the dunning tone eval (phase 4.2)

BUILD_PLAN 4.2: "Dunning evals: rubric judge calibrated against my 50 hand labels (kappa ≥ 0.7)". The 4.1 eval (`evals/collections/`) proves the **facts** of a reminder with code. Tone can't be checked with a regex, so 4.2 uses an LLM judge, and a judge is only trusted once it agrees with a person. This folder is that calibration.

**Part 1 (this commit): the label set, the rubric and the blind label sheet. No judge has run.** Part 2 runs the judge after the labels are final.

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
| `items.jsonl` | The 50 items: id, language, step, tier, subject, body, and the facts the email was written from | the label sheets, the judge (part 2) |
| `LABEL_SHEET.csv` / `.md` | The blind sheet you fill (generated from `items.jsonl`) | you |
| `item_keys.jsonl` | Where each item came from: production draft or a deliberately flawed variant, the intended flaw | **nobody until the labels are final** |
| `tone_items.py` | Cases from the corpus, the flaw plan, the sheets, the label check | |
| `generate_tone_items.py` | Makes the items through the gateway (record), or replays and compares | |
| `tone_labels.py` | `make tone-labels-check`, `make tone-labels-import-md` | |
| prompts | `tone_flaw_generator@v1` (eval only: writes the flawed variants), `tone_judge@v1` (written, **never called yet**), in `backend/src/cashflow/llm/prompts/`, hash-locked | |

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

## What part 2 reports
- κ overall (with its ~95% interval), raw agreement, the confusion matrix.
- Agreement and κ per language (en / ar) and per step (1 / 2 / 3): a judge that is right in English and guessing in Arabic must show up.
- The four criteria: how often each one decided a `bad`.
- Cost per item and p50 latency per model (from the recordings).
- After the keys are opened: your labels vs the generator's intent (production / clear flaw / subtle flaw).

## Gate plan (part 2)
A new suite `collections_tone` in `evals/gate.py`, replayed from the judge's recordings ($0 in CI):

| Number | Rule |
|---|---|
| `details.kappa` | `no_drop`, and `details.targets.kappa_0_70` must be true |
| `details.agreement`, per language, per step | `no_drop` |
| `details.labels` (items labelled) | `equal` (the label set is fixed) |
| `details.prompt`, `details.model_class` | `equal` (a new judge version re-baselines on purpose) |
| `llm.cost_per_case_usd` | `max_rise_pct 10` |

Where the judge is then used (a second opinion on drafts shown to the approver, never a gate on sending: ADR-028) is decided in part 2 with the numbers in hand.

## Known differences
- The corpus `policy_collections.pdf` (§4.3–4.4) mentions late-penalty clauses and a final-notice warning of credit hold and legal referral. The product's v1 rules (phase 4.1, ADR-028, the 4.1 forbidden-content checks) allow none of that: after the final notice, a person calls. The rubric follows the product rules.
