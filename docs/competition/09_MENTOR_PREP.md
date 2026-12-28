# Mentor session prep: 28 Dec 2026, 9:00 GST (30 min, Google Meet)

> **Outcome (28 Dec):** the user joined 8:55–9:10 GST; the mentor did not join. Not rebooked: mentoring is not scored (guide p.3 weights; p.12 lists it as an optional resource). The intro, the plan questions and the answers below are reused for the deck, the pitch video and customer conversations.

**Mentor:** Moeen Ahmad, Pay10 UAE (payments). His listed strengths: go-to-market, legal & compliance, revenue model, pitching, AI agents, cloud cost.
**Their rule (confirmation e-mail):** stick to the questions sent on the booking form. Be punctual. The Meet link is in the confirmation e-mail and the calendar (not in this public repo).
**One goal:** a sharper business case and pitch, and if possible a path to a first pilot.
**Only claim ✅ rows of `06_PROOF_TRACKER.md`.** Never say "we're onboarding design partners" (05_JUDGE_QA line 30 suggests it; it is not true yet: no pilot, no design partner).

## 1. The 60-second intro (say it, don't read it)

> "I'm Sahad, an AI engineer in Dubai. In UAE companies, the accounts-receivable team still matches bank payments to invoices by hand, handles customer disputes by e-mail and chases late payers one by one. E-invoicing, coming from 2027, tells you an invoice was delivered, not that it was paid.
> Cashflow Copilot is a set of AI agents for that team. They match payments to invoices, investigate a dispute by reading the customer's contract and citing the exact clause, and draft payment reminders. A person approves every action before money moves or an e-mail goes out.
> It's built and running on AWS. Last week a brand-new test company onboarded itself: it connected its own Odoo books and its own Gmail. A real dispute e-mail became a credit note in Odoo and an approved reply, and Claude answered questions about its receivables. All on synthetic data: I don't have a pilot customer yet, and that's what I'd like your advice on."

(~150 words, ≈ 60 s. Rehearse on 27 Dec with a timer.)

## 2. The five questions: our current answer, the follow-up, what to listen for

Give our current answer in one sentence, so he corrects it instead of starting from zero.

| # | Question (as sent) | Our current answer (1 sentence) | Follow-up (only if time) | Listen for |
|---|---|---|---|---|
| 1 | **Buyer:** who signs for AR automation in a UAE mid-market company, and what makes them say yes? | We think the finance controller or CFO of a company below AED 50M revenue (05_JUDGE_QA). | "What number would they need to see: days of cash collected sooner, hours saved, or fewer errors?" | The title, the budget owner, the one metric |
| 2 | **Channel:** ASPs and ERP partners, or direct / banks / payment providers? | Partners who already have the customers: e-invoicing providers (ASPs) and ERP partners (03_PITCH_DECK_OUTLINE row 8). | "Would a payment provider like Pay10 bundle something like this for its merchants?" | Which channel he'd try first, and why |
| 3 | **Pilot:** the fastest honest way to one design partner in 4–8 weeks? | Free pilot in the customer's own cloud, read-only first (bank files + ERP), a person approves everything. | "Who should I talk to first? Could you introduce one?" | A name, a type of company, an offer that works |
| 4 | **Trust and compliance:** what will a UAE finance team ask first? | Data stays in their own UAE cloud; no automatic money action; every step in a tamper-evident audit log. | "Is UAE PDPL, or any Central Bank rule, a blocker for reading bank statements?" | The first objection, and any certification they'll ask for |
| 5 | **Pitch:** demo, business case or technical depth? | We plan a 2-min demo of one live flow, then the business case. | "How do I present 'no pilot yet' without losing points?" | What judges reward, what to cut |

## 3. "Show me" (only if he asks)

The cloud is off (it costs ≈ $0.40/hour; `up` takes ≈ 1 h). Keep 4–5 screenshots from the 21–22 Dec live session ready to share on Meet, with every real e-mail address blurred:
1. The new company's empty dashboard + getting-started checklist.
2. Settings → Connections: "Connected" to its own Odoo.
3. The dispute page: the agent's recommendation citing MSA §7.3.
4. Odoo: the credit note RINV/2026/00001.
5. Claude.ai answering "what does Al Noor owe?" naming the company.

A live app on that morning = an `up` run (≈ $2–3 for a few hours): the user decides on 27 Dec (money).

## 4. Notes during the call (fill in live)

| # | His answer (short) | What we change (deck slide / demo / plan) |
|---|---|---|
| 1 | | |
| 2 | | |
| 3 | | |
| 4 | | |
| 5 | | |
| Who to talk to next | | |

## 5. After the call (same day)

- Put the answers into `03_PITCH_DECK_OUTLINE.md`, `05_JUDGE_QA.md` and `02_WINNING_STRATEGY.md`; anything he says that we can't prove stays out of the deck.
- A thank-you message (2 lines) with one concrete next step if he offered an introduction.
- Save the session in `docs/learn/DOUBTS.md` (questions + answers) and `progress.md`.
