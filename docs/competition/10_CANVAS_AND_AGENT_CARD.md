# Portal answers: the AI Agent Business Canvas (48) + the AI Agent Card (13)

> Paste-ready answers for the submission portal. **Rules:** every number is ✅ in [06_PROOF_TRACKER.md](06_PROOF_TRACKER.md) with its sample size; **(estimate)** marks anything not measured; test data is synthetic and says so. Written 31 Dec 2026. If the portal's fields differ from the guide, the portal wins: adapt the text, never the facts.
>
> **The one line:** E-invoicing tells a company its invoice was delivered. Cashflow Copilot's AI agents do the work that gets it paid, and a person approves every action.

---

## Part 1. The Business Canvas

### 1. Problem
| Question | Answer |
|---|---|
| What specific problem does your agent solve? | After an invoice is sent, the accounts-receivable (AR) team still does three jobs by hand: matching bank payments to invoices, answering customer disputes, and chasing late payers. |
| Who experiences it, and how often? | AR analysts and finance controllers in UAE mid-size companies, every working day. |
| What does this problem cost in time or money? | 58% of UAE B2B credit sales were paid late in 2025 (Atradius). Middle East companies wait about 81 days to be paid (PwC working-capital study). We have not measured hours per team yet: that is the first number of our pilot. |
| What evidence confirms the problem exists? | Those two published studies, and the 2027 UAE e-invoicing rules: the network confirms that an invoice was delivered or rejected, never that it was paid (Peppol status layers, our note `docs/discovery/pint-ae-notes.md`). No customer interviews yet (stated openly in section 6). |

### 2. Market Opportunity
| Question | Answer |
|---|---|
| How large is the addressable market? | About 13,000 medium-sized companies in the UAE (Ministry of Economy, 2022) inside about 573,000 VAT-registered businesses (Federal Tax Authority, Feb 2026). |
| What evidence shows demand? | E-invoicing becomes mandatory: companies with revenue of AED 50M or more go live on 1 Jan 2027, all others on 1 Jul 2027. Every company is choosing a provider now, and none of those providers collects the money. Global AR-automation spend is about USD 3.8–4.8B in 2026 (analyst estimates). |
| TAM, SAM, SOM (estimates) | **TAM:** global AR automation, about USD 4B a year (analyst estimates, 2026). **SAM:** 13,000 UAE medium-sized companies × AED 34,800 a year ≈ AED 450M (estimate, our price). **SOM:** 130 companies (1%) in three years ≈ AED 4.5M a year (estimate). |
| Which segment first? | UAE trading and distribution companies with revenue of AED 20–250M, a finance team of 2–10 people, on Odoo first (built), then SAP Business One and Dynamics 365 Business Central (planned). |

### 3. Solution
| Question | Answer |
|---|---|
| What task does the agent complete end to end? | Three, one agent each. **Cash application:** bank file in → payments matched to invoices → posted to the ERP. **Disputes:** customer e-mail in → investigation with the contract → credit note in the ERP and a reply. **Collections:** overdue invoice → reminder drafted, approved, sent. |
| Why an agent instead of an app or chatbot? | Each case needs different steps. The dispute agent chooses which of its 5 read-only tools to call (the invoice, the contract clause, similar past cases, the e-invoice status, the customer's exposure), then picks one of five actions and cites its evidence. A fixed form cannot do that; a chatbot cannot act. |
| What triggers it and what result does it deliver? | Triggers: a bank file arrives, a customer e-mail arrives, an invoice becomes overdue. Results: a paid invoice in the ERP, a credit note plus a sent reply, a sent reminder. Each one after a person approved it. |
| What is already working? | All three flows, live on AWS with a real ERP (Odoo 19), a real CRM (Salesforce) and real Gmail, on synthetic data (17–22 Dec 2026). A new company set itself up from the web app and ran a dispute end to end: e-mail → agent cited contract clause §7.3 → controller approved → credit note in Odoo → reply received. |

### 4. Current Solutions
| Question | Answer |
|---|---|
| How do users solve this today? | By hand: the bank statement next to the ERP, a shared mailbox, spreadsheets for follow-ups. |
| What tools or workarounds exist? | ERP reconciliation screens that need an exact reference; e-mail templates; global AR tools (Chaser, Upflow, Kolleno, HighRadius). |
| Where do they fall short? | ERP matching fails on messy bank references. We found no global AR vendor with a UAE presence, UAE bank formats or UAE e-invoice status (our research, Nov 2026). None of the manual routes checks the contract before answering a dispute. |
| What would make users switch? | Their e-invoicing go-live in 2027: the invoice data becomes structured, and the money still has to be collected. Plus: nothing is sent or paid without their approval, and the data can stay in their own UAE cloud. |

### 5. Target Audience
| Question | Answer |
|---|---|
| Who benefits directly? | AR analysts (less matching and typing) and controllers (decisions arrive with the evidence attached). |
| Who uses it, and who pays? | Analysts and controllers use it. The CFO or finance controller pays (our assumption, not yet confirmed by interviews). |
| Which industries? | Wholesale, trading and distribution in the UAE: many invoices on credit terms. |
| How will you reach your first users? | Through e-invoicing providers (about 70–80 accredited in the UAE) and ERP partners, who already serve these companies; and direct talks with finance controllers for the first pilot. |

### 6. Ideal Customer Persona
| Question | Answer |
|---|---|
| Ideal user and daily tasks | "Priya" (our demo persona, not a real person), AR analyst at a distributor: each morning she matches yesterday's bank lines, answers customer e-mails, and chases overdue invoices. Her controller "Omar" approves credits and large payments. |
| Frustrations | Bank lines that say only "PAYMENT"; disputes that need the contract; reminders written one by one; no time left for the customers who really will not pay. |
| How often would they use it? | Daily: the review queue replaces the morning matching. |
| What proof from real users? | **None yet.** All testing so far is ours, on synthetic data, including a full run as a brand-new customer (22 Dec) that found 4 real gaps, all fixed. Interviews with finance controllers and one pilot are the first milestone. |

### 7. Key Differentiators
| Question | Answer |
|---|---|
| What makes it hard to replace? | It is built on the UAE e-invoicing standard (Peppol PINT AE), reads UAE bank formats (MT940, camt.053, bank CSV), works in Arabic and English, and can run inside the customer's own UAE cloud. |
| What unique capability helps? | Safety built for money: e-mail text never reaches an agent that can act, every AI output is checked by code, and a person approves within role limits. 162 attack e-mails (75 in Arabic): 0 succeeded. |
| How is it better than alternatives? | It answers a dispute with the exact contract clause, creates the credit note in the ERP, and stops reminders by itself when there is a dispute, a rejected e-invoice or a large open deal in the CRM. |
| How will you show measurable value? | In a pilot: hours per week on matching, days to resolve a dispute, and days to get paid, before and after. Today we report only what we measured on test data. |

### 8. Competitors
| Question | Answer |
|---|---|
| Direct and indirect competitors | Direct: Chaser, Upflow, Kolleno (AR automation), HighRadius (enterprise). Indirect: ERP built-in reconciliation (SAP, Zoho, Odoo); spreadsheets. |
| Strengths and limits | They are mature, with many integrations and customers. Limits for our segment: no UAE presence found, no UAE e-invoice status, no data-in-your-own-cloud option, and reminders are their core, not disputes with contract evidence. |
| Features, costs, outcomes | Chaser lists USD 259–1,169 a month; Kolleno and Upflow are quoted at about USD 400–1,245 a month (third-party listings, Dec 2026). Ours: AED 2,900 a month (estimate), with cash application, disputes and collections in one product. |
| Sustainable edge | UAE depth (formats, Arabic, e-invoice status, residency) and a partner channel: we add to the e-invoicing providers' offer instead of competing with them. |

### 9. Go-to-Market Plan
| Question | Answer |
|---|---|
| How will you acquire first customers? | One design partner on a free pilot (read-only first: bank files and ERP, then approvals), found through direct talks with finance controllers. |
| Channels and partnerships | E-invoicing providers and ERP partners resell or bundle us: "you deliver the invoice; we turn it into cash." |
| 6–12 month plan | By Mar 2027: 10 controller interviews, 1 pilot. By Jul 2027 (the mid-market e-invoicing go-live): 1 partner signed, 3 paying companies. By Dec 2027: 10 paying companies. |
| How will you measure adoption and retention? | Weekly active approvers, share of payments matched without typing, disputes resolved in the product, renewals. |

### 10. Commercial Model
| Question | Answer |
|---|---|
| Who pays, for what unit, at what price? | The company, per month: AED 2,900 including 1,000 invoices, then AED 1 per extra invoice **(estimate, to be tested with customers)**. Installed in the customer's own cloud: an annual licence, quoted. Partners keep a margin. |
| What does one completed task cost, including retries? | Measured model cost: a dispute investigated USD 0.015 (mean of 28 test cases) and USD 0.020 live; a reminder drafted USD 0.004 (36 cases); an AI match for a hard payment USD 0.003 (10 cases); a rule match USD 0. Hosting per company is not measured yet. |
| How do volume and usage affect margin? | Rules handle the easy payments at no model cost, so model spend grows only with the hard cases. A daily spend cap per company stops runaway cost (tested: 20 calls against a USD 5 budget → exactly 5 pass). |
| How will you fund or sustain it? | The founder funds the prototype himself. The prize would fund the first pilots, the UAE company, a security assessment and a first hire. |

### 11. Operational & Agent Model
| Question | Answer |
|---|---|
| Models, tools, data | Claude Haiku 5.5 (reading and sorting e-mails) and Claude Sonnet 5.5 (investigating, drafting), through our own gateway; a local embedding model (bge-m3) for search. Data: the company's ERP invoices and contacts, bank files, AR mailbox, uploaded contracts and policies, CRM deals. |
| Workflow and approval points | E-mail → sorter (no tools) → known-sender check → fact reader (no tools) → code checks each fact is in the e-mail → agent with read-only tools → recommendation → **a person approves** → the ERP is updated → the reply is **approved by a second person** → sent. |
| How are data and access protected? | Each company's rows are isolated by the database itself (row-level security, 13 tests); sign-in with short tokens and limits; staff accounts need an authenticator code; secrets encrypted with a cloud key service; a tamper-evident audit log of every approval. |
| Tests, failures, retests | A test suite for every AI part runs on every code change; a drop blocks the change. Disputes: 27 of 28 correct actions, citations 100% valid. Reminders: facts exact 36 of 36. Attacks: 0 of 162. Example failure: an attack fooled the e-mail sorter once; nothing happened, and we added the known-sender check and re-ran all 162. |

### 12. Key Partners & Scale
| Question | Answer |
|---|---|
| Essential partners | E-invoicing providers and ERP partners (distribution); the customer's ERP (Odoo today); Google (Gmail); model providers through the gateway. |
| Dependencies and risks | Gmail for real customers needs Google's verification and a yearly security assessment (not done); no live e-invoicing provider connection yet (tested against our own mock provider); ERP vendors may add basic AR features; a solo founder. |
| Handling more users | It runs on Kubernetes on AWS, created from code; background work runs on a durable workflow engine that survives crashes (tested: a worker killed mid-approval, no step repeated). |
| Resources and milestones next | A finance-domain advisor and a first pilot; connectors for SAP Business One, Dynamics and Outlook; a UAE company for the licence. |

---

## Part 2. The AI Agent Card

**1. Defined task.** Do the first pass on accounts receivable for a UAE mid-size company: match bank payments to invoices, investigate customer disputes against the contract, and draft payment reminders. A person approves every action.

**2. Trigger.** (a) A bank statement is uploaded or dropped in the company's folder. (b) A customer e-mail arrives in the AR mailbox (Gmail pushes it to us in seconds). (c) An invoice passes its due date (a daily check).

**3. Workflow (the dispute flow).**
1. The e-mail is stored; a model with no tools sorts it (dispute, payment promise, spam…).
2. Code checks the sender is a known contact from the ERP. If not, it stops for a person.
3. A second model with no tools reads the facts (invoice number, amount, claim).
4. Code checks every fact is really written in the e-mail.
5. The agent investigates with read-only tools: the invoice, the contract clause, similar past cases.
6. It recommends one action with its evidence: full credit, partial credit, reject, ask for evidence, or escalate.
7. A person approves, changes or rejects, within their amount limit.
8. The credit note is created once in the ERP; the reply is approved by a second person and sent.

**4. Tools and integrations.** Claude Haiku 5.5 and Sonnet 5.5; bge-m3 embeddings; Odoo 19 (read and write); Salesforce (read); Gmail (read and send); bank files MT940, camt.053, CSV; UAE e-invoice format PINT AE; a connector so Claude can answer questions from the ledger (read-only).

**5. Data sources.** ERP invoices, customers and contacts; bank statements; the AR mailbox; the company's uploaded contracts and policies; past disputes; CRM deals; e-invoice status.

**6. Shape.** Three agents and two readers.
- E-mail sorter (reader, no tools).
- Fact reader (reader, no tools).
- Cash-matching agent: suggests a match for payments the rules cannot decide.
- Dispute agent: investigates with 5 read-only tools, at most 8 tool calls and 60 seconds, then recommends.
- Collections agent: drafts the reminder wording; code checks the numbers.

**7. Human approval points.**
- Every AI-suggested payment match (only exact rule matches are applied automatically).
- Every credit note, within the approver's amount limit.
- A second person for amounts above the company's two-person limit.
- Every outgoing e-mail; whoever edited it cannot approve it.
- A final payment notice: a controller only.
- Any e-mail from an unknown sender.

**8. When unsure or it fails.**
- Unknown sender, or a fact not found in the e-mail: stopped, a task for a person.
- Missing evidence (for example no delivery date): the agent asks for evidence instead of guessing.
- More than 8 tool calls or 60 seconds: it escalates to a person.
- A reminder draft with a wrong number: discarded, a reviewed template is used.
- The model provider is down: retried later; a company's data never leaves its residency tier.

**9. Data handling.** Each company's data is isolated in the database (row-level security). Secrets are encrypted; originals of e-mails and files are stored per company. AI calls carry only what the task needs, and the traces hold no customer text. The product can run in the customer's own UAE cloud. The demo runs in AWS Stockholm on synthetic data. Deletion on request is planned, not built.

**10. Cost per task (measured model cost).**
- Sort one e-mail: USD 0.00006 (110 e-mails).
- Read its facts: USD 0.0002 (110 e-mails).
- Investigate one dispute: USD 0.015 mean (28 cases); USD 0.020 live.
- Draft one reminder: USD 0.004 (36 cases).
- AI match for one hard payment: USD 0.003 (10 cases); rule matches: USD 0.
- Hosting: about USD 0.40 an hour for the whole demo environment on AWS; cost per company not measured yet.

**11. Built and planned.**
- **Built:** the three flows above; approvals with limits and a two-person rule; audit log; company onboarding from the web app; contract upload; Odoo, Salesforce and Gmail connections; the Claude connector; a dashboard; the test suites; deployment on AWS.
- **Planned:** a pilot on real data; SAP Business One, Dynamics and Outlook connectors; a live e-invoicing provider connection; Google verification for Gmail; deletion on request; learning payer bank accounts.

**12. Limitations.**
- All results are on synthetic data; no customer has used it yet.
- AI payment matches are never applied automatically: our evidence (300 synthetic lines) is not enough to prove 99% precision.
- Arabic is measured on synthetic e-mails only.
- The dispute agent applies clear policy rules; it does not judge ambiguous claims.
- A credit note made directly in the ERP (outside our flow) is shown as paid.
- Gmail only, and Google's test mode (listed test users) until verification.
- The e-invoicing provider in our tests is our own mock.
- No independent security test by a third party yet.

**13. Links.** Test access, demo video, test reports and the source repository: added on the portal at submission.
