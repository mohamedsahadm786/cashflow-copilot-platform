# Lesson 03: The product story. You build it, they buy it, then what?

> **Illustrative story (written before the corpus existed, Oct-Nov 2026).** Names and amounts here are made up for teaching: the tenant "Zayan" became **Rimalcrest** (phase 0.4), and "Al Noor pays AED 78,500" is **not** real demo data (in the corpus, `statement_2026-11-04.mt940` line 4 "Payment AED 78500" has no payer and pays nothing: `evals/cash/golden.json`). For values that match the real corpus and code, see `docs/learn/pass/` (running example: Demo 2, AED 24,085 → INV-2026-0076, Al Noor Medical Supplies).

> **Goal of this lesson:** see the whole life of the product as one story, from the first meeting with a customer, through the sale, the setup and the daily use, to renewal.
> Along the way you'll learn the **pitch**, the **price**, the **competitors**, and **where each of your target jobs (FDE, AI, cloud, data) shows up**.
>
> Characters (all made up):
> - **You (Sahad)**: the builder and founder of Cashflow Copilot
> - **Rashid**: CFO of Zayan Distribution (the buyer)
> - **Omar**: Finance Controller at Zayan (approves big decisions)
> - **Priya**: AR analyst at Zayan (the daily user)
> - **Lina**: IT manager at Zayan (worries about security)
> - **Faisal**: runs "TrustLink", a small UAE e-invoicing ASP (a possible partner)

---

## Chapter 1: Before you meet anyone, you build the product

You have built Cashflow Copilot (that's what `docs/BUILD_PLAN.md` is for). It can:
1. **Read** invoices from the ERP (Odoo now, SAP/Dynamics later).
2. **Read** bank statements (MT940, camt.053, CSV).
3. **Read** the AR mailbox, safely.
4. **Read** e-invoice status (accepted/rejected) from the ASP.
5. **Think, with AI agents:** match payments, investigate disputes, draft reminders.
6. **Show** everything to Priya in a web app with **Approve / Reject** buttons.
7. **Write back** the results to the ERP and send approved emails.

You also have:
- a 3-minute demo video,
- **numbers** (for example: "auto-matches 72% of bank lines with 99.5% precision on our test set"),
- and a short write-up.

Numbers are what make people believe you.

---

## Chapter 2: You meet Rashid (finding customers)

You go to a Dubai finance or tech meetup, or you message CFOs on LinkedIn. You meet Rashid.

**You don't pitch first. You ask questions.** This is called **discovery**. It's the #1 skill FDE interviews test.

Questions you ask Rashid:
- "How many invoices do you send per month?" → *"About 1,500."*
- "What's your DSO right now?" → *"Around 85 days. The board is unhappy."*
- "How does your team match bank payments today?" → *"Excel and a lot of patience."*
- "Which ERP and bank do you use?" → *"Odoo, Emirates NBD, Microsoft 365 email."*
- "Have you picked your e-invoicing provider yet?" → *"We're talking to TrustLink. Deadline is March."*
- "What would a good result look like in 3 months?" → *"DSO under 70, and my team not drowning."*

Now you **know** his pain, in his words. Only then do you pitch.

> 🎯 **FDE skill:** turning a vague complaint ("my team is drowning") into concrete, measurable problems.

---

## Chapter 3: The pitch

There are three versions for three listeners. Learn them by heart later.

### The 10-second pitch (anyone)
> "Cashflow Copilot helps UAE companies get paid faster. It reads your bank, your inbox and your e-invoices, matches payments and drafts reminders, and your team just approves."

### The 1-minute pitch (to Rashid, the CFO)
> "Your team spends hours matching bank payments and chasing invoices by hand, and your DSO is 85 days.
> From July, all your invoices go through e-invoicing anyway. That makes them clean data. But nobody turns that data into collected cash.
> Cashflow Copilot connects to Odoo, your bank files and your AR mailbox. AI matches payments, flags disputes with the exact contract clause, and drafts reminders in English or Arabic. Your team approves with one click. Nothing moves without a human.
> We can run it inside your own Azure account in the UAE, so your data never leaves the country.
> Let's run a 30-day pilot on last quarter's data and measure the time saved."

### The partner pitch (to Faisal, who runs an ASP)
> "You're signing up hundreds of mid-size companies for e-invoicing before the deadline. After go-live, they'll ask you: 'great, now how do I get paid faster?'
> Bundle Cashflow Copilot with your e-invoicing service. Your customers get collections and cash matching built on the same invoice data, and you earn a share of every subscription."

### Why the CFO cares: the money math (an illustrative example)
Say Zayan's sales are **AED 40 million per year** and its DSO is **85 days**.
- Money stuck in receivables ≈ 40,000,000 × 85 ÷ 365 ≈ **AED 9.3 million**
- If DSO drops by **10 days**, cash freed ≈ 40,000,000 × 10 ÷ 365 ≈ **AED 1.1 million**
- If Zayan borrows at 8%/year, that saves ≈ **AED 88,000 per year in interest alone**
- Plus Priya and her colleague each save ~2 hours a day.

So if the software costs much less than that, **it pays for itself**. That's the whole sales logic.
(These numbers are an example to show the method. Real numbers come from real pilots.)

---

## Chapter 4: The pilot (proof before money)

Rashid says: *"Interesting. Prove it."*

You run a **pilot** (also called a proof of value):
- Zayan gives you **last quarter's data**, anonymised: invoices exported from Odoo, 3 months of bank files, a copy of AR emails.
- You load it into a private test copy of Cashflow Copilot.
- You measure:
  - "Of 4,200 bank lines, we auto-matched 3,050 (73%), with 3 mistakes. All 3 would have been caught by the approval step."
  - "We found 41 disputes; 38 were correctly classified."
  - "Reminder drafts: Priya rated 85% as 'send as is'."
- You write a 2-page **pilot report** with these numbers.

**Lina (IT) asks hard questions:**
- "Where is our data stored?" → *"In the UAE. Or inside your own Azure account, if you prefer."*
- "Who can see it?" → *"Only your users. Each company's data is isolated in the database itself."*
- "Can the AI send emails by itself?" → *"No. Every send needs an approval, and only to known contacts."*
- "Do you have audit logs?" → *"Yes. Every action, who approved it and when, in a tamper-evident log."*

> 🎯 **This is why the "boring" engineering matters:** security, isolation, audit logs and data in the UAE. Without them, Lina says no and the sale dies.

---

## Chapter 5: The sale

Rashid signs. A typical simple deal could look like this (prices are a **hypothesis to test**, not facts):
- **Subscription:** a monthly fee per company entity, based on invoice volume. Example: AED 4,000–8,000/month for a mid-size company.
- **Setup fee:** a one-time fee for connecting their systems.
- **Contract:** 12 months, with data-protection terms.

If the sale came through Faisal's ASP, Faisal gets a percentage.

---

## Chapter 6: Onboarding (setting it up). The FDE chapter

Now the real work begins. This is **exactly** what a Forward Deployed Engineer does.

**Step 1: Where will it run? Two options:**
| Option | What it means | When |
|---|---|---|
| **Shared SaaS** | Zayan logs into our cloud app, like Gmail. Many companies share the system; each company's data is kept apart | Normal mid-size customers |
| **Dedicated in their cloud** ("bring your own cloud") | We install a private copy **inside Zayan's own Azure account in the UAE**, using our Terraform + Kubernetes package | Banks, government, or very cautious IT managers like Lina |

> 🎯 **Cloud engineering skill:** being able to install the same product into any AWS or Azure account, automatically and identically. That's why Terraform, Kubernetes and Helm are in our plan. They aren't decoration.

**Step 2: Connect their systems (in a setup screen):**
1. **Odoo:** enter the Odoo address + an API key → we pull customers and invoices.
2. **Bank:** connect the SFTP folder, or Priya uploads files.
3. **Mailbox:** Microsoft 365 "allow access" screen for `ar@zayan.ae`.
4. **E-invoicing:** connect to TrustLink (the ASP) to receive accepted/rejected messages.
5. **Rules:** auto-match threshold, reminder schedule, languages.
6. **People and limits:** Priya = analyst (can approve payment matches up to AED 25,000), Omar = controller (up to AED 250,000), Rashid = viewer. Credit notes have stricter limits (analyst AED 5,000, controller AED 50,000), because they give money away. See lesson 05c.

**Step 3: Things go wrong (they always do):**
- Zayan's bank puts the invoice number in a **strange place** in the MT940 file → you add a parsing rule.
- Their Odoo has a **custom field** for the branch → you map it.
- Some customers pay **5 invoices in one transfer** → you tune the matching.

> 🎯 **FDE skill:** handling messy real data and writing down what broke and how you fixed it. That write-up becomes your **case study**, the single most powerful thing in an FDE interview.

---

## Chapter 7: Day 1 with Cashflow Copilot (Priya's new day)

**8:00** — The bank file arrived overnight. The software already:
- matched 31 of 40 payments automatically (each one is logged),
- put 9 unclear ones in Priya's **review queue**, each with a suggestion: *"AED 78,500 'PAYMENT' → likely Al Noor Medical, invoices 0061 + 0063 (confidence 0.82). Reason: amount matches the sum; Al Noor emailed a remittance yesterday."*
- Priya clicks **Approve** on 8, fixes 1. **Time: 15 minutes** instead of 2 hours. (The AED 78,500 one is above her limit, so after her approval it also goes to Omar. Lesson 05c traces this.)

**8:20** — **Disputes queue:**
> *"TechMart claims 12 damaged laptops on INV-2026-0045. Contract §7.3: damage must be reported within 7 days of delivery. Delivery was 18 days ago, so the claim is late. TechMart has had 5 past disputes, 4 resolved with partial credit. Suggestion: offer 50% goodwill credit (AED 14,286). Needs controller approval."*

Priya agrees and sends it to Omar. Omar approves on his phone. A credit note is created in Odoo automatically.

**8:35** — **Reminders queue:** 14 drafts with the right tone, 3 of them in Arabic for customers who prefer it. Priya edits one and approves the rest. They're sent from `ar@zayan.ae`.

**9:00** — Done. Priya now has time to **call** the two risky customers. That actually brings money in.

**Meanwhile, automatically:** an e-invoice to Gulf Stars was **rejected** by their ASP ("wrong VAT number"). The software opens a task immediately, before the invoice even starts aging.

> 🎯 **AI engineering skill:** the matching, the dispute investigation and the drafts are AI agents. But they are **measured** (evals), **safe** (can't be tricked by emails), and **controlled** (human approval). That combination is what senior AI engineers are paid for.

---

## Chapter 8: Month 1 to month 3 (running it)

- **Dashboard:** Rashid sees DSO, overdue amounts and the trend every morning.
- **Monitoring (your side):** you watch for problems: the bank file didn't arrive, the AI provider is slow, a customer's reminders are failing. Alerts tell you before Zayan notices.
- **A real incident:** the bank changes its file format overnight. Matching drops. Your alert fires, you fix the parser the same day, and you write a short **incident note** (what happened, impact, fix, how to prevent it).
- **Results at month 3 (example):** DSO from 85 → 72 days. Priya's matching time from 2.5 hours/day → 25 minutes.

> 🎯 **Cloud / SRE skill:** monitoring, alerts, incident response.
> 🎯 **Data skill:** the dashboard and forecasts come from the data pipeline.

---

## Chapter 9: Renewal and growth

- At month 12, Rashid renews because the numbers are good.
- Rashid tells another CFO about it. **Referrals are how B2B sales spread in the UAE.**
- Faisal's ASP bundles you for its 200 customers. **That's the channel: one partner, many customers.**
- You publish the case study (with Zayan's permission): *"How Zayan cut DSO by 13 days."*

---

## Who are we competing with? (honest view)

| Competitor type | Examples | Why a customer might still pick us |
|---|---|---|
| Big global AR software | HighRadius, Esker, Upflow, Chaser | Research found no UAE presence. Expensive. Not built for UAE bank formats, Arabic or e-invoicing |
| The ERP's own features | SAP, Zoho, Odoo add-ons | Basic reminders only. Not AI dispute handling or messy-bank matching |
| UAE fintechs | Alaan, Wio Business, Comfi | They focus on spending, banking or financing. **They could add AR later.** That's our biggest risk |
| Doing nothing (Excel + Priya) | — | The most common "competitor". Beaten with the money math in Chapter 3 |

## Honest risks (say these out loud in interviews; it shows maturity)
1. **Big platforms might add this as a feature.** Our answer: be deeply UAE-specific (bank formats, Arabic, data in the UAE) and sell through ASP partners.
2. **B2B sales are slow** (4–9 months). Our answer: pilots on past data, and ASP partners.
3. **Unconfirmed assumption:** that e-invoicing has no "paid" status. We check the official spec first (phase 0.3).

---

## Where your three goals live in this story

| Your goal | Where it happens in the story |
|---|---|
| **1. Learn senior skills** | Building it (Ch 1), installing into their cloud (Ch 6), monitoring and incidents (Ch 8) |
| **2. Get hired** | FDE: discovery, pilot, onboarding, case study (Ch 2, 4, 6, 9). AI: agents with evals and safety (Ch 7). Cloud: bring-your-own-cloud, monitoring (Ch 6, 8). Data: dashboard, forecasting (Ch 8) |
| **3. Sell it** | Pitch, pilot, sale, partner channel (Ch 3, 4, 5, 9) |

**One project, one story, three goals.** When an interviewer asks "tell me about your project", you tell **this story**, with your real numbers.

---

## Words you learned

| Word | Simple meaning |
|---|---|
| Discovery | Asking a customer questions to understand their real pain before pitching |
| Pitch | A short, clear explanation of why they should buy |
| Pilot / proof of value | A short trial on real (or past) data to prove the result |
| SaaS | Software as a Service: you use it online, like Gmail. Many customers share it |
| Multi-tenant | Many customer companies in one system, each one's data kept separate |
| Bring your own cloud (BYOC) | Installing a private copy inside the customer's own cloud account |
| Onboarding | Setting up a new customer: connecting systems, users and rules |
| Review queue | The list of things waiting for a human to approve |
| Audit log | A permanent record of who did what and when |
| Incident note | A short write-up after something breaks: what, impact, fix, prevention |
| Case study | The story of a customer's results, used to sell and to interview |
| Channel partner | Another company that sells your product to its own customers (e.g. an ASP) |
| Renewal | The customer signing up again for another year |

---

## Check yourself

1. Why do you ask Rashid questions before pitching? Name three questions you'd ask.
2. Say the 10-second pitch in your own words.
3. Using the money math: why would a CFO pay for this software?
4. What is a pilot, and why does it come before the sale?
5. Lina asks "can the AI send emails by itself?" What do you answer, and why does it matter?
6. What's the difference between shared SaaS and installing inside the customer's own cloud? Who needs the second one?
7. Name two things that might go wrong during onboarding, and why writing them down helps your career.
8. Who are our competitors, and what's our honest biggest risk?
9. In this story, where does the FDE do their work? Where does the AI engineer? The cloud engineer?

---

## What comes next

**Part 1 and Part 2 are done: you now know WHAT we build and WHY.**

Before Part 3 (how software is built), bring your doubts. Anything in lessons 01–03 that felt unclear, even a single word. Lesson 04 will be written around your doubts.
