# Lesson 04: Software in one picture (the restaurant)

> **Illustrative story (written before the corpus existed, Oct-Nov 2026).** Names and amounts here are made up for teaching: the tenant "Zayan" became **Rimalcrest** (phase 0.4), and "Al Noor pays AED 78,500" is **not** real demo data (in the corpus, `statement_2026-11-04.mt940` line 4 "Payment AED 78500" has no payer and pays nothing: `evals/cash/golden.json`). For values that match the real corpus and code, see `docs/learn/pass/` (running example: Demo 2, AED 24,085 → INV-2026-0076, Al Noor Medical Supplies).

> **Goal of this lesson:** understand the basic parts that every web application has (frontend, backend, API, database, server, cloud, background workers, Docker) using one restaurant, and then see where each part lives in Cashflow Copilot.
>
> After this lesson, words like "the API calls the database" will feel normal. Lesson 05 then uses these words to explain our full design.

---

## 1. The restaurant

Imagine a restaurant in Dubai called **Al Bait Kitchen**.

```
 ┌────────────┐     ┌──────────┐     ┌──────────────┐     ┌──────────────┐
 │  Customer   │     │  Menu +   │     │   Kitchen     │     │  Store room   │
 │  at table   │ ──▶ │  Waiter   │ ──▶ │  (the chefs)  │ ──▶ │  + recipe     │
 │             │ ◀── │           │ ◀── │               │ ◀── │    book       │
 └────────────┘     └──────────┘     └──────────────┘     └──────────────┘
   FRONTEND            API              BACKEND             DATABASE
```

| In the restaurant | In software | What it does |
|---|---|---|
| The **dining room**: tables, the menu card you look at | **Frontend** | What the user **sees and clicks**: screens, buttons, tables |
| The **waiter** taking your order, and the **menu** listing what you can order | **API** | The **agreed way** to ask the backend for something, and the list of things you're allowed to ask |
| The **kitchen** and chefs | **Backend** | Where the **work** happens: rules, checks, calculations, AI calls |
| The **store room** and the **recipe book** | **Database** | Where data is **kept safely**, even when the lights go off |

Let's go through each one slowly.

---

## 2. Frontend: the dining room

The frontend is everything Priya **sees** in her web browser (Chrome, Edge):
- the login page,
- the list of invoices,
- the "cash review queue" with **Approve** and **Reject** buttons.

**Important:** the dining room **does not cook**. When Priya clicks "Approve", the frontend does not apply the money itself. It just **sends an order** to the kitchen and shows the result.

Why? Because anything in the browser can be changed by the user (anyone can open the browser's developer tools). If the frontend decided "Priya is allowed to approve AED 1,000,000", a clever user could change that. So **all real decisions happen in the backend**. Rule: *never trust the dining room.*

**In our project:** React (a popular library for building screens), in the `frontend/` folder. Lesson 06 explains why React.

---

## 3. API: the waiter and the menu

You don't walk into the kitchen and cook. You **tell the waiter**, using **items from the menu**. The waiter takes the order to the kitchen and brings the food back.

In software:
- The **menu** = the list of things the frontend is allowed to ask for. Each item is called an **endpoint**.
- The **order** = a **request**.
- The **food** that comes back = a **response**.

Example "menu" for Cashflow Copilot:
```
GET   /invoices                  → "show me the list of invoices"
GET   /invoices/INV-2026-0045    → "show me this one invoice"
POST  /bank-files                → "here is a new bank statement file"
POST  /approvals/731/approve     → "I approve suggestion number 731"
```

- `GET` means "give me something" (reading).
- `POST` means "here's something new / do something" (writing).

The food is written in a simple text format called **JSON**, which both sides understand:
```json
{
  "invoice_no": "INV-2026-0045",
  "customer": "TechMart Electronics LLC",
  "amount": 500000.00,
  "due_date": "2027-04-30",
  "status": "overdue"
}
```

**Why have a menu at all?** So the dining room and the kitchen can change independently. You can repaint the dining room (new design) without retraining the chefs, as long as the menu stays the same. The menu is a **contract** between the two.

**In our project:** the API is built with FastAPI (Python), and the menu is written down automatically in a standard format called **OpenAPI**. Even the customer's AI assistant (Claude or ChatGPT) gets its own "menu" through **MCP** (lesson 07).

---

## 4. Backend: the kitchen

The kitchen is where the real work happens. When the order "approve suggestion 731" arrives, the backend:
1. **Checks who you are.** Is this really Priya? (This is **authentication**: like checking your restaurant booking.)
2. **Checks what you're allowed to do.** Analysts may approve up to AED 25,000; above that, only Omar the controller. (This is **authorization**: the VIP room is not for everyone.)
3. **Does the work.** Marks the payment as applied to the invoice.
4. **Writes it down.** Saves the change in the database and adds a line to the **audit log** ("Priya approved 731 at 10:42").
5. **Answers.** "Done ✅" goes back to the frontend.

**In our project:** Python + FastAPI, in `backend/src/cashflow/`. Each "station" of the kitchen is a folder: `cash/` (matching), `disputes/`, `collections/` (reminders), `einvoice/`, `llm/` (the door to the AI models), and so on.

---

## 5. Database: the store room and recipe book

The kitchen needs ingredients that **stay** when the restaurant closes at night. The chefs' memory doesn't count: if a chef goes home, what's in their head is gone. The store room keeps everything.

In software, the backend program can crash or restart at any time. Anything only "in its head" (in memory) is lost. So everything important is saved in the **database**.

A database is like a set of very strict Excel sheets, called **tables**:

**Table: `invoices`**
| invoice_no | customer | amount | due_date | status |
|---|---|---|---|---|
| INV-2026-0045 | TechMart | 500,000.00 | 2027-04-30 | overdue |
| INV-2026-0052 | TechMart | 120,000.00 | 2027-05-10 | open |

**Table: `bank_lines`**
| date | amount | reference | matched_invoice |
|---|---|---|---|
| 2027-06-03 | 500,000.00 | TT TRF TECHMART INV-2026-0045 | INV-2026-0045 |
| 2027-06-03 | 78,500.00 | PAYMENT | *(not matched yet)* |

Why "strict"? Unlike Excel, the database **refuses** bad data: an amount must be a number, every bank line must have a date, and an invoice number can't appear twice. It also handles **many people at once** without mixing up their changes.

You talk to a database with a language called **SQL**:
```sql
SELECT invoice_no, amount FROM invoices WHERE status = 'overdue';
```
"Give me the number and amount of every overdue invoice."

**In our project:** PostgreSQL ("Postgres"), the most popular serious open-source database. Lesson 05 explains how we keep **each customer company's data invisible to the others** inside one database (Row-Level Security). That's one of the most important ideas in the whole project.

---

## 6. Background workers: the prep kitchen

Some jobs are **too slow** to do while the customer waits at the table.

In the restaurant: when you order biryani, the chef doesn't start soaking rice at that moment. The **prep team** prepared it earlier, in the back.

In our software, slow jobs include:
- reading a bank file with 2,000 lines and matching each one,
- asking the AI to investigate a dispute (it reads the contract, the history… this can take 30 seconds),
- **waiting 7 days** to see if a customer paid before sending the next reminder.

If the API did these while Priya waited, her screen would freeze. So the API says "got it, working on it" immediately, and hands the job to a **background worker**. When the worker finishes, Priya's screen updates.

The "waiting 7 days" job is special. What if the server restarts on day 3? A normal program **forgets**. We use a tool called **Temporal** that **remembers** where every long job stopped and continues after a crash. Lesson 05 explains it, and why we chose it over simpler tools like Celery.

---

## 7. Server, cloud and Docker: the building

So far we talked about the parts. Where do they actually **run**?

### Server
A **server** is just a computer that's always on and connected to the internet, waiting for requests. In the restaurant: **the building**. Your laptop can act as a server too (that's how you'll develop: everything runs on your laptop).

### Cloud
Owning a building is expensive: you buy it, repair it, pay for electricity even when it's empty.

The **cloud** (AWS from Amazon, Azure from Microsoft) is like **renting** kitchen space by the hour. Need 10 kitchens for Ramadan? Rent 10 for a month. Quiet in summer? Give them back. You pay only for what you use.

That's why we:
- **develop on the laptop** (free),
- **rent cloud machines only for demos** with your free credits,
- and **destroy them afterwards**, so the meter stops. (Terraform is the tool that builds and destroys the cloud setup with one command; lesson 09.)

### Docker
Problem: the app works on your laptop, but not on the cloud machine. "But it works on my machine!" Different Python version, a missing library…

**Docker** solves this like a **food truck**: you pack the whole kitchen (the code, the right Python version, every library) into one sealed box called a **container**. The box runs the same way on your laptop, on AWS and on Azure.

In our project, Postgres, Redis, Temporal and Odoo all run as Docker containers on your laptop, started together with **Docker Compose** (one file that says "start these 5 boxes together").

### Kubernetes (just the idea, for now)
One food truck is easy to manage. Now imagine **50 food trucks** across Dubai: some break down, some get too busy at lunch. You need a **manager** who replaces broken trucks and sends extra trucks where the queue is long.

That manager is **Kubernetes**. It runs many containers, restarts the broken ones, and adds more when traffic grows. We use it in the cloud stage (milestone 6), **not** on day 1. Lesson 09 covers it properly.

---

## 8. Put together: Priya clicks "Approve"

Let's follow one click through every part.

```mermaid
sequenceDiagram
    participant P as Priya (browser)
    participant F as Frontend (React)
    participant A as API (FastAPI)
    participant D as Database (Postgres)
    participant W as Worker (Temporal)
    participant E as ERP (Odoo)

    P->>F: clicks "Approve" on suggestion 731
    F->>A: POST /approvals/731/approve (with Priya's login token)
    A->>A: Who is this? Priya. Allowed up to AED 25,000? It's 78,500, so NO
    A-->>F: "Needs controller approval"
    F-->>P: shows "Sent to Omar for approval"
    Note over A: Later, Omar approves
    A->>D: save: payment applied + audit log line
    A->>W: "write this back to the ERP"
    W->>E: mark INV-2026-0061 as paid (retry if Odoo is down)
    W->>D: save: "ERP updated ✅"
```

Notice:
- The **frontend** only showed things and sent the click.
- The **API** checked identity and limits **before** doing anything. The amount was over Priya's limit, so it went to Omar.
- The **database** saved the result and the audit line.
- The **worker** did the slow, can-fail job (talking to Odoo) in the background, and retries if Odoo is down.

That's a real system, in miniature.

---

## 9. What's special about OUR backend (preview of lesson 05)

Most simple apps are "frontend + API + database". Ours has more pieces, and each has a **business reason**:

| Extra piece | Restaurant version | Why we need it |
|---|---|---|
| **Connectors** (Odoo, Salesforce, Gmail, bank files, ASP) | Suppliers who deliver ingredients | Our data lives in the customer's other systems (lesson 02) |
| **LLM gateway** | One trusted door to outside specialist chefs | Every AI call goes through one place: cost control, safety, and "this customer's data must stay in the UAE" |
| **Quarantine for emails** | A food taster who checks deliveries before they reach the kitchen | Emails can contain attacks (prompt injection) |
| **Temporal workers** | The prep kitchen with a perfect memory | Reminders that wait days, surviving crashes |
| **Kafka (later)** | The kitchen's announcement board | Many parts need to know "an invoice was paid" |
| **Observability** | CCTV and a temperature log in the kitchen | When something breaks at 2am, see what happened |

Lesson 05 goes through each one with **"why this, and why not the other way"**.

---

## 10. The words you learned

| Word | Simple meaning | Restaurant |
|---|---|---|
| Frontend | The screens the user sees and clicks | Dining room |
| Backend | The program that does the real work | Kitchen |
| API | The agreed way to ask the backend for things | Waiter + menu |
| Endpoint | One item on the API "menu" | One dish |
| Request / Response | The order / what comes back | Order / food |
| GET / POST | Read something / create or do something | "What's today's soup?" / "Bring me a biryani" |
| JSON | Simple text format for data | The order slip |
| Database | Where data is stored safely and permanently | Store room + recipe book |
| Table | One "sheet" of data in a database | One shelf |
| SQL | Language to ask the database questions | Store-room request form |
| Authentication | Checking who you are | Checking the booking name |
| Authorization | Checking what you're allowed to do | VIP room or not |
| Background worker | Does slow jobs behind the scenes | Prep kitchen |
| Server | A computer always on, answering requests | The building |
| Cloud | Renting servers by the hour | Renting kitchen space |
| Docker / container | Packing an app with everything it needs, so it runs anywhere | Food truck |
| Docker Compose | Starting several containers together | Parking 5 food trucks together for an event |
| Kubernetes | Manager of many containers: restarts, scales | Manager of a fleet of food trucks |

---

## 11. Check yourself

Write your answers under each question, like you did in lesson 01.

1. In the restaurant picture, what are the frontend, API, backend and database?
2. Why must the "can Priya approve AED 78,500?" check happen in the backend, not the frontend?
3. What is the difference between authentication and authorization? Give one example of each from Cashflow Copilot.
4. Why do we save things in a database instead of just keeping them in the program's memory?
5. Why does a dispute investigation run in a background worker instead of while Priya waits?
6. What problem does Docker solve? Explain with the food truck.
7. Why do we develop on the laptop and only rent the cloud for demos?
8. Draw (on paper) the path of Priya's "Approve" click, from the browser to Odoo.

**Next lesson:** 05: How our system is designed, and why (with "why not the other way" for each part). It will be written after you answer these.
