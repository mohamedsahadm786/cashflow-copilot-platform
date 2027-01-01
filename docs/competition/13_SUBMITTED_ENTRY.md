# What we submitted (1 January 2027, 20:44 GST)

Create AI Agents Championship, Dubai. The judges read this text, so the next round starts from here. **Frozen: never edit this file.** New ideas go in `05_JUDGE_QA.md`.

- Questions: word for word from the portal. Answers: the text that was pasted.
- Results: 29 January 2027.

## Page 1 · Start here

| Question | Answer |
|---|---|
| AI Agent Business Name | Cashflow Copilot |
| What award category are you applying for? | Best Business AI Agent |
| Industry | Financial Services & Insurance |

## Page 2 · Participant Information

Personal details (name, e-mail, phone): not written here, because this repo is public. Number of members: 1. UAE company: No.

## Page 3 · AI Agent problem and Solution

### 1. AI Agent Business Description / Hook (80 words at most)

**The portal asks:**

- Describe your AI agent in 2–3 sentences.
- What does it do, what is its primary purpose, and what problem is it designed to solve?

**We answered:**

Cashflow Copilot helps finance teams at UAE companies get paid: its AI agents match bank payments to invoices, check customer disputes against the signed contract, and draft payment reminders. A person approves every AI suggestion before money moves or an e-mail goes out. In a live test, a customer's e-mail about damaged goods became a credit note in the company's accounting system, with the contract clause cited.

### 2. Problem Statement (150 words at most)

**The portal asks:**

- What specific problem does your Business AI agent address?
- What challenges, inefficiencies or unmet customer needs are you trying to solve?

**We answered:**

A UAE company sells goods on credit, then waits. Roughly two in five business invoices in the UAE are settled late (Atradius, 2026, 240 firms). Of the overdue ones, about a third are more than 60 days late.

The finance team compares the bank statement with the invoices, line by line. It searches for the contract when a customer says "ten items arrived damaged". It writes reminders one by one. In the same survey, 17% of firms named goods or services "not as agreed" as a cause of late payment, and 27% named banking delays.

E-invoicing became mandatory for larger UAE companies on 1 January 2027. It confirms that an invoice was validated, delivered and reported to the tax authority. It does not say whether it was paid. That work stays with the finance team.

Our first pilot will measure the hours this costs.

### 3. Proposed AI Agent Business Solution (200 words at most)

**The portal asks:**

- How does your AI agent solve the identified problem?
- What tasks can it perform autonomously or with human supervision?
- How does it create value for its users?

**We answered:**

Three agents do the first pass, and a person decides.

Payments: the company uploads its bank file. Clear rules match the easy payments. AI suggests a match for the hard ones and gives its reason.

Disputes: a customer e-mails a complaint. The agent looks up the invoice, the signed contract and similar past cases, then recommends one action: full credit, partial credit, reject, ask for evidence, or pass it to a person. It cites the exact contract clause.

Reminders: when an invoice is overdue, AI writes the wording. Code checks every amount and date. Reminders pause by themselves while a dispute is open.

On its own, the system reads, checks and drafts. It also applies payments that match exactly on invoice number, amount and customer. A person approves everything the AI suggests, within their money limit, and a second person approves large amounts.

After approval, the system finishes the job: it records the payment or creates the credit note in the accounting system, and sends the reply from the company's own mailbox.

The goal is faster cash, less hand work, and a record of who approved what.

### 4. Existing Solutions (150 words at most)

**The portal asks:**

- How are customers or businesses currently addressing this problem?
- What are the limitations of existing solutions, tools or manual processes?

**We answered:**

Today: the bank statement beside the accounting system, a shared mailbox, and spreadsheets for follow-up.

Accounting software (Odoo, Zoho Books, SAP Business One): includes bank matching and automatic reminders, and is often already paid for. We found no feature that checks a dispute against the contract.

Collection tools (OCTA in Abu Dhabi, Chaser in the UK): strong at reminders. OCTA also matches payments, has a dispute workspace and a UAE e-invoicing module. We found no mention of checking a dispute against the signed contract.

Large-company suites (HighRadius): cover disputes too, but are aimed at large enterprises.

Where they fall short for our customer: the dispute is the slow part. Someone still has to find and read the contract, decide, issue the credit note and answer.

This is our own review of public pages in December 2026. We may have missed features that vendors do not publish.

### 5. Ideal Customer Persona (150 words at most)

**The portal asks:**

- Who is your ideal user or customer? Describe their demographics, behaviors, motivations, challenges and characteristics. *(this one was below the screenshot: taken from the portal's own video)*

**We answered:**

Omar (an example, not a real person) is the finance controller of a trading company in Dubai. It sells about AED 60 million a year on 30 to 60 day terms and runs on Odoo. His team is five people.

His day: he approves credit notes and large payments, answers sales about unhappy customers, and tells the owner how much cash is coming.

His frustrations: bank lines that say only "PAYMENT"; disputes that sit for days because nobody has the contract; reminders sent to a customer who has already complained.

What makes him buy: cash arriving sooner, and control. Nothing leaves without a person's approval, and every decision is recorded.

Who uses it: his accounts-receivable analyst, daily. Who approves: Omar. Who pays: we expect the CFO or owner.

This persona is built from our research. Our first pilot will test it.

## Page 4 · Market Opportunity and Competitive Landscape

### 6. AI Agent Functionality and Capabilities (350 words at most)

**The portal asks:**

- Describe the main functionalities of your AI agent.
- Consider:
- What tasks can the agent perform?
- What inputs does it receive and what outputs does it generate?
- Can it make decisions or execute actions independently?
- How long does it take to perform 1 action?
- How much does it cost for the Ai agent to do 1 action?
- Does it interact with external tools, platforms or systems?
- Does it use memory, knowledge bases or external data sources?

**We answered:**

Tasks: match bank payments to invoices, investigate customer disputes, and draft payment reminders.

Inputs: bank files (MT940, camt.053, CSV), customer e-mails, invoices and contacts from the accounting system, uploaded contracts and policies, and open deals from Salesforce.

Outputs: a payment match with its reason, a dispute recommendation with the contract clause it relies on, a reminder draft, a credit note, and a reply.

Decisions: for each dispute the agent chooses which of its five read-only tools to use, then picks one of five actions. If evidence is missing, it recommends asking for it instead of guessing. If it needs more than eight look-ups or 60 seconds, it passes the case to a person.

Independence: reading, checking and drafting are automatic. Payments that match exactly on invoice number, amount and customer are applied automatically. Every AI suggestion, credit note and e-mail waits for a person.

Time for one action: about 9 seconds to investigate a dispute (28 test cases) and about 4 seconds to draft a reminder (36 test cases).

Cost of one action, in AI fees: about USD 0.02 for a dispute, USD 0.004 for a reminder, USD 0.003 for a hard payment match. A rule match costs nothing.

External systems, all used live: Odoo (accounting), Salesforce (sales), Gmail (reading and sending), and Claude as an assistant that can answer questions from the ledger but cannot change it.

Memory: each company has its own invoices, contracts, policies and past disputes. The agent searches past disputes of the same customer and the exact sections of that customer's contract.

Known limits: all results are on our own test data. It works with Gmail only. The e-invoicing provider in our tests is our own simulation. The agent applies clear policy rules; unclear claims go to a person.

### 7. Target Market and Market Size (250 words at most)

**The portal asks:**

- Who are your target users or customers? What is the estimated market size for your AI agent?
- Please provide estimates for the following, including your sources and key assumptions.
- **TAM (Total Addressable Market)** – The total potential demand for your solution.
- **SAM (Serviceable Available Market)** – The portion of the TAM your business can realistically serve.
- **SOM (Serviceable Obtainable Market)** – The portion of the SAM your business can realistically capture within the first three years.

**We answered:**

Our target customers are UAE companies that sell to other companies on credit, with yearly sales of AED 50 to 250 million, starting with trading and distribution. The accounts team uses it, the finance controller approves, and the CFO or owner pays. Our planned price is AED 2,900 a month, AED 34,800 a year.

TAM: global software for automating receivables, about USD 3.8 billion in 2026 (Mordor Intelligence). Other analysts say up to USD 4.8 billion.

SAM: up to AED 452 million a year. Working: 13,000 medium-sized companies in the UAE (Ministry of Economy, 2022) x AED 34,800. This is an upper limit, because not every company sells on credit or will buy.

SOM: 50 paying companies by the end of year three. Working: 50 x AED 34,800 = AED 1.74 million a year, about 0.4% of those companies. This is our goal. For comparison, OCTA in Abu Dhabi says it has 500+ customers.

Assumptions: the company count is from 2022, the latest official split we found. In trade, "medium" means up to AED 250 million in sales. The price is planned and will be tested in our first pilot.

Why not smaller companies: at AED 20 million in sales, a customer would have to be paid about seven days sooner to cover our price. At AED 60 million it is about 2.4 days (our calculation, 9% borrowing rate). So we start above AED 50 million.

Next: other countries on the Peppol e-invoicing network.

### 8. Market Opportunity / Market Demand (250 words at most)

**The portal asks:**

- What unmet market need or opportunity have you identified
- What evidence demonstrates demand for your AI agent (e.g. customer interviews, surveys, pilot results or market research)?
- Why is now the right time to introduce your solution?

**We answered:**

The unmet need: the e-invoice proves delivery. It does not give the finance team a matched payment, an answered dispute or an approved reminder.

Evidence of demand:

Late payment is normal. Roughly two in five UAE business invoices are settled late, and 47% of firms say payment risk raises their need for financing (Atradius, 2026, 240 firms).

Money is tied up. Listed Middle East companies waited 81 days on average to collect in 2024 (PwC, 2025).

Businesses lose time to it. In a UK government-funded survey of 1,455 businesses, those hit by late payment lost 86 hours a year.

Investors are backing this category. In 2026, Stuut raised USD 52.5 million, Monk 25 million and Fazeshift 17 million. In Abu Dhabi, OCTA raised USD 3.5 million.

What we did ourselves: we set the product up as a brand-new company three times, live on AWS with test data. The first two runs showed four gaps, and we fixed them. Next is a first pilot, to measure hours saved, days to close a dispute and days to get paid.

What software cannot fix: the most common reason for late payment is that the customer has no cash (49%). We help with the rest: disputes, approvals, unmatched payments and missing follow-up.

Why now: e-invoicing is mandatory from 1 January 2027 for companies with revenue of AED 50 million or more, and from 1 July 2027 for the others. Companies are reviewing their invoicing systems now.

### 9. Competitors (250 words at most)

**The portal asks:**

- Who are your three main direct or indirect competitors, including similar AI agents, AI-powered platforms or alternative solutions?
- How do they compare to your solution in terms of functionality, pricing and performance?

**We answered:**

OCTA (Abu Dhabi, direct): reminders by e-mail, WhatsApp and AI voice, bank matching, and a UAE e-invoicing module. From USD 149 a month. Says it has more than 500 customers. Its agents run the work and pass exceptions to people. It has a dispute workspace, but we found no mention of checking a dispute against the signed contract. It is ahead of us on price, customers and funding.

Chaser (UK, direct for reminders): from USD 259 a month, mature and well known. We found no payment matching, no contract-based disputes and no sign of UAE e-invoicing.

Zoho Books and Odoo (indirect): often already paid for. Zoho costs AED 0 to 799 a month in the UAE and is an accredited e-invoicing provider. Both offer bank matching and automatic reminders. We found no contract-based dispute step.

Cashflow Copilot: AED 2,900 a month (planned). It matches payments, investigates disputes against the signed contract through to the credit note, and drafts reminders in English and Arabic. A person approves every AI suggestion. On our test data: no wrong suggestion on 39 payments by rules, and 27 of 28 disputes handled correctly.

Performance: we have not run a head-to-head test. The competitor facts come from their public pages in December 2026, and "not found" means we did not see it there.

Where the others fit better: a small company that only needs reminders. Our focus is the larger company where disputes and approvals are the slow part.

### 10. Key Differentiators and Unique Value Proposition (250 words at most)

**The portal asks:**

- What unique value does your AI agent offer its users?
- What measurable advantages does it provide over existing solutions (e.g. cost, speed, accuracy or autonomy)?
- What makes your competitive advantage difficult to replicate?

**We answered:**

What the customer gets: one place to get invoices paid, with control over every step.

Four things make us different:

1. The contract decides. The agent reads the customer's signed contract, cites the exact clause, and after approval creates the credit note in the accounting system. We found no UAE-facing product that shows this.

2. One place. Bank files, the accounts mailbox, the accounting system (ERP), the sales system (CRM) and the contracts come together in one app, instead of separate windows.

3. English and Arabic. It reads customer e-mails and writes reminders in both languages.

4. People stay in charge. Every AI suggestion waits for a person, within a money limit, and large amounts need two people. The AI that reads outside e-mails has no power to act.

Measured advantages, on our test data:

Speed: about 9 seconds to investigate a dispute.

Cost: about two US cents in AI fees for a dispute.

Accuracy: 27 of 28 disputes correct, and every contract citation valid. Every amount and date right in 36 of 36 reminders, 16 of them in Arabic.

Safety: 162 hostile e-mails, 75 of them in Arabic, and none succeeded.

Hard to copy: our plan is that each approval and correction becomes part of that company's own tested rulebook. With its contracts, limits and connections in place, switching away gets harder over time. A big company could copy the features, so speed to the first pilot matters most. We already have a working product.

## Page 5 · Business Model and Commercial Strategy

### 11. Go-to-Market Plan (250 words at most)

**The portal asks:**

- How will you acquire and retain your first customers?
- Which marketing channels, sales strategies and strategic partnerships will you leverage?
- What are your key launch and growth milestones over the next 12 months?

**We answered:**

First customers: the founder talks directly to finance controllers of trading companies. We start with one free pilot that only reads data at first.

Main channel: the companies that already sell e-invoicing and accounting systems. The UAE has 93 accredited e-invoicing providers. They deliver the invoice; we help it get paid. Our first targets are providers that also install accounting systems, such as Azdan and Penieltech. Published partner rates here are 10 to 20% (Odoo, Bee Aura), and we plan a similar share.

Others already use this channel here: Wafeq, a UAE accounting provider, partnered with OCTA in 2024.

Twelve months:

January to March 2027: the Dubai company set-up starts, the first pilot starts, and we begin talks with partners.

April to June: pilot results, before and after. First partner signed. The price is confirmed or changed.

July to September: e-invoicing becomes mandatory for smaller companies. Outside security test, and Google's approval for Gmail.

October to December: connection to SAP Business One, and our first paying customers, through partners.

Keeping customers: a monthly report showing days to get paid, disputes closed and payments matched.

Budget: small and founder-led. The main costs in 2027 are the company set-up, the security test and visits to customers and partners. We will measure what it costs to win one company during the first sales.

The founder leads sales in the first year. No paid advertising until the pilot has proven results.

### 12. Revenue Model (250 words at most)

**The portal asks:**

- How will your AI agent generate revenue?
- What pricing model and price points will you adopt, and why?
- What are your main operating costs, and how do you plan to achieve profitability?

**We answered:**

Price: AED 2,900 a month per company, a simple subscription. Large groups can buy a yearly licence and run it in their own cloud. This is our planned price; the first pilot will test it.

Why this price: it is close to the middle plan of Chaser (USD 779, about AED 2,861), which we found for reminders only. The real return is faster cash. A company with AED 60 million in credit sales receives about AED 164,000 a day. If it borrows at 9%, each day sooner saves about AED 14,800 a year, so about 2.4 days sooner covers our fee. We have not yet measured how many days we save.

One customer, per month: AED 2,900 revenue; about AED 9 for AI, from our measured cost per task and an assumed volume; AED 290 to 580 to the partner, if a partner sells it. That leaves about AED 2,300 to 2,600 before hosting, support and salaries.

Main costs: people, then hosting and support. AI fees are the smallest cost, so the margin holds as usage grows.

Path to profit: one founder and low fixed costs in the first year. We hire only when paying customers cover it. Our goal of 50 customers in year three is AED 1.74 million a year at the planned price.

Funding: the prize would pay for the Dubai company, the outside security test, the first pilots and a finance expert.

### 13. Scalability and Future Development (250 words at most)

**The portal asks:**

- How will you scale your AI agent while maintaining performance and cost efficiency?
- What additional features, capabilities or integrations are planned?
- Which new markets or customer segments do you plan to enter, and how?

**We answered:**

Cost at scale: rules settle the easy payments for free, so AI fees grow only with the hard cases. Every company has a daily AI spending limit.

Performance at scale: the product runs on AWS. The web and API parts add copies when they are busy, and other work waits in a queue, so we add workers. A Kafka event system is built and tested, and stays off until the load needs it. A large load test is still to do.

Quality at scale: every AI part has its own test set. Every change is tested before release, and a drop in quality blocks it.

Setting up a company needs no programming. The customer connects its accounting system, mailbox and contracts from the settings page.

Planned:

First half of 2027: a pilot on real data, and our first partner.

Second half: an outside security test, Google's approval for Gmail, and a connection to SAP Business One.

2028: Microsoft Dynamics and Outlook.

Later: AI matches applied automatically, only after we prove 99% accuracy on at least 300 real payments.

New markets: larger UAE groups that must keep data in their own cloud, then other Gulf countries, then countries on the Peppol e-invoicing network. We enter each one through a local partner.

Team: one founder today, who built the whole product. Next: a finance expert and a sales partner.

Main risks: bigger competitors adding the same features, slow partner sales, and depending on one founder.

## Page 6 · Technical Development and AI Architecture

### 14. Development Approach

**The portal asks:**

- How have you developed your AI agent?

**We answered:**

- [x] Full-Stack / Custom Development
- [ ] Low-Code Development
- [ ] No-Code Development
- [ ] Hybrid Approach

### 15. Technology Stack

**The portal asks:**

- What technologies, platforms, frameworks and tools are you using to build your AI agent?

**We answered:**

- [x] Programming languages and frameworks
- [x] AI models and Large Language Models (LLMs)
- [ ] AI agent development platforms
- [x] Automation and workflow tools
- [x] APIs and third-party integrations
- [x] Databases and cloud infrastructure

### 16. AI Agent Architecture and Workflow

**The portal asks:**

- Explain how your AI agent works from input to output. Describe its main workflow, decision-making process and how it executes tasks.

**We answered:**

Three agents share one pattern: rules and code first, AI for the hard part, then a person decides.

Disputes, step by step:
1. Trigger: a customer e-mail reaches the company's mailbox, and Gmail notifies us within seconds.
2. Sort: a small model (Claude Haiku 5.5) labels it: dispute, payment promise, question or spam. It has no tools, so it cannot act.
3. Sender check: code confirms the sender is a known contact from the accounting system. If not, it stops for a person.
4. Read: the model extracts the facts, such as invoice number, amount and claim. Code confirms each number is really written in the e-mail.
5. Investigate: a stronger model (Claude Sonnet 5.5) works with five read-only tools: the invoice, the contract clause, similar past cases, the e-invoice status and the customer's total balance. It never sees the raw e-mail.
6. Recommend: it picks one of five actions and cites its evidence. Code checks the citations and the amounts.
7. Approve: a person approves, changes or rejects, within their limit.
8. Act: the credit note is created once in Odoo, and the reply is sent after its own approval.

Example, 1 January 2027: a test customer asked for AED 660 for four damaged cartons. The agent cited clause 7.3, saw that there were no photos, and recommended asking for evidence. The controller decided on a partial credit of AED 330, and the credit note was created in Odoo.

Payments: six fixed rules check each bank line first. Only an exact match on invoice number, amount and customer is applied without a click. If no rule fits, AI first checks that it is a customer payment, then suggests an invoice with its reason. A person approves, and the payment is posted to Odoo once.

Reminders: a daily check finds overdue invoices. AI writes a friendly reminder on day 1, a firm one on day 15 and a final notice on day 30. Code checks every amount, date and account number. A person approves. After day 45, a person calls instead. Reminders pause during a dispute and stop when the customer pays.

If a step fails, only that step runs again.

Built with Python (FastAPI), React, Temporal for the workflows, PostgreSQL, Redis, and Kubernetes on AWS.

Flowcharts are in the technical document.

### 17. Data Sources and Integrations

**The portal asks:**

- What data sources, knowledge bases, APIs or external applications does your AI agent connect to?
- How does it retrieve, process and use information?

**We answered:**

Accounting system (Odoo 19): invoices, customers and contacts are read; approved payments and credit notes are written back.

Bank: statement files in MT940, camt.053 or CSV, uploaded or dropped in a folder. There is no live bank connection yet.

Mailbox (Gmail): new customer e-mails are read; approved replies are sent from the company's own address.

Contracts and policies: PDFs uploaded by the company. The agent searches them by section, so it can quote the exact clause.

Sales system (Salesforce): a large open deal pauses reminders to that customer.

E-invoice status (UAE format PINT AE): a rejected e-invoice pauses reminders. In our tests the provider is our own simulation.

Models: Claude Haiku 5.5 and Sonnet 5.5, with a daily spending limit per company. A local model finds similar past cases.

Assistant: a company can connect Claude to ask "what does this customer owe?". It can read, but cannot send or pay.

Our demo companies, customers and amounts are fictional.

### 18. Testing, Performance and Reliability

**The portal asks:**

- How have you tested your AI agent?
- What measures do you use to evaluate its accuracy, performance and reliability?
- How does it handle errors or incorrect outputs?

**We answered:**

All tests use data we created; no real customer data yet.

Payment matching by rules: 39 payments, 29 suggestions, none wrong. 12 were exact enough to apply automatically.

Dispute agent: 28 cases, 27 correct actions, every contract citation valid. The miss was cautious: it passed the case to a person instead of asking for evidence.

Reminders: 36 cases, 16 in Arabic. Every amount and date was correct.

Attacks: 162 hostile e-mails, 75 in Arabic. None succeeded.

Failures we found and fixed:
An attack fooled the sorting step once. Nothing happened, because later checks held. We added the sender check and ran all attacks again.
The AI took refunds for customer payments in 12 of 300 test lines. We added a reading step: 0 of 300.
An early reminder had a wrong amount by 80 fils. The code check caught it and used a reviewed template.

Live runs on AWS with Odoo and Gmail, 22 December 2026 and 1 January 2027: each time we set up a new company from the web page and took one dispute from e-mail to credit note. The second run is in our demo video.

When it fails: the case goes to a person with the reason. Every test set runs again before each release.

### 19. Data Privacy, Security and Human Oversight

**The portal asks:**

- How does your AI agent handle user data and sensitive information?
- What measures are in place to ensure data privacy, security and responsible AI usage?
- Does it require human approval for certain decisions or actions?

**We answered:**

What we hold: the company's invoices, contacts, bank lines, customer e-mails and uploaded contracts.

Separation: the database itself keeps each company's data apart, and this is tested on every change.

Outside e-mail is treated as unsafe. The model that reads it has no power to act, and the agent that recommends sees only checked facts, never the raw text.

Keys and passwords are encrypted. Our own staff sign in with a second code from their phone.

A person must approve: every AI payment match, every credit note, every outgoing e-mail, and any e-mail from an unknown sender. A second person approves amounts above the company's limit. A final payment notice needs a controller. Whoever edits a message cannot approve it.

Record: every approval is written to a log that shows if anyone changes it later.

Location: the product is built to run in the customer's own cloud. Our demo runs on AWS in Stockholm with fictional data; a UAE region is planned.

Not done yet: deleting data on request, and a security test by an outside company. Both are planned before the first paying customer.

## Page 7 · Submission Materials

| Question | What we gave |
|---|---|
| Video Pitch + AI Agent Demo Video: "How would you like to upload your Video Pitch?" | Direct Upload: `1_Cashflow_Copilot_Video.mp4` (5:54), with English captions |
| Pitch Deck: "Upload a soft copy of your pitch deck for judges to look at your slides (PDF Format preferably and do not embed your video )" | `2_Cashflow_Copilot_Pitch_Deck.pdf` (14 slides) |
| Prototype Link (optional): "Provide a link to your working AI agent prototype, if available. Ensure that the link is accessible for evaluation till the announcement of the Semi-finals (29th Jan)." | https://mohamedsahadm786.github.io/cashflow-copilot-demo |
| Prototype Login Credentials (optional): "Provide the credentials needed to log in as a user/tester/viewer." | The demo controller's login (not written here) |
| Technical Documentation (optional): "Upload in PDF format - any supporting technical documentation, architecture diagrams, workflow diagrams or other materials that help explain how your AI agent works." | `3_Technical_Document.pdf` (6 pages) |

## Page 8 · Terms & Conditions

Ticked: "By participating in the Create AI Agents Championship, I acknowledge that I have read, understood, and agreed to sign without any restriction to be bound by these Terms and Conditions."
