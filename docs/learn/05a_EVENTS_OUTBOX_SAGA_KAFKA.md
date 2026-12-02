# Lesson 05a: Events. Outbox, saga, polling, Debezium and Kafka

> **Goal of this lesson:** understand, from the ground up, how one part of our system tells the other parts that "something happened", **without ever losing or inventing a message**. You'll learn what the outbox is (and isn't), what a saga is, what polling and Debezium do, what Kafka really is, and why we use **outbox + Kafka** instead of Kafka alone.
>
> This is a deep-dive on Decision 5 of lesson 05. Take it slowly; it's the topic interviewers dig into most.

---

## 1. The starting point: what is an "event"?

An **event** is a short message that says **"this happened"**, in the past tense:

```json
{
  "event_id": "7f3c9a1e-...",
  "event_type": "ar.payment.applied",
  "tenant_id": "zayan",
  "occurred_at": "2027-06-03T10:42:00Z",
  "schema_version": 1,
  "payload": {
    "bank_line_id": 991,
    "invoice_no": "INV-2026-0045",
    "amount": 500000.00,
    "approved_by": "priya"
  }
}
```

- An event is a **fact**. It's never a request. "Payment applied" is an event; "please apply the payment" is a command.
- Once it's said, it doesn't change, like an entry in a diary.

**Who cares that a payment was applied?**

| Interested part | What it does with the event |
|---|---|
| ERP writer | Marks the invoice as paid in Odoo |
| Audit | Adds a permanent, tamper-proof record |
| Notifications | Updates the CFO's live dashboard |
| Analytics | Recalculates DSO and the cash forecast |
| Collections | Stops the reminder emails for that invoice |

One thing happened, and **five** parts need to know. That's the whole topic: **how do we tell them reliably?**

---

## 2. The trap: the dual-write problem

The obvious way:
```python
def approve_payment(...):
    db.save(payment_applied)          # step 1: write to Postgres
    kafka.publish(payment_event)      # step 2: write to Kafka
```

Two writes to **two different systems**. Any crash between them breaks things:

| What crashes | Result |
|---|---|
| The program dies after step 1, before step 2 | Postgres says "paid". Nobody else ever hears about it. Odoo still says "unpaid", and **the customer gets a reminder for an invoice they already paid** 😱 |
| You swap the order: publish first, then the DB save fails | Kafka says "paid" and Odoo marks it paid, but **our database says unpaid**. A payment that "never happened" was announced. In finance that's worse |
| Kafka is down for 2 minutes | Every approval in those 2 minutes either fails or loses its event |

This is the **dual-write problem**: you can't write to two independent systems **atomically** (all-or-nothing).

> **Atomic** = "it all happens, or none of it happens". A database **transaction** gives you this, but only **inside one database**. Postgres can't put Kafka inside its transaction, and Kafka's own transactions only cover Kafka.

---

## 3. The outbox: what it is (and what it is NOT)

### What it is NOT
- **Not a software product.** You don't install "Outbox".
- **Not a separate database.**

### What it IS
The outbox is a **pattern** (a known recipe), and its main ingredient is **one ordinary table inside our own Postgres**, called `outbox`:

```sql
CREATE TABLE outbox (
    id              BIGSERIAL PRIMARY KEY,   -- order of events
    event_id        UUID NOT NULL UNIQUE,    -- the event's identity
    tenant_id       TEXT NOT NULL,
    aggregate_type  TEXT NOT NULL,           -- e.g. 'payment' (used to pick the Kafka topic)
    aggregate_id    TEXT NOT NULL,           -- e.g. 'INV-2026-0045' (used for ordering)
    event_type      TEXT NOT NULL,           -- e.g. 'ar.payment.applied'
    payload         JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at    TIMESTAMPTZ               -- NULL = not delivered yet (polling mode)
);
```

### The trick
Instead of writing to Postgres **and** Kafka, we write **two rows into the same Postgres, in one transaction**:

```python
async with db.transaction():                         # BEGIN
    await db.execute("UPDATE payment_allocations SET status='applied' ...")
    await db.execute("INSERT INTO audit_log ...")
    await db.execute("INSERT INTO outbox (event_id, event_type, payload, ...) VALUES (...)")
                                                     # COMMIT: all three, or none
```

Now it's **one** write to **one** system. Postgres guarantees:
- if the payment is saved, the event row is saved too;
- if anything fails, **neither** is saved.

The "dual write" has disappeared. The event **can't be lost** (it's in the database) and **can't be invented** (it only exists if the change committed).

### The restaurant version
The chef plates the dish and, **in the same movement**, writes the order on the kitchen board. The waiter (the delivery mechanism) reads the board whenever they can. If the waiter is on a break, the note just waits on the board. Nothing is forgotten.

**The outbox is the board.** We still need a **waiter** to carry the messages from the board to the interested parts. There are two waiters to choose from: **polling** and **Debezium**.

---

## 4. Waiter #1: the Postgres poller (simple mode, `EVENTS_BACKEND=postgres`)

A **poller** is a small loop in our own code that keeps asking the table "anything new?". To *poll* means to check repeatedly, like checking your phone for messages every few seconds.

> **Updated 8 Nov 2026 after your doubt.** The first version of this section had one poller calling every consumer in a row. That works, but one slow or broken consumer (say Odoo is down) would hold up all the others. The version below keeps each consumer **independent**, like Kafka does.

The Postgres mode works in **two small steps**:

**Step 1: the dispatcher copies each event into one "to-do" row per consumer.**
```python
# Runs every 0.5 s. Each outbox row becomes one delivery row PER consumer.
CONSUMERS = ["erp-writer", "audit", "notifications", "analytics", "collections"]

async with db.transaction():
    rows = await db.fetch("""
        SELECT * FROM outbox WHERE dispatched_at IS NULL
        ORDER BY id LIMIT 100
        FOR UPDATE SKIP LOCKED      -- only matters if 2 dispatchers run
    """)
    for event in rows:
        for consumer in CONSUMERS:
            await db.execute(
                "INSERT INTO event_deliveries (consumer, event_id, status) VALUES ($1, $2, 'pending')",
                consumer, event.event_id)
        await db.execute("UPDATE outbox SET dispatched_at = now() WHERE id = $1", event.id)
```
One payment event → **5 to-do rows**, one for each consumer. The `published_at` column from section 3 is called `dispatched_at` here.

**Step 2: each consumer works through ITS OWN to-do rows.**
```python
# The ERP writer. It only ever looks at rows where consumer = 'erp-writer'.
async with db.transaction():
    jobs = await db.fetch("""
        SELECT * FROM event_deliveries
        WHERE consumer = 'erp-writer' AND status = 'pending'
        ORDER BY id LIMIT 10
        FOR UPDATE SKIP LOCKED      -- 2 copies of the ERP writer never take the same job
    """)
    for job in jobs:
        await handle_erp(job)        # same handler code the Kafka consumer runs
        await db.execute("UPDATE event_deliveries SET status = 'done' WHERE id = $1", job.id)
```
(A real version also counts failed attempts and moves a job to a "dead" status after 3 tries: the Postgres version of the DLQ in section 6.)

**Where do events go in this mode?** There's no Kafka. Each consumer runs the **same handler functions** it would run when reading from Kafka. The handler code is written once; only the delivery changes. That's what "pluggable delivery" means.

| Good | Not so good |
|---|---|
| Tiny: no extra systems. Runs on your 8 GB laptop | It asks the database every 0.5 s, even when nothing happened (wasted work) |
| Easy to understand and debug | Latency of up to 0.5 s |
| Enough for thousands of events a day | At high volume it puts load on the main database and falls behind |
| | No replay: once delivered, a new consumer can't "read history" |

**`FOR UPDATE SKIP LOCKED`, in plain words:** it's only used **between copies of the same worker**. Say month-end is busy and you run 2 copies of the ERP writer. Each copy locks the jobs it's working on, and the other copy **skips** them instead of waiting. So the same payment is never written to Odoo twice at the same moment.

It is **never** between different consumers. The ERP writer and the CFO dashboard each have their **own** to-do row, so locking one doesn't hide the event from the other. (This is exactly what Kafka does with consumer groups: section 6.)

---

## 5. Waiter #2: Debezium, Change Data Capture (CDC)

### First: Postgres has a diary called the WAL
Every change Postgres makes is first written to the **WAL** (Write-Ahead Log): a running diary of every insert, update and delete, in order. Postgres uses it for crash recovery and for copying data to replica databases.

### CDC = reading that diary
**Change Data Capture (CDC)** means: instead of asking the table "anything new?" every half second, you **read the database's diary** and get told about each change the moment it commits.

**Debezium** is a free, open-source CDC tool (made by Red Hat). It runs inside **Kafka Connect**, a standard framework for moving data into and out of Kafka.

```
our code ──INSERT INTO outbox──▶ Postgres ──WAL (diary)──▶ Debezium ──▶ Kafka topics
                                     (replication slot)    (Outbox Event Router)
```

How it works, step by step:
1. Postgres is set to `wal_level = logical`, so the diary contains readable row changes.
2. Debezium opens a **replication slot**: a bookmark in the diary that says "Debezium has read up to here".
3. Each time a row is inserted into `outbox`, Debezium sees it in the diary within milliseconds.
4. Debezium's **Outbox Event Router** (a built-in transformer) turns that row into a proper Kafka message:
   - `aggregate_type = 'payment'` → topic `ar.payment...`
   - `aggregate_id = 'INV-2026-0045'` → the message **key** (used for ordering, section 6)
   - `payload` → the message body
5. Since Debezium already delivered the row, the outbox row can be deleted by a small cleanup job.

| Good | Not so good |
|---|---|
| No polling: near-instant, and no extra queries on the database | More systems: Kafka Connect + Debezium + Kafka |
| Reads changes in exact commit order | **Danger:** if Debezium is down for days, Postgres must **keep all the diary** since the bookmark, and the disk can fill up. You must monitor replication-slot lag |
| Standard industry pattern | More to learn and configure |

That last danger is a classic interview question, and it's one of the failure drills in phase 5.5.

---

## 6. Kafka, properly

### What Kafka is
**Apache Kafka** is a free, open-source **distributed commit log**: a system that stores streams of events **in order, durably, on disk**, and lets many readers read them **independently**.

### The newspaper analogy
- A **topic** is like a **newspaper**: `ar.payment.applied`, `ar.dispute.opened`.
- Each new event is **printed in the next edition**, and **old editions are not destroyed when read**.
- Each **reader** (consumer) keeps their own **bookmark** (offset): "I've read up to edition 1,042".
  - The ERP writer may be at 1,042.
  - The analytics reader, slower, may be at 1,010.
  - **They don't affect each other.**
- A **new reader** can start from edition 1 and read the whole history. That's **replay**.

This is very different from a normal queue (like RabbitMQ or Celery's queue), where a message **disappears once one worker takes it**.

### The key words
| Word | Meaning | In our project |
|---|---|---|
| **Broker** | One Kafka server | 1 on the laptop, 3 in the cloud |
| **Topic** | A named stream of events | `ar.payment.applied` |
| **Partition** | A topic is split into several lanes so many readers can work in parallel. Order is guaranteed **within** a lane only | e.g. 6 partitions per topic |
| **Key** | Decides which partition a message goes to. Same key → same partition → **kept in order** | `tenant_id:invoice_id`, so all events about one invoice stay in order |
| **Offset** | The position number of a message in a partition (the bookmark) | Stored per consumer group |
| **Consumer group** | A team of readers sharing the work; each partition goes to one member | `erp-writer`, `audit`, `analytics`: each group gets **every** event |
| **Retention** | How long Kafka keeps events | See below |
| **Replication** | Each partition copied to several brokers, so one broker dying loses nothing | Factor 3 in the cloud |
| **KRaft** | Kafka's built-in coordination (older Kafka needed a separate ZooKeeper) | We use KRaft |
| **Strimzi** | A Kubernetes "operator" that installs and runs Kafka for you | Used in the cloud (milestone 6) |

### "Kafka stores events forever, right?" Not by default
- **Default retention is 7 days.** After that, old events are deleted.
- You **can** set retention to forever (`retention.ms = -1`), or use **compacted topics** (keep only the latest event per key). Newer Kafka versions can also move old data to cheap storage like S3 (**tiered storage**).
- **In our design**, long-term history lives in:
  - **Postgres**: the real data and the hash-chained audit log, which is the legal record;
  - **the lakehouse** (Iceberg files on S3; milestone 7), for analytics history.
- Kafka keeps enough (for example 7–30 days) for **replays and catching up**. Good answer for interviews: *"Kafka is not my system of record. Postgres is. Kafka is the delivery and replay layer."*

### The guarantee you get: "at least once"
Kafka plus our consumers give **at-least-once** delivery: a consumer **may receive the same event twice**, for example if it crashed after doing the work but before saving its bookmark.

So every consumer is **idempotent** (doing it twice = doing it once). It uses two protections:
- an **inbox** table in **our own Postgres**;
- an **idempotency key** sent to the outside system.

```python
# The ERP writer is OUR code (part of Cashflow Copilot). Odoo never reads Kafka.
async with db.transaction():                                   # BEGIN (our Postgres)
    inserted = await db.execute(
        "INSERT INTO inbox (consumer, event_id) VALUES ('erp-writer', $1) ON CONFLICT DO NOTHING",
        event.event_id)
    if not inserted:
        return                                   # already committed before → skip

    # Protection 2: ask Odoo first, using the event_id as a unique reference.
    if not await odoo.payment_exists(ref=event.event_id):
        await odoo.register_payment(invoice=event.invoice_no,
                                    amount=event.amount, ref=event.event_id)
                                                               # COMMIT only after the work succeeded
```
**Why both?**
- The inbox row is **only committed if the work succeeded**. If Odoo fails, the transaction rolls back, the inbox row disappears, and the event is retried.
- Odoo is outside our transaction, though. If Odoo succeeds but we crash **before** COMMIT, the retry asks Odoo "do you already have `ref = event_id`?" and skips creating a second payment.

The full crash-by-crash walkthrough is in `DOUBTS.md`, doubt 14.

### When a message keeps failing: retries and the DLQ
- Retry, waiting longer each time (**backoff**). As built in 5.3 (Kafka mode): waits of 1, 2, 4, 8 and 16 s (each one 50 to 100 % of its step, "jitter"), so at most ~31 s; the Postgres mode retries after 2 s and 10 s, then marks the delivery `dead`.
- A message that can never work (a "**poison message**": unreadable JSON, no tenant, an event type this code doesn't know) skips the retries. Poison, or still failing after the retries: move it to the consumer's **dead-letter queue** topic (as built: `cashflow.dlq.erp-writer`, one per consumer), open one task for a person, commit the offset and **keep processing the others**. One bad message must not block every payment behind it. After a fix, a person replays it (`make dlq-replay`); the inbox still keeps the effect once.
- The order of the two commits matters: Postgres first (inbox row + work), then the Kafka offset. A crash between them = Kafka redelivers = the inbox row is there = skipped. That is "exactly-once effects" on top of at-least-once delivery.

---

## 7. Your big question: why outbox + Kafka, not Kafka alone?

You described the Kafka-only idea:
> "If a payment is applied, publish an event into Kafka, so all the other processes (ERP, CFO terminal, etc.) independently and simultaneously read it and update."

**The second half is exactly right.** That *is* the strength of Kafka: independent, parallel readers. The problem is the **first half**, "publish an event into Kafka" from the approval code. That's the dual write from section 2 again:

```
save in Postgres ✅  →  crash 💥  →  Kafka never hears  →  Odoo never updated
```

There are only three ways to do "Kafka only", and each one breaks something:

| "Kafka only" option | What breaks |
|---|---|
| **A.** Save in Postgres, then publish to Kafka | Dual write: a crash between them loses the event |
| **B.** Publish to Kafka only, and let a consumer write Postgres later | Priya clicks "Approve", refreshes, and it still says "not approved" (the write hasn't arrived). Worse: the **approval-limit check** and "is this invoice already paid?" need the **current** state, and it's not in the database yet. Two people could apply the same payment twice |
| **C.** Make Kafka the **only** source of truth (pure "event sourcing") | You'd rebuild a database on top of Kafka: queries, RLS tenant isolation, and transactions for money. Huge effort, and RLS (our biggest safety rule) stops working |

**Outbox + Kafka keeps the best of both:**
```
Postgres (truth, transactions, RLS)      Kafka (fan-out, replay, many readers)
   approval + audit + outbox row  ──▶  Debezium  ──▶  topic  ──▶  ERP writer
            ONE transaction                                   ├─▶ audit
                                                              ├─▶ notifications
                                                              └─▶ analytics / lakehouse
```
- **Postgres** decides **what is true**, atomically.
- **Kafka** spreads that truth to **many readers**, independently, with replay.
- The **outbox + Debezium** is the bridge that can't lose or invent messages.

**Interview line:** *"Kafka alone means a dual write between my database and the broker. The outbox makes the state change and the event one atomic commit, and Debezium tails the WAL into Kafka for fan-out and replay. Postgres stays the system of record."*

---

## 8. Yes: we build both, and switch with one setting

| Where | `EVENTS_BACKEND` | Delivery | Why |
|---|---|---|---|
| Laptop, `core` profile (daily work) | `postgres` | Outbox + poller | Fits in 8 GB, simple |
| Laptop, `events` profile (milestone 5) | `kafka` | Outbox + Debezium + Kafka | Learn and test the real thing (~3.5 GB) |
| Cloud (milestone 6) | `kafka` | Outbox + Debezium + Kafka (Strimzi, 3 brokers) | Production setup |
| A small BYOC customer who doesn't want Kafka | `postgres` | Outbox + poller | Less to run in their cloud |

The **outbox is always there**. Only the waiter changes. The consumer handler code is the same in both modes.

**And for interviews, it's not just "Kafka to show off".** Phase 7.5 **measures** the crossover: at what events per second does the poller fall behind? Then you can say: *"Below X events/sec the poller is enough and simpler; above that, Kafka. Here's my chart."* An interviewer can't argue with your own measured number. That's what makes it senior instead of resume padding.

---

## 9. The saga pattern: a business process across several systems

The outbox solves "tell everyone **this one thing** happened". A **saga** solves a different problem: **a multi-step business process where each step is in a different system**, and you can't wrap them all in one transaction.

### Our real example: Omar approves a dispute
TechMart's 12 broken laptops. Omar approves the 50% goodwill credit note of AED 14,286 (lesson 03, chapter 6). Now **three** systems must change:

| Step | System | Can it fail? | Can it be undone? |
|---|---|---|---|
| 1. Save the credit note + approval + audit + outbox event | **Our Postgres** (one local transaction) | Rarely | Yes (void it) |
| 2. Create the credit note in the ERP | **Odoo** (over the network) | Yes: Odoo down, accounting period locked, invoice already closed | Yes (cancel it in Odoo) |
| 3. Send the reply email to TechMart | **Gmail** | Yes | **No.** You can't unsend an email |

There's no single transaction covering Postgres + Odoo + Gmail. So a saga says:
> **Do each step as its own small local transaction. If a later step fails for good, run "compensating actions" that undo the earlier steps, in reverse order.**

```
Step 1 (our DB) ✅ ──▶ Step 2 (Odoo) ❌ fails permanently: "period locked"
                          │
                          ▼  compensate
           Undo step 1: mark our credit note VOID + audit entry
           + reopen the dispute task for Omar with the reason
```

> **"Fails permanently" vs "fails temporarily"** (added after your doubt): Odoo being **down** is temporary, so the saga retries and continues. Odoo being **up and saying NO** ("March is locked") is permanent, so the saga compensates. Memorable example (the Umrah trip) and "why not run Odoo and email in parallel?": see `DOUBTS.md`, doubts 11 and 12.

### Two important rules
1. **Put the step that can't be undone LAST.** The email goes out only after Odoo succeeded. If you sent the email first and Odoo then failed, you'd have promised a credit note that doesn't exist.
2. **Retry before compensating.** Odoo being down for 5 minutes is not "failed for good". Retry with backoff; compensate only on permanent errors.

### Two ways to run a saga
| Style | How | Like |
|---|---|---|
| **Choreography** | No boss. Each service listens for events and reacts: "credit note created" → the ERP service acts → emits "ERP updated" → the email service acts… | Dancers who each know their next move from the music |
| **Orchestration** | One **coordinator** runs the steps in order and handles failures and compensations | A conductor leading an orchestra |

**We use orchestration, with Temporal as the conductor** (ADR-005). The `DisputeTriage` workflow is literally:
```python
await save_credit_note()                 # step 1
try:
    await create_credit_note_in_odoo()   # step 2 (Temporal retries automatically)
except PermanentError as e:
    await void_credit_note(reason=e)     # compensation
    await reopen_task_for_controller(e)
    return
await send_reply_email()                 # step 3: irreversible, so last
```
Temporal remembers which steps finished. If the worker crashes between step 2 and 3, it resumes at step 3; it doesn't redo step 2.

> **As built in 3.7 (what the code really does; BLUEPRINT §9.4 "As built in 3.7"):**
> - The saga is its own workflow, **`CreditNoteSaga`** (`{t}:creditnote:{dispute id}`), a child that `DisputeTriage` starts after the approval and waits for. The order is: credit note in the ERP (ref = the dispute number, looked up first) → the e-invoice status (no ASP yet: recorded and skipped) → resolve the dispute (outbox `ar.credit_note.issued` + `ar.dispute.resolved`) → draft the reply (a fixed template, no model) → wait for a person to approve the reply → **send the email last**.
> - **We never reverse a credit note automatically**, so the "cancel it in Odoo" in the table above is never done by code. If Odoo **says no** before creating anything, there is nothing to undo: our row becomes `cancelled`, the dispute goes back to `recommended` and a person decides again. If Odoo **stays down** (all 10 retries failed), we can't know whether it created the credit note, so the dispute goes to `needs_manual_action` with a task that names the reference to look up. A failure **after** Odoo created it gets the same kind of task, holding the ERP's id and number. Reversing a numbered legal document is an accounting decision, so a person makes it.
> - Worked example: D-2026-0001, AED 2,400 on INV-2026-0076 (Al Noor). Priya approves → credit note `RINV/2026/00001` in Odoo → dispute resolved, invoice open 24,085 → 21,685 → Arabic reply drafted to Aisha (she wrote in Arabic) → Noura approves it → it is sent, once.

**Why orchestration and not choreography for this?**
- With choreography, the business flow is **scattered across many listeners**. Nobody can see "where is Omar's dispute right now?", and compensation logic gets messy.
- With Temporal, the flow is **one readable function** with a visible history. Auditors and debuggers love it.

### So how do saga and outbox fit together?
They do different jobs and work **together**:

| | Saga (Temporal) | Outbox (+ Kafka) |
|---|---|---|
| Solves | "Do steps A → B → C across systems, undo if needed" | "Tell everyone, reliably, that X happened" |
| Direction | One conductor driving specific steps | Broadcast to whoever is listening |
| Example | Dispute approval: DB → Odoo → email | "Credit note issued" → audit, dashboard, analytics, collections |

Step 1 of the saga writes the outbox row in its local transaction. So when people say "**saga + outbox**", they mean: **each saga step commits its data and its event together (outbox), and the saga coordinates the steps and the compensations.**

---

## 10. Everything together: one payment, end to end

```
 1. Bank file arrives → BankStatementIngest workflow (Temporal) parses it
 2. CashApplication workflow matches line 991 → INV-2026-0045 (confidence 0.97)
 3. Amount > Priya's limit → waits for Omar's approval (Temporal signal)
 4. Omar clicks Approve → API checks role + limit (RLS: tenant = zayan)
 5. ONE Postgres transaction:
       payment_allocations = applied
       approvals row (Omar, 10:42)
       audit_log row (hash-chained)
       outbox row: ar.payment.applied
 6. Delivery:
       laptop core → poller picks the row within 0.5 s
       events/cloud → Debezium sees it in the WAL → Kafka topic ar.payment.applied
                      (key = zayan:INV-2026-0045)
 7. Consumers, independently, each with an inbox check:
       erp-writer    → marks INV-2026-0045 paid in Odoo (retries; DLQ if poison)
       collections   → signals the CollectionCase workflow: "paid, stop reminders"
       notifications → CFO dashboard updates live (SSE)
       analytics     → DSO recalculated; event lands in the lakehouse
```

If you can draw this on a whiteboard and explain each arrow, you're ready for the event-driven part of a senior backend interview.

---

## 11. Words you learned

| Word | Simple meaning |
|---|---|
| Event | A fact: "X happened", past tense, never changes |
| Dual-write problem | Writing to two systems where one can fail, so they disagree |
| Atomic / transaction | All of it happens, or none of it |
| Outbox (pattern) | A table in our own DB; the event is saved in the same transaction as the change |
| Poller | Our code checking the outbox for new rows every half second |
| `SKIP LOCKED` | Lets several pollers work without grabbing the same rows |
| WAL | Postgres's diary of every change |
| CDC | Change Data Capture: reading the database's diary to see changes |
| Debezium | Open-source CDC tool that publishes DB changes to Kafka |
| Kafka Connect | The framework Debezium runs inside |
| Replication slot | Postgres's bookmark of how far Debezium has read the diary |
| Kafka | A durable, ordered event log that many readers read independently |
| Topic / partition / offset | Newspaper / lane / page number (bookmark) |
| Key | Decides the partition; same key = kept in order |
| Consumer group | A team of readers; each group gets every event |
| Retention | How long Kafka keeps events (default 7 days) |
| At-least-once | A message may arrive twice, never zero times |
| Idempotent consumer | Handles duplicates safely (our `inbox` table) |
| DLQ | Dead-letter queue: where poison messages go so others aren't blocked |
| Saga | A multi-step process across systems, undone by compensations on failure |
| Compensation | The "undo" action for a completed step |
| Orchestration / choreography | One conductor runs the steps / each service reacts to events |
| System of record | The place that holds the official truth (for us, Postgres) |

---

## 12. Check yourself

1. Is the outbox a product, a separate database, or a table? What two things are written in the same transaction?
2. Explain the dual-write problem with "payment applied → Odoo", in 3 sentences.
3. What's the difference between the poller and Debezium? When would you choose each?
4. What can go wrong if Debezium is down for 3 days? (Hint: the diary.)
5. Does Kafka keep events forever? Where does our long-term history actually live?
6. Why must every consumer be idempotent? How does the `inbox` table do it?
7. Give the three "Kafka only" options and what each one breaks.
8. In the dispute saga, why is "send email" the last step? What's the compensation if Odoo fails permanently?
9. Saga vs outbox: which problem does each solve?

**Back to the course:** next is lesson 05b (cloud architecture), then lesson 06 (the tech stack).
