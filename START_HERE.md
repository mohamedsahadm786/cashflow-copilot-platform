# START_HERE.md — How to (re)start a session on this project

> This file is for **a new chat session** (a new Claude Code conversation, or any other assistant). It tells it what to read and in which order, so it gets the full context in a few minutes and **continues from the checkpoint** instead of redoing finished work.

---

## 1. The prompt to paste into a new session

Claude Code reads `CLAUDE.md` by itself, and `CLAUDE.md` points here. If you want to be sure, paste this as your first message:

```text
We are continuing the Cashflow Copilot project in this repo (a new chat; the last one filled up).
0. **First, before reading anything else: check the laptop's RAM** (PowerShell, read-only:
   free RAM, Claude/`node.exe`/VS Code/Docker processes) and tell me in 3 lines whether there
   is room for what the next step needs (the demo needs ~1.6-1.8 GB free; I want 2.3 GB+).
1. Read START_HERE.md and follow its read order: CHECKPOINT.md (incl. the 📌 PINNED list and the
   "Session hand-off" section: what the last session did, how to run things, gotchas),
   CLAUDE.md, docs/learn/HOW_TO_TEACH_ME.md, the last 3 entries of docs/BUILD_LOG.md,
   BUILD_GUIDE Part A + the next phase's steps, and the BLUEPRINT sections that phase touches.
2. Check CHECKPOINT.md against the repo (git log -10, git status, the folders). If they
   disagree, the repo wins: tell me and fix the checkpoint.
3. Then report in at most 8 lines, plain English, a table is fine: the milestone and phase,
   the last finished step, the exact next step, what's waiting on me (pinned items, exams),
   which Docker services the next step needs, and any mismatch you found.
4. Rules: never redo finished steps; one heavy process at a time (8 GB laptop); PR + green
   CI before merge; update CHECKPOINT after every step and the docs after every phase;
   teach me the HOW_TO_TEACH_ME way; everything stays as .md in this repo (no artifacts).
5. Don't install anything or start coding until I say go.
6. Be quick: short answers, few tool calls, small processes one at a time, nothing left
   running in the background. I'm waiting to start other work.
```

---

## 2. Read order (a new session reads these, in this order)

| # | File | Why | Time |
|---|---|---|---|
| 1 | `CHECKPOINT.md` | **Where we are, what's next, what's waiting** | 1 min |
| 2 | `CLAUDE.md` | Rules: who the user is, how to teach, hard constraints | 2 min |
| 2b | `docs/learn/HOW_TO_TEACH_ME.md` | **How to explain anything to the user** (one fake-value example traced end to end). Model: Doubt 40 | 2 min |
| 3 | The last 2–3 entries of `docs/BUILD_LOG.md` | How the latest steps went, problems, decisions | 2 min |
| 4 | `docs/BUILD_GUIDE.md`: Part A + the current phase's steps | How we work + exactly what to do next | 3 min |
| 5 | `docs/BLUEPRINT.md`: the sections the current phase touches | The exact spec to build | as needed |
| 6 | `systemdesign.md` | The big-picture map | 3 min |
| 7 | `docs/DECISIONS.md` | Why each big choice was made | when a "why" comes up |
| 8 | `progress.md` | Session-by-session history (incl. the teaching phase) | skim |

**Only when needed:** `docs/CONCEPT.md` (the product), `docs/BUILD_PLAN.md` (all phases + Track B), `TOOLS.md` (stack and pinned versions), `STRUCTURE.md` (folder layout), `docs/learn/` (the course; `05c` is the full one-day trace), `docs/learn/DOUBTS.md` (every question the user asked, with answers), `docs/RESEARCH_2026-11.md` (the market evidence).

---

## 3. Which file holds what (so nothing gets written twice)

| Question | File |
|---|---|
| Where are we? What's next? | `CHECKPOINT.md` |
| How did each step go? Problems and fixes? | `docs/BUILD_LOG.md` |
| What did each session do? (history) | `progress.md` |
| The exact spec (tables, statuses, rules, endpoints…) | `docs/BLUEPRINT.md` |
| The big picture | `systemdesign.md` |
| Why X and not Y? | `docs/DECISIONS.md` (ADRs) |
| Which phases, which proofs? | `docs/BUILD_PLAN.md` |
| How to build and test each phase | `docs/BUILD_GUIDE.md` |
| Tools and versions | `TOOLS.md` |
| Folder layout | `STRUCTURE.md` |
| Interview answers | `docs/INTERVIEW_PREP.md` |
| The user's questions and their answers | `docs/learn/DOUBTS.md` |

---

## 4. End-of-session checklist (do this before a session ends or the context fills up)

1. **`CHECKPOINT.md`:** the current phase and step, the exact next step, what is waiting on the user, the environment state (what's running, what's installed, any cloud resources **that must be destroyed**).
2. **`docs/BUILD_LOG.md`:** an entry for every finished phase or solved problem.
3. **`progress.md`:** 2–5 lines for the session.
4. **Commit** (once git exists): `docs: checkpoint <phase>`, so the bookmark is safe in Git too.
5. **Nothing left running that costs money.** Cloud: `terraform destroy` done? GPU nodes at zero?

**Tip:** when the context window is getting full, ask: *"Update the checkpoint, the log and progress now."* Then start the new chat with the prompt in section 1.

---

## 5. The project in 6 lines (for orientation)

- **Cashflow Copilot:** UAE e-invoicing-native receivables and cash application for mid-market companies.
- **What it does:** reads bank files, ERP invoices, e-invoice statuses and customer emails; AI agents match payments, investigate disputes and draft reminders; **humans approve every action**.
- **Stack:** FastAPI monolith (several processes), Postgres + RLS + pgvector, Redis, Temporal, outbox → Kafka, LLM gateway with UAE residency tiers, React, Helm/ArgoCD on EKS + AKS, Terraform.
- **Goals:** learn senior production engineering, land a 2027 UAE role (FDE/AI/cloud/data/backend), and possibly sell it.
- **The user:** an early-career AI engineer and self-described slow learner. Teach in simple English **the way `docs/learn/HOW_TO_TEACH_ME.md` says** (one worked example traced end to end), and save their questions in `docs/learn/DOUBTS.md`.
- **Hard limits:** Windows, 8 GB RAM, no GPU, Docker Postgres on port 5433, everything stays as `.md` in this repo (no artifacts or cloud docs).
