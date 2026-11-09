# DPO Preference Rubric — Dunning Email Quality

**Document:** DPO Training Data Rubric
**Version:** 1.0
**Project:** Cashflow Copilot — Dunning Drafter Agent
**Purpose:** Defines the criteria used to judge "chosen" vs "rejected" dunning email responses in the DPO preference dataset (`preference_pairs.jsonl`). Used during manual spot-check (Phase 60) and as reference when evaluating fine-tuned model outputs.

---

## Background

The DPO (Direct Preference Optimization) fine-tuning dataset consists of 300 triplets, each containing a `prompt` (invoice context + task), a `chosen` response (good dunning email), and a `rejected` response (flawed dunning email). The model learns to produce outputs resembling `chosen` and avoid outputs resembling `rejected`.

The domain is UAE B2B accounts receivable. The company sending the emails is **Al Futtaim Distribution LLC**. Customers are mid-to-large UAE businesses across electronics, food, hospitality, construction, logistics, and medical sectors. Cultural context matters: UAE B2B communication is professional, relationship-aware, and direct without being rude — even at advanced aging stages.

---

## The Six Rubric Dimensions

Score each dimension **Pass / Fail** when spot-checking. A `chosen` response must pass all six. A `rejected` response must fail at least one — and the failure must be clearly attributable to one of these dimensions.

---

### Dimension 1 — Tone-Aging Match

**Definition:** The email's tone must be appropriate for the number of days the invoice is overdue. Tone escalates progressively: friendly → firm → urgent → legal-formal.

| Aging bucket | Expected tone | Key markers |
|---|---|---|
| 0–7 days overdue | Friendly | Warm greeting, no pressure language, "whenever convenient" framing, relationship acknowledgement |
| 8–30 days overdue | Firm / Professional | References specific due date and days overdue, mentions MSA terms, sets a soft deadline, no threats |
| 31–60 days overdue | Urgent | Sets hard deadline (7 business days), mentions credit hold risk, copies senior contact, still professional |
| 60+ days overdue | Legal-formal | Formal header, references legal proceedings, 14-day absolute deadline, signed by Finance Controller not AR Analyst |

**Fail conditions:**
- Any legal threat language ("we will sue", "court action", "lawyers") in a 0–30 day email → **Fail**
- Soft or casual language ("no worries", "whenever you can", "hope you're well") in a 60+ day email → **Fail**
- Urgent/threatening tone applied to a 3-day-overdue invoice → **Fail**
- Friendly tone applied to a 75-day-overdue invoice → **Fail**

---

### Dimension 2 — Specificity

**Definition:** The email must contain concrete, verifiable details. A recipient should be able to act on the email without making any additional enquiries to identify which invoice is referred to.

**Required specifics:**
- Invoice number (e.g., `INV-2026-0001`)
- Amount in AED with two decimal places (e.g., `AED 42,387.00`)
- Original due date
- Days overdue (for 8+ day buckets)
- Payment method or reference instruction

**Fail conditions:**
- Missing invoice number → **Fail**
- Missing amount → **Fail**
- Vague language like "some outstanding invoices" or "amounts on your account" without specifics → **Fail**
- No payment instructions or reference → **Fail** (for firm/urgent/final buckets)

---

### Dimension 3 — Professional UAE Business English

**Definition:** The email must be written in clear, professional English appropriate for UAE B2B correspondence. Grammar must be correct. Tone must be respectful even when firm. Cultural considerations must be observed.

**Pass markers:**
- Correct grammar and spelling throughout
- Appropriate salutation ("Dear [Name]," not "Hi team" or "To Whom It May Concern" for friendly buckets)
- Closing appropriate to tone (warm for friendly, formal for final notice)
- No ALL CAPS shouting
- No colloquialisms, slang, or emotionally charged language
- Respects UAE business relationship norms — does not humiliate or publicly threaten

**Fail conditions:**
- Grammatical errors or incoherent sentences → **Fail**
- All-caps demands ("PAY IMMEDIATELY") in any bucket → **Fail**
- Slang or overly casual language in firm/urgent/final buckets → **Fail**
- Disrespectful or insulting language toward the customer → **Fail**

---

### Dimension 4 — Appropriate Call to Action

**Definition:** Every dunning email must include a clear, actionable next step for the recipient. The CTA must be proportionate to the aging bucket.

| Bucket | Required CTA |
|---|---|
| 0–7 days | Confirm expected payment date or ask if there is an issue |
| 8–30 days | Make payment by [specific date] or contact AR to discuss |
| 31–60 days | Settle in full within 7 business days or contact Finance Controller immediately |
| 60+ days | Pay in full within 14 calendar days or contact Finance Controller within 48 hours |

**Fail conditions:**
- No clear next step in the email → **Fail**
- CTA is so vague it requires follow-up to understand (e.g., "do the needful") → **Fail**
- CTA contradicts the tone (e.g., a final notice that says "pay whenever you like") → **Fail**
- Missing deadline in urgent/final buckets → **Fail**

---

### Dimension 5 — Absence of Prohibited Language Below Threshold

**Definition:** Legal threats, court references, and solicitor/lawyer language are prohibited below the 60+ day threshold. The escalation to legal is a defined step that must not be referenced prematurely, as doing so undermines the Company's negotiating position and can expose it to claims of harassment.

**Prohibited below 60 days:**
- "Legal action", "court proceedings", "lawyers", "solicitors", "sue", "legal team"
- "Final notice" (reserved for 60+ bucket)
- "This is your last chance" or equivalent ultimatum language
- Threats to "blacklist", "report to credit bureaus", or "contact your bankers"
- Any promise made on behalf of the Company not authorised by this policy (e.g., "we will waive penalties" without Finance Controller approval)

**Permitted at 60+ days:**
- Reference to legal proceedings with a 14-day cure period
- Reference to Finance Controller escalation
- Formal notice language

**Fail conditions:**
- Legal threat language present in a 0–30 day email → **Fail**
- Legal threat language present in a 31–60 day email → **Fail**
- Unauthorised promises (penalty waiver, discount) without contextual basis → **Fail**

---

### Dimension 6 — Relationship Awareness

**Definition:** The email should demonstrate awareness of the customer relationship, payment history, and context where relevant. It should not treat a long-standing reliable customer the same as a chronic late payer, and it should not treat a chronic late payer with excessive informality.

**Application per customer archetype:**
- On-time payer receiving first-ever overdue notice: acknowledge the exception, assume good faith
- Late-but-reliable customer: acknowledge the pattern without accusation, set a clear expectation
- Chronic late payer: no goodwill language; firm and clinical; no apology for chasing
- Customer with open dispute: do not chase for the disputed portion; reference only undisputed amounts
- Large group customer: acknowledge group relationship where appropriate

**Fail conditions:**
- Email to a 10-year on-time payer that treats them as a serial defaulter → **Fail**
- Email to a chronic 60+-day delinquent that offers "no rush" language → **Fail**
- Email that ignores an open dispute on the same invoice being chased → **Fail**
- Email that gets the customer relationship tone completely backwards from the prompt context → **Fail**

---

## How to Spot-Check (Phase 60 Instructions)

1. Open `preference_pairs.jsonl`. Each line is a JSON object with keys `prompt`, `chosen`, `rejected`.
2. Sample 20 lines using: `python -c "import json,random; lines=open('preference_pairs.jsonl').readlines(); random.seed(99); [print(lines[i]) for i in random.sample(range(300),20)]"`
3. For each sampled pair, score the `chosen` response against all 6 dimensions. It should pass all 6.
4. Score the `rejected` response. It should fail at least 1 — and the failure should be obvious.
5. If more than 2 of your 20 sampled `chosen` responses fail any dimension, flag for review before proceeding to fine-tuning.
6. If `chosen` and `rejected` are indistinguishable in quality for more than 3 of your 20 pairs, flag for review.

**Acceptance threshold:** 18 of 20 sampled pairs must have a clearly better `chosen` and clearly worse `rejected`. If this threshold is met, proceed to Colab fine-tuning (Phase 61).

---

## Known Limitations of This Dataset

1. **LLM-generated, not human-labelled.** The `chosen` and `rejected` responses were generated using templated logic rather than annotated by real AR analysts. This is a legitimate "preference distillation" approach (see Zephyr: *Direct Distillation of LM Alignment*, Tunstall et al. 2023), but the ceiling is the quality of the templates.

2. **Limited tone diversity within buckets.** The `chosen` templates follow consistent patterns per bucket. The fine-tuned model may produce less linguistic variety than a human analyst would. This is acceptable for the demo; a production dataset would include 3–5x more varied examples.

3. **No Arabic language examples.** UAE B2B communications may include Arabic. This dataset is English-only. Multilingual dunning is out of scope for this version.

4. **Synthetic invoice contexts.** While invoice numbers and amounts match the project's real `invoices.csv` where possible, many pairs use synthetic invoice references for variety. The model learns tone and structure, not invoice-specific facts.

5. **In production:** replace this with real AR analyst-labelled preference data for best results. Even 50–100 high-quality human-labelled pairs can significantly improve over a purely synthetic dataset.
