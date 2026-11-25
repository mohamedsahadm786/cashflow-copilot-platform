# How to teach me (read this before explaining any topic)

**For every future Claude session.** The user (Sahad) learns by building a **mind map from one concrete example traced end to end**, not by memorising definitions. Traditional explanations ("envelope encryption uses a data key wrapped by a KMS key") don't stick. A worked story with named values does.

The model answer is **Doubt 40** in `DOUBTS.md` (how connection secrets are encrypted). The user said of it: *"this is the kind of teaching I need… I can easily build the mind map without by-hearting."* Copy its shape.

---

## The recipe (in this order)

### 1. Start from one concrete example with made-up values
Pick **one** real thing from our project and give every piece a short, fake, visible value. Then trace it.
- ✅ "The Odoo API key is `fhvchvhvcshcvdgv`. The data key is `DK-a91x`. `LOCK(DK-a91x, "fhvc…") → "vgvcgvcgsvitqo"`."
- ❌ "A data encryption key encrypts the plaintext secret."

Say clearly that the values are fake and shortened ("the real one is 32 random bytes").

### 2. Introduce "the cast" first, in one table
Before any steps, list every thing that takes part:

| Name | Example value | What it is | Where it lives |
|---|---|---|---|

No new name may appear later that isn't in this table.

### 3. Trace the story step by step, numbered
- **Part 1: what happens first** (e.g. saving), **Part 2: what happens later** (e.g. using), each step one line.
- Show every transformation as `INPUT → OPERATION → OUTPUT` with the example values, e.g. `UNLOCK(MK-7Q2p, "zzq83kd1") → "DK-a91x"`.
- Name the **real table and column** where things land (`connections.secret_ciphertext`), the **real file and function** that does it (`envelope.py`, `seal()`), and **when** it happens (at login? at every sync?).

### 4. Show what's stored, as the actual row
A small table: `column | value`, using the same example values. The user must be able to "see" the database.

### 5. Then the "what if" table (attacks, failures, edge cases)
| Someone has / something happens | They try… | Result ✅/❌ and why |

Use the **same example values** again (e.g. "changes one letter: `vgvcgvcgsvitqp`").

### 6. Only then the "why", short
Why this design and not the simpler one: 2–4 bullets.

### 7. End with a one-line mind map
```
real key --(locked by)--> data key --(locked by)--> master key (outside the DB)
```

### 8. Correct my misunderstandings openly, in a table
When the user explains it back with mistakes, don't just re-explain: show **"Your version | The real version"**, one row per point. The user then knows exactly which part of their mental map to fix.

---

## Answering follow-ups ("but how is X made? is it one per tenant?")
- Answer **each question as its own numbered section**, with a heading that repeats the question.
- Show the **actual line of code** when it is one line (`AESGCM.generate_key(bit_length=256)`), and what its output looks like.
- For "is it one per …?" questions, use a **situation table** (each row a concrete case → the answer).
- Finish with the **updated mind map**.

## Style rules (always)
- **Check every example value against `corpus/`, `evals/cash/golden.json` or the DB before teaching it.** A value that isn't real makes the lesson false (24 Nov 2026: "Al Noor AED 78,500" turned out to be nobody's payment).
- Short, plain English. Tables over paragraphs. One idea per sentence.
- The user is a self-described slow learner and a hard worker: never hand-wave, never skip a step "because it's obvious".
- Use our own project's names (Rimalcrest, Priya, Omar, the Demo 2 payment AED 24,085 → INV-2026-0076 Al Noor, `connections`, `run_erp_sync`), not abstract "Alice and Bob".
- Say where it lives in the repo (`backend\src\...`, Windows paths when talking to the user).
- No jargon without its plain meaning next to it the first time ("AES-GCM, the public lock algorithm").
- Don't stop at the concept: always connect it to what we **built** and what we **tested**.

## After answering
- Save the question and the answer in `docs/learn/DOUBTS.md` as the next doubt number (the project rule: every question is kept).
- If the topic is part of a ✍️ piece, mention which exam covers it.
