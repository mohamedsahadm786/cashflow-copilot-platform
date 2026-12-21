# START_HERE.md — How to (re)start a session on this project

> This file is for **a new chat session** (a new Claude Code conversation, or any other assistant). It tells it what to read and in which order, so it gets the full context in a few minutes and **continues from the checkpoint** instead of redoing finished work.

---

## 1. The prompt to paste into a new session

Claude Code reads `CLAUDE.md` by itself, and `CLAUDE.md` points here. If you want to be sure, paste this as your first message:

```text
We are continuing the Cashflow Copilot project in this repo (a new chat; the last one filled up).
Repo: GitHub mohamedsahadm786/cashflow-copilot-platform (PUBLIC for CI minutes; make it private
again after the competition). Everything is saved in the repo.
0. First: a read-only RAM check in ONE line (assume >= 3 GB usable even if it shows ~1 GB; never
   stop or shrink scope because it looks low).
1. Read, in order: START_HERE.md; CHECKPOINT.md (the "Now" table, PINNED, the phase tracker and
   the hand-off "21–22 Dec 2026: the live session with a second company — READ THIS FIRST" with
   the next fix list and how the session ran); CLAUDE.md; docs/learn/HOW_TO_TEACH_ME.md;
   docs/BUILD_LOG.md #074–#076; the end of progress.md; docs/competition/06_PROOF_TRACKER.md
   (only ✅ rows may be claimed); docs/runbooks/aws.md §10–12 + §11b; ADR-042..045.
2. Check against the repo: git log --oneline -10, git status, branch, open PRs (merge any green
   one: squash, delete branch). The repo wins if anything disagrees: tell me.
3. Report in at most 8 lines: milestone/phase, last finished step, exact next fix-list item,
   what's waiting on me, any mismatch.

WHERE WE ARE: M1–M5 done; M6 6.1–6.6d + fix lists 1–2 done; semantic search ON; staff MFA on.
22 Dec: live on EKS with a second company end to end (BUILD_LOG #076). NEXT: fix list part 3
(P1-11 credit ≠ payment in MCP/UI, P2-17 per-company invoice numbering, P2-18 contacts + held
e-mails, P3-25 EKS metrics add-on), then one session for the AI payment reminder by Gmail + the
2-min video, the mentor (book by 29 Dec), deck + 6-min pitch, submit before 4 Jan 2027 23:59 GST.

AI CREDIT: OpenRouter key in .env; put LLM_GLOBAL_PRIMARY=openrouter on every record command
(.env has it EMPTY); AI spend for evals/demos is pre-approved — tell me the real cost after.

HOW WE WORK (keep exactly): plan + values WITH real references → my OK → build (helper agent for
big items) → PR via gh REST (JSON body from a FILE) → green CI (by head_sha; never cancel; rerun a
flaky job only after the run ends) → merge (squash, delete branch) → docs (BUILD_LOG, proof
tracker with honest caveats, INTERVIEW_PREP, CHECKPOINT, progress, DOUBTS). Use common sense for
limits whose reason is gone; ask only for money, security or product decisions. AWS only via
`gh workflow run aws-apply.yml`; up/down need MY Approve (send the link, state the money);
destroy after every session; cost-check after. Guide me click by click, one step per reply, as a
NEW CUSTOMER. Repo is public: no real e-mails, account IDs, keys or local paths in commits. Short,
simple English; warn me when about 50k context is left.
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
