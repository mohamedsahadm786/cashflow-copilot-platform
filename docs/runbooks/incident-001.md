# Incident 001: an ERP outage turned good payments into dead letters

**Format:** the blameless postmortem of the Google SRE book, chapter 15 "Postmortem Culture:
Learning from Failure" (and its example postmortem, Appendix D): summary, impact, root causes,
trigger, resolution, detection, action items, lessons (what went well, what went wrong, where we
got lucky), timeline. Blameless: it is about the system and the decisions, not a person.

| | |
|---|---|
| **Date** | 2 Dec 2026 |
| **Status** | Resolved on the branch (fix `f87419b`); action 6 built in 6.2b (Kubernetes), proof in CI `helm-events`; actions 5 and 7 open |
| **Environment** | Laptop, `events` profile: 1 Kafka broker (RF 1), Debezium/Connect, 3 consumers in one process, the fake corpus ERP; **a chaos drill with synthetic traffic, not production**. No real customer data, no money moved |
| **Found by** | `make chaos-drill`, scenario 4 (`docs/proofs/5.5/chaos_drill_1_before_fix.txt`) |

## Summary
The tenant's ERP was made unavailable for 2 minutes (every call answered as a 5xx would) while
a payment was applied every 4 s. The Kafka erp-writer did what phase 5.3 designed: it retried
each payment in place for ~31 s, then sent it to its dead-letter topic so the partition could
move on. Under a **dependency** outage that design turned **5 good payments** into dead letters,
opened **5 tasks**, and needed **5 manual replays**, while the payments behind them waited anyway.
Nothing was lost or doubled. The fix: a circuit breaker per dependency; while it is open the
consumer **pauses** and the payments wait in Kafka. Re-run after the fix: **0** dead letters,
0 tasks, 36/36 payments registered once, the consumer resumed 9 s after the ERP returned.

## Impact
- 5 of 36 payments (14 %) reached the ERP only after a person replayed them (`make dlq-replay`,
  one by one, oldest first); 5 `manual_action` tasks for a tenant admin.
- The replays arrive **out of order** for their invoices (after later events of the same items).
- Consumer lag peaked at 25 messages; the other 31 payments were registered within 16 s of the
  ERP's return. Audit, Temporal signals and collections (the other two consumers) unaffected.
- At production volume (a payment per second) the same outage would dead-letter ~4 payments a
  minute per consumer: a 30-minute ERP maintenance window = ~120 tasks and replays.

## Root causes
1. **The retry policy could not tell "this message is bad" from "the system it calls is down".**
   ADR-034 (5.3) bounded in-place retries at ~31 s and then dead-lettered, for every transient
   error, to keep one bad message from blocking its partition. For a down ERP every message is
   equally stuck, so dead-lettering one only moves the wait to the next one, and adds a person.
2. **The consequence was written down but not measured.** ADR-034's consequences said "a
   dependency outage longer than ~31 s sends its partition's messages to the DLQ one by one"
   and its review trigger named the chaos drill. Reading it, it sounded acceptable; measured, it
   was a task per payment.

## Trigger
The drill's dev-only fault `CASHFLOW_KAFKA_FAULT=erp_down_file:<path>`: while the file existed,
opening the ERP connector raised `TransientConnectorError` (as a 5xx or a timeout does).

## Resolution
- **During the drill:** each dead letter replayed with `make dlq-replay` (5.3 runbook section 8);
  36/36 registered once (inbox + the ERP's lookup by event id).
- **Fix (`f87419b`, ADR-034 amendment, BLUEPRINT 10.5):** `events/dependencies.py` attributes
  errors to the ERP, Temporal or Postgres; each has a circuit breaker per consumer (open after 3
  consecutive failures, probe every 15 s). Open → `pause()` all assigned partitions while still
  polling, hold the message in hand, don't count these failures toward its 6 attempts, retry it
  every 15 s; success → `resume()`. Poison, permanent and invalid-payload messages still go to the
  DLQ at once; unattributed transient errors keep the 5.3 road. 11 unit tests
  (`test_consumer_breaker.py`), then the same scenario live (run 2).

## Detection
The drill's check "no good event dead-lettered by a dependency outage" FAILED (5) and its
backlog series showed the shape: `22s:3 … 130s:30` then `141s:5` (5 left, all in the DLQ). In
production the signals would have been: DLQ messages per minute, `manual_action` tasks with
`dlq_key`, consumer lag. **Gap:** we have no alert on any of them yet (M6 observability).

## Action items
| # | Action | Type | Owner | Status |
|---|---|---|---|---|
| 1 | Pause on a dependency's open breaker instead of dead-lettering | mitigate | us | ✅ `f87419b` |
| 2 | Re-run the scenario after the fix and keep both outputs | verify | us | ✅ `docs/proofs/5.5/` |
| 3 | ADR-034 amendment, BLUEPRINT 10.5, runbook events-kafka.md section 10 | document | us | ✅ this branch |
| 4 | The 5.3 proof's replay step uses an unattributed error (the ERP outage no longer dead-letters) | fix | us | ✅ `f87419b` |
| 5 | Alerts: consumer paused > 10 min; lag growing 5 min; DLQ messages > 0 per hour; slot `active = f` > 2 min | detect | us | ⬜ M6 (6.6b observability) |
| 6 | Liveness for Kafka Connect: restart it when the connector isn't RUNNING or the slot is inactive while Connect is up (found by scenario 1, below) | mitigate | us | 🔄 built in 6.2b (ADR-038), branch `feat/m6-6.2b-kafka`: Strimzi Connect probes + KafkaConnector `autoRestart` (FAILED) + the **Connect watchdog** (`cashflow.events.connect_watchdog`: connector + tasks RUNNING **and** the slot active, unhealthy 90 s → the Connect pod restarted, 300 s cooldown; `/readyz` 503 while unhealthy; `checks cdc` as a helm test). Proof: `make k3d-events-proof` step (d) (broker killed → connector RUNNING with no person, the outage's event delivered once), CI job `helm-events`: ✅ once that run is green. Laptop Compose: still runbook section 12 |
| 7 | A way to move one message that fails transiently on its own past a paused consumer (today: an offset reset by hand, runbook section 10) | tooling | us | ⬜ when it first happens |

## Lessons learned
**What went well**
- Nothing was lost and nothing was doubled, in any scenario: the inbox + offset-after-commit design
  of 5.3 held under a killed broker, a killed consumer (100 payments, 0 doubles), a Connect restart
  and a slot gap.
- The DLQ did its job as designed: original bytes, headers, one task per message, replay to the
  original partition (the Java-compatible partitioner from 5.3) and audited.
- The drill measured before we changed anything, so the fix has a before/after.

**What went wrong**
- A policy designed for bad messages was applied to a down system (root cause 1).
- A known consequence sat in an ADR untested for a day (root cause 2).
- **Second finding (scenario 1, run 1):** after the broker was killed for 60 s, Kafka Connect lost
  its group coordinator after 3 s, revoked the Debezium task, could not stop it cleanly
  ("Connector 'cashflow-outbox' failed to properly shut down, has become unresponsive"), and after
  the broker came back left the connector `UNASSIGNED` while the task still showed `RUNNING`. The
  slot was inactive and 38 payments sat in the outbox for 3 minutes. A REST restart did not help;
  `docker restart cashflow-connect-1` did, and all 50 drained with no loss or double. Over four
  broker kills (runs 1–3) Connect stayed stuck **twice** and recovered by itself twice
  (`docs/proofs/5.5/chaos_drill_3_broker_x2.txt`): intermittent and frequent. The status API
  can't be trusted alone (it showed the task RUNNING); the slot's `active` flag can.

**Where we got lucky**
- The outage was injected at the connector boundary of a fake ERP: a real Odoo that half-answers
  (accepts the payment, then times out) relies on the ERP's lookup by `ref = event_id` to stay
  single; it is tested (2.3d) but was not part of this drill.
- One broker: with three, a single broker's death would not have cost Connect its coordinator,
  and we might not have seen finding 2 until production.
- Low volume: 36 payments; at production volume the same 2 minutes would have produced the same
  ~5 dead letters per consumer but behind a much larger lag.

## Timeline (UTC, 2 Dec 2026; run 1 = before the fix, run 2 = after)
| Time | Event |
|---|---|
| 16:56:43 | Run 1, scenario 1: broker killed (SIGKILL) with 13 of 50 payments made |
| 16:56:45 | Connect: "Broker coordinator was unreachable for 3000ms. Revoking previous assignment" |
| 16:56:50 | Connect: the connector "failed to properly shut down, has become unresponsive" |
| 16:57:43 / 16:57:58 | Broker started / answering; backlog stays at 38, slot `active = f` |
| 17:00:34 | REST `POST /connectors/cashflow-outbox/restart?includeTasks=true`: no effect (UNASSIGNED) |
| 17:00:54 | `docker restart cashflow-connect-1`; RUNNING at 17:01:05 |
| 17:01:20 | All 50 payments handled by the 3 consumers; 0 lost, 0 doubled |
| 17:02:23 | Run 1, scenario 4: a payment every 4 s starts |
| **17:02:33** | **ERP down** |
| 17:02:36 | First failure: "kafka message failed: retrying in place" (attempt 1) |
| **17:02:58** | **First payment dead-lettered** (6 attempts, `TransientConnectorError`) + task |
| 17:03:19, 17:03:46, 17:04:14, 17:04:31 | Payments 2–5 dead-lettered (one every ~20–27 s) |
| 17:04:33 | ERP back; the 31 waiting payments registered by 17:04:49 |
| 17:05:04 | The 5 replayed (`make dlq-replay`, oldest first) → 36/36 registered once |
| — | Fix written and unit-tested (`f87419b`) |
| 17:14:08 | Run 2, scenario 4: the same traffic |
| 17:14:18 | ERP down |
| 17:14:22.959 | "consumer paused: dependency down" (`erp`), 3rd failure of the first payment |
| 17:16:18 | ERP back |
| 17:16:27.080 | Probe succeeds: "consumer resumed", paused 124.1 s |
| 17:16:33 | All 36 registered once; **0** dead letters, **0** tasks; lag peak 32, drained in ~15 s |

## Supporting evidence (the other scenarios, both runs; `docs/proofs/5.5/`)
| Scenario | Run 1 (before) | Run 2 (after) |
|---|---|---|
| 1. Broker killed 60 s, 50 payments | no loss, no doubles; WAL held ≤ 1.45 MB; **stuck until a manual Connect restart** (drained 216.6 s after the broker came back) | no loss, no doubles; recovered by itself, drained 33.0 s after the broker came back; lag peak 38; WAL held ≤ 1.21 MB |
| 2. 5 poison (3 unreadable, 2 schema-invalid) in 40 payments | 5 per consumer DLQ, 5 tasks, lag peak 1 | the same |
| 3. Consumer killed (`taskkill /F /T`) mid-burst of 100 | 48 handled before the kill; 100 effects, 0 doubles, recovered in 13.6 s | 39 before; 100 effects, 0 doubles, 13.1 s |
| 4. ERP down 2 min, 36 payments | **5 dead-lettered, 5 tasks, 5 replays** | **0, 0, 0**; paused 124.1 s |
| 5. Connect stopped 20 s, slot intact, 30 payments | no loss, no doubles; 0 re-published copies; WAL held 0.43 MB | the same (0.42 MB) |
| 6. Slot gap (10 payments with no slot) + `make outbox-backfill` | the gap real; backfilled → 10 registered once; a second backfill → still 10 (the drill's own count check was wrong) | 3/3 |

Run 3 (two more broker kills, after the fix): the first stuck (UNASSIGNED/RUNNING, slot inactive, backlog 38 at 120 s → the drill restarted Connect → drained 152.3 s after the broker's return), the second recovered by itself (44.1 s). 0 lost, 0 doubled in all four kills. WAL held by the slot ≤ 3.45 MB in every run (cap 1 GB).
