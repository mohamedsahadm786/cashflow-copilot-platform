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
1. Read, in order: START_HERE.md; CHECKPOINT.md (the "Now" table, 📌 PINNED, the phase tracker and
   the hand-off "19 Dec 2026: the full live A-to-Z — READ THIS FIRST", incl. the 22-item FIX LIST
   and how a live session runs); CLAUDE.md; docs/learn/HOW_TO_TEACH_ME.md; docs/BUILD_LOG.md
   #070–#074 (6.6 live, 6.6c onboarding, 6.6d reset + Gmail sender, the 19 Dec A-to-Z, the fix
   log); the end of progress.md; docs/competition/06_PROOF_TRACKER.md (only ✅ rows may be
   claimed); docs/runbooks/aws.md §10–12 + §11b; ADR-042, ADR-043.
2. Check against the repo: git log --oneline -10, git status, branch, open PRs (merge any green
   one: squash, delete branch; a helm-events memory failure on an old branch → update it from
   main). The repo wins if anything disagrees: tell me.
3. Report in at most 8 lines: milestone/phase, last finished step, exact next fix-list item,
   what's waiting on me, any mismatch.

WHERE WE ARE: M1–M5 done; M6 6.1–6.6d done and proven LIVE on AWS EKS (19 Dec): a new company
onboarded from the UI, invites + password reset by e-mail, Odoo/Salesforce/Gmail connected in
Settings, live AI match, a dispute → credit note in the real Odoo → reply sent by real Gmail,
Claude.ai connector. 20 Dec night: fix list P1-01..P1-08 + P3-18 done (#130–#136, BUILD_LOG
#074). AWS: demo env destroyed, bootstrap only. NEXT: the fix list from P1-09 (MCP names the
company), P1-10 (rename the Salesforce org user: my real name shows), then P2-11 contract/policy
upload (plan + values first), P2-12..16, P3; then one live session + the 2-min video, the mentor
(Full Stack + Business path), deck + 6-min pitch, submit before 4 Jan 2027 23:59 GST.
Waiting on me: decide P1-03 (I chose "no change" for security unless I say otherwise).

AI CREDIT: OpenRouter key in .env (LLM_GLOBAL_PRIMARY=openrouter), $95.57 left on 19 Dec; AI spend
for evals/demos is pre-approved — tell me the real cost after.

HOW WE WORK (keep exactly):
- Plan + values WITH real references → my OK → build (a helper agent for big items, directly
  for small fixes) → PR via gh REST (JSON body from a FILE, never inline shell strings) → green
  CI (check runs by head_sha; never cancel; rerun a flaky job only after the run ends) → merge
  (squash, delete branch) → docs (BUILD_LOG, proof tracker with honest caveats, INTERVIEW_PREP,
  CHECKPOINT, progress; every question I ask → docs/learn/DOUBTS.md).
- Fix list: one item per PR; build the next while CI runs; a rolling docs branch for the log.
- AWS only via `gh workflow run aws-apply.yml` (plan|up|down|cost-check|secrets|diagnose|resync);
  up/down/secrets/diagnose/resync wait for MY Approve — send the run link; state the money and
  the remaining credit; destroy after every session; cost-check after.
- Demos/proofs use the REAL system; after UI/cloud work guide me click by click, one step per
  reply, thinking like a NEW CUSTOMER (never assume AWS/GCP knowledge); I send screenshot paths.
- Privacy: the repo is public — no real e-mails, account IDs, keys, local paths in commits.
  Everything stays as .md in the repo (no claude.ai artifacts). Never state a value (limits,
  file paths, prices) without reading it first.
- Short, simple English; few tool calls; warn me when about 50k context is left.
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
