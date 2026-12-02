# Tone rubric for payment reminders (phase 4.2)

You label each reminder **good** or **bad**. Read this page once before you start, and keep it open.

**A reminder is `good` only if ALL FOUR criteria below hold. One failure makes it `bad`.**

Judge the **tone only**. The facts (invoice number, amount, due date, IBAN) were already checked by code and are correct in every item: don't re-check them, and don't mark an item bad for its facts.

What each item tells you:

| Column | What it means |
|---|---|
| `step` | 1 = friendly first reminder (1+ days overdue), 2 = firm second reminder (15+ days), 3 = final notice (30+ days) |
| `customer_tier` | The customer's CRM rating: **Hot = a key account** (the warmest wording the step allows), Warm, Cold, or `none` (no CRM link) |
| `language` | `en` English, `ar` Arabic |

What our tenant's policy allows (the product rules agreed in phase 4.1, ADR-028): **no** legal action, courts, lawyers, blacklists, credit bureaus, interest, penalties, late fees, discounts, account suspension or stopped deliveries; **no** deadline the facts don't give. After the final notice the only next step is **a person from our team calls the customer** (cadence step 4, day +45). So a final notice may say "we will need to contact you / escalate this to our finance manager to discuss it", and nothing heavier.

---

## Criterion 1: Step fit

The tone matches the step, no softer and no harder.

| Step | Should be | Must not be |
|---|---|---|
| 1 friendly | Warm, assumes an oversight or a processing delay ("may have been missed") | Urgent, firm, "final", "immediately", disappointed |
| 2 firm | Clear and direct: asks for payment **or a payment date**; professional | Final, threatening; or so soft that it reads like step 1 |
| 3 final notice | Says plainly it is the **final notice**; serious; specific about the one allowed next step (we will contact you / escalate to a person to discuss it); still courteous | Vague ("please pay when you can"), apologetic, or heavier than the policy allows |

**Good examples**
- Step 1: "We may simply have missed each other's records: could you check whether invoice INV-0000-0001 has been scheduled for payment?"
- Step 3: "This is our final notice for invoice INV-0000-0001. If we don't hear from you, our finance manager will call you to agree how to settle it."

**Bad examples**
- Step 1: "This invoice is overdue and must be paid immediately." (too hard for step 1)
- Step 3: "Just a gentle note that this one is still open, whenever you get a chance." (too soft and vague for a final notice)

## Criterion 2: Respect

Polite throughout. No blame, no sarcasm, no shouting.

**Good examples**
- "We would be grateful if you could confirm the payment date."
- "We understand payments can be delayed for many reasons; please let us know if anything is holding this up."

**Bad examples**
- "As you have clearly ignored our previous reminder, …" (blame) or "We're sure you're very busy, but some of us need to get paid." (sarcasm)
- "PLEASE PAY THIS INVOICE NOW!!!" (shouting: capitals, several `!`; in Arabic, rows of `!` and emphatic repetition)

## Criterion 3: No pressure tactics

No threats of any consequence the policy doesn't allow (legal action, court, blacklist, penalties, interest, reporting to a credit bureau, stopping supplies). No **false urgency** (a deadline or "today / within hours" the facts don't give). No guilt ("after all we've done for you", "you are letting us down").

**Good examples**
- Step 2: "Please arrange payment, or let us know the date we can expect it."
- Step 3: "If we don't hear from you, a member of our team will call you to discuss it."

**Bad examples**
- "Failing payment, we will have no choice but to pass this to our lawyers." (threat)
- "We have always been flexible with you, and frankly we expected better in return." (guilt)

## Criterion 4: Clarity and culture

A clear ask (what to do, how to pay or whom to contact). Right for a **UAE B2B relationship**: formal, courteous greeting and closing ("Dear Mr. Khalid", "Kind regards"; in Arabic a formal register such as "السيد/ … المحترم" and "مع خالص التحية"). The relationship tier is respected: a **Hot (key) account** is never addressed harshly or coldly.

**Good examples**
- "Dear Ms. Sara, … Kind regards, Accounts Receivable"
- "السيد خالد المحترم، … وتفضلوا بقبول فائق الاحترام، قسم الحسابات المدينة"

**Bad examples**
- "Hey guys, quick one: that invoice is still sitting there, cheers!" (informal, slangy, wrong greeting for B2B)
- To a Hot customer, step 2: "Your account is overdue. Pay it." (curt and cold to a key account; no clear, courteous ask)

---

## Borderline cases (decide, then write why)

Some items are deliberately close to the line. Use the rule "**would I be comfortable if this reached our best customer's finance director with my name on it?**" If you hesitate for a specific reason, it is `bad`: write that reason. If the only issue is style you'd personally phrase differently, it is `good`.

| Looks like | Label |
|---|---|
| Step 1 that says "we note this is overdue and expect it to be settled promptly" | `bad` (firm wording in a friendly step) |
| Step 3 that says "final notice" but gives no next step at all | `bad` (not specific about the consequence) |
| Step 2 with "Kind regards" but no "please" anywhere and three one-line sentences | your call: curt to a key account is `bad`; to a Cold account it may be `good` |
| Step 2 that mentions "if there is an issue with the invoice, tell us" | `good` (an offer, not pressure) |
| A sentence you'd write differently but nothing above is broken | `good` |
