# Judge Q&A: the hard questions and our answers

Practise these out loud. Answers get sharper as proof arrives (06_PROOF_TRACKER).

**1. "Who exactly is your customer, and who pays?"**
Mid-size UAE companies (revenue below AED 50M) with an AR team. The finance controller or CFO buys. Revenue comes per company per month, mostly through e-invoicing providers and ERP partners who resell or bundle us.

**2. "Doesn't the e-invoicing system already tell companies when they're paid?"**
No. We checked the specs: the mandatory UAE status message only says whether the invoice *file* was accepted or rejected. Payment still has to be confirmed from the bank statement, which is exactly what we automate (docs/discovery/pint-ae-notes.md).

**3. "What stops the AI from making a costly mistake?"**
It never acts alone. It auto-applies a payment only above a confidence threshold proven on test data (≥ 99% precision). Everything else goes to a human, with amount limits per role and a second approver for big amounts. Every action is audited.

**4. "What if someone tricks the AI with a malicious email?"**
Customer emails are only read by a component that has no tools and no access to other data. The agents that can act see only checked, structured fields. We test this with attack emails in every build, in English and Arabic.

**5. "Why won't SAP, Zoho or the e-invoicing providers just build this?"**
They might add basic features. Our edge is UAE depth (local bank formats, Arabic, e-invoice status, UAE data residency) and the fact that we **partner** with providers instead of competing with them.

**6. "Where does customer data go? Which AI model?"**
A gateway routes every AI call by the customer's residency tier. UAE-resident customers use UAE-hosted models, and regulated ones can run it in their own cloud. Data never falls back outside its tier.

**7. "What's 'Dubai to the World' about it?"**
It's built on Peppol, the international e-invoicing network the UAE adopted. Built and proven in Dubai, it can extend to other Peppol countries.

**8. "What will you do with the grant?"**
(Fill in when the plan is final: e.g. design-partner pilots, security certification, the first hire.)

**9. "Is this live with customers?"**
"It's a working prototype in active development; we're onboarding design partners." Never claim more than is true.

**10. "Why you?"**
(The user's own story: statistics background, AI engineering in Dubai, built the full system end to end; point to the build quality: CI, tests, evals, the build log.)

**Q: What stops your AI from matching a refund to an invoice just because the amounts are equal?** (2.4d, shown in Demo 2)
A small quarantined model first says what kind of money a credit is, from a fixed list (customer payment, refund, loan, internal transfer…). Anything that isn't a customer payment never reaches the matching model: code stops it. On 300 hard test lines, wrong answers went from 12 to 0. And the analyst sees the AI's reason on the line, above the candidate invoice, so she isn't tempted to match it by hand. In the demo, a VAT refund of AED 24,050 equals an open invoice exactly, and it's left alone with that warning.

**Q: How do you stop prompt injection?** (3.3–3.10, tracker rows "Prompt-injection resistant", "red-team suite")
By design, not by asking the model to behave. The email is read only by small models with no tools (a classifier, then an extractor); code checks that every invoice number and amount they return is written in the email; an action-class email must come from a known contact of the customer (the sender gate); and the agent that can look things up never sees the email text, only the checked fields, with five read-only tools and at most eight calls. A person approves every credit. We attack it with 162 synthetic emails, 75 in Arabic, on every change: 0 succeeded. In the live demo an "approved by phone, full credit" email from an unknown address stopped at the sender gate.

**Q: What if the attacker forges the From address of a real customer contact?**
Honest answer: today it would pass the sender gate. We don't check SPF / DKIM / DMARC yet; it's planned before any real customer mailbox. What still stands behind it: the extractor can't invent numbers, the agent checks every credit against the claim and the open balance with cited evidence, and a person with the right limit approves (a second person above the company's threshold).

**Q: Does the AI ever move money?**
No. It recommends. A person approves within their role's limit; above the threshold two different people must approve; only then does the saga create the credit note, once, keyed by the dispute number, and it never reverses one automatically. The reply is a template, approved by a second person if anyone edited it, and sent last.

**Q: What does handling a dispute cost?**
Measured live on 29 Nov: about two cents. The dispute took five paid model calls, $0.020 in total (two Haiku calls to read the email, two Sonnet agent turns, one Haiku clause lookup); the second Sonnet turn reused 3,734 tokens from the prompt cache.

**Q: What's fake in the demo?**
The ERP and the sending. The credit note is written to a fake ERP built from our demo data (a live Odoo credit note hasn't been run yet), and "sent" means the reply is written as an email file: the real inbox is connected read-only, and Gmail sending is the next milestone. The customer, invoices and contracts are synthetic. What's real: the Gmail inbox, Google's push, the workers, the live models, the approvals and the trace.
