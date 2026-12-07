# Runbook: the `events` profile (Kafka + Debezium 5.2, consumers + DLQ 5.3, schemas 5.4, chaos drill 5.5)

> **On Kubernetes (6.2b, ADR-038):** the same road runs under Strimzi: `docs/runbooks/k3d-events.md`.
> Differences from this Compose profile: one TLS + SCRAM-SHA-512 listener (no plaintext), a Kafka
> user per process with least-privilege ACLs, topics and users as code (KafkaTopic / KafkaUser;
> consumers never create topics: `KAFKA_CREATE_TOPICS=false`), our own Connect image
> (`cashflow-connect`), the connector as a KafkaConnector with `autoRestart`, and the Connect
> watchdog for the incident-001 case (section 12 below is automatic there). The Compose profile
> stays PLAINTEXT on loopback for the laptop; the settings below
> (`KAFKA_SECURITY_PROTOCOL`, `KAFKA_SASL_*`, `KAFKA_SSL_CA_LOCATION`) are unset here.

ADR-033, ADR-034. Kafka mode is **optional**: `core` and every demo run on `EVENTS_BACKEND=postgres`
(the outbox poller). This profile proves the production road: outbox row → WAL → Debezium →
Kafka topic.

| Thing | Value |
|---|---|
| Broker | `apache/kafka:4.3.2`, KRaft combined mode (broker + controller), 1 node, `localhost:9092` (containers: `kafka:19092`), heap 256 MB, container cap 512 MB |
| Connect | `quay.io/debezium/connect:3.7.1.Final` (Kafka Connect 4.3.1 inside), REST `http://localhost:8083`, heap ≤ 320 MB, cap 640 MB |
| Connector | `cashflow-outbox`, from `deploy/compose/debezium/cashflow-outbox.json` |
| Postgres | `wal_level=logical`, `max_slot_wal_keep_size=1GB` (Compose `command`, always on) |
| Slot / publication | `cashflow_outbox` / `cashflow_outbox` (outbox **inserts only**, migration 0026) |
| DB role | `cashflow_debezium`: LOGIN REPLICATION, SELECT on `outbox` only; password `CASHFLOW_DEBEZIUM_PASSWORD` in `.env` |
| Topics | `cashflow.<aggregate_type>` (e.g. `cashflow.invoice`, `cashflow.dispute`), 3 partitions, RF 1; Connect's `_connect_configs`, `_connect_offsets`, `_connect_status`; `__debezium-heartbeat.cashflow` |
| Consumers (5.3) | groups `cashflow.erp-writer`, `cashflow.signaller`, `cashflow.collections`; one process (`make kafka-consumers`), client `confluent-kafka==2.16.2` |
| DLQ topics (5.3) | `cashflow.dlq.<consumer>`, 1 partition each, created by the consumers at start |

## 1. Start

```powershell
make events-up          # stops temporal, s3, redis (RAM); Postgres up (+ one restart the first
                        # time: wal_level); migrations; the debezium role; Kafka + Connect
make debezium-register  # creates/updates the connector (idempotent), waits for RUNNING
```

- **First time only:** Compose recreates the Postgres container because its `command` changed
  (`wal_level` needs a server start). The data volume is kept. If `make events-up` says
  "Postgres is not on wal_level=logical", run `make down` and `make events-up` again.
- Memory measured on 2 Dec 2026 (`docker stats`): Kafka ≈ 355 MB, Connect ≈ 300 MB, Postgres ≈ 55 MB.
  WSL is set to 2 GB (`C:\Users\moham\.wslconfig`): enough for this profile alone.
- `EVENTS_BACKEND` in `.env`: `postgres` (default) = `make events` delivers; `kafka` = `make kafka-consumers`
  delivers (section 7). Each refuses the other's setting, so no event takes both roads.

## 2. Look

```powershell
make kafka-topics                          # topics, partitions, leaders
make kafka-tail TOPIC=cashflow.invoice     # every message: partition, offset, key, headers, value
curl.exe -s http://localhost:8083/connectors/cashflow-outbox/status
make events-kafka-proof                    # the 5.2 proof (its own tenant: kafka-proof)
```

A message: key `{tenant}:{aggregate id}`; headers `id` (= event id), `tenant_id`,
`event_type`, `schema_version` (+ Debezium's `__debezium.context.*`); value = the envelope
`{event_id, event_type, schema_version, tenant_id, occurred_at, partition_key, aggregate_type,
aggregate_id, payload}`.

## 3. The danger: the replication slot pins WAL

While the connector is **stopped or failing**, the slot `cashflow_outbox` keeps every WAL file
from its position on (all databases of the server, not only the outbox). Without a cap the disk
fills and **Postgres stops** for everyone. Our cap: `max_slot_wal_keep_size = 1GB`. Past it
Postgres removes the WAL and marks the slot `lost` (the database keeps running; Kafka mode has a
gap).

Watch it:

```powershell
docker exec cashflow-postgres-1 psql -U postgres -tAc "SELECT slot_name, active, wal_status, pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)) AS retained, pg_size_pretty(safe_wal_size) AS left_before_cap FROM pg_replication_slots"
```

- `active = t`, `wal_status = reserved`, retained a few MB: fine (Debezium confirms every ~10 s:
  heartbeat 10 s, offset flush 10 s).
- `active = f`: Connect is down. Start it (`make events-up`) or, if Kafka mode is over, **drop
  the slot** (below).
- `wal_status = extended`: past `max_wal_size`, still kept. `unreserved`: about to be lost.
  `lost`: re-create (section 5).

In production: alert on retained WAL (e.g. > 512 MB) and on `active = f` for > 5 min.

## 4. Stop

```powershell
make events-down        # removes the Kafka + Connect containers (topics stay in the kafkadata volume)
```

**The slot stays in Postgres and now pins WAL (capped at 1 GB).** If you won't start the
profile again soon, drop it:

```powershell
docker exec cashflow-postgres-1 psql -U postgres -d cashflow -c "SELECT pg_drop_replication_slot('cashflow_outbox')"
```

Next `make debezium-register` creates a new slot (from "now": `snapshot.mode = no_data`, so
outbox rows written while there was no slot are **not** published to Kafka; they are still in
the table).

**But Connect still remembers the old position** (in `_connect_offsets`, in the kafkadata
volume). Found on 2 Dec (5.3): after the slot was dropped, `make debezium-register` failed with
"The connector is trying to read change stream starting at … but this is no longer available on
the server". Reset only the connector's stored offsets (Kafka Connect's offsets API, KIP-875),
keeping the topics:

```powershell
curl.exe -s -X PUT http://localhost:8083/connectors/cashflow-outbox/stop
curl.exe -s -X DELETE http://localhost:8083/connectors/cashflow-outbox/offsets
curl.exe -s -X PUT http://localhost:8083/connectors/cashflow-outbox/resume
make debezium-register        # RUNNING, a new slot from now
```

## 5. Reset (slot lost, or start Kafka mode from scratch)

```powershell
curl.exe -s -X DELETE http://localhost:8083/connectors/cashflow-outbox
docker exec cashflow-postgres-1 psql -U postgres -d cashflow -c "SELECT pg_drop_replication_slot('cashflow_outbox')"
make events-down
docker volume rm cashflow_kafkadata     # all topics and Connect's stored offsets: gone
make events-up
make debezium-register
```

Deleting the connector alone keeps its stored offset (in `_connect_offsets`): a connector
registered again under the same name resumes from it. Drop the slot **and** the Kafka volume
(or rename the connector) for a clean start.

**A gap** (slot lost, or no slot for a while): the rows are still in `outbox` (nothing deletes
them yet). Since 5.5: `make outbox-backfill TENANT=<slug> SINCE=<ISO time with zone>
UNTIL=<…> [DRY=1]` re-publishes that tenant's rows in the range, oldest first, exactly as the
router would (topic, key, headers, envelope; header `backfilled_by`), audited
`events.outbox_backfilled`. Choose the range **wide**: rows that did reach Kafka are skipped by
every inbox. They arrive after newer events of the same items (out of order, like a DLQ replay):
run it as soon as the gap is found. Tested by the drill (scenario 6).

## 6. Switching backends

- **postgres → kafka:** register the connector first, then set `EVENTS_BACKEND=kafka` and stop
  `make events`. Rows the poller never dispatched before the slot existed are not on Kafka.
- **kafka → postgres:** the poller will dispatch every row with `dispatched_at IS NULL`,
  including the ones Debezium already published. Before starting `make events`, mark them:
  ```powershell
  docker exec cashflow-postgres-1 psql -U postgres -d cashflow -c "UPDATE outbox SET dispatched_at = now() WHERE dispatched_at IS NULL AND occurred_at < '<when Kafka mode stopped>'"
  ```
  Consumers use the same `inbox` (same consumer names), so an event that reached a consumer
  through both roads is still handled once.

## 7. Run the consumers (5.3)

```powershell
make events-up; make debezium-register
docker start cashflow-temporal-1      # the signaller and collections consumers signal Temporal
# .env: EVENTS_BACKEND=kafka (and stop `make events` if it runs)
make kafka-consumers                  # all three groups, one process (~120 MB)
make kafka-consumers CONSUMER=erp-writer   # one group (production: one Deployment each)
```

- At start it creates missing topics (source topics 3 partitions, DLQs 1) and logs
  `kafka consumer started` (group, topics, DLQ) then `partitions assigned`.
- Every message logs `kafka message handled` with `outcome` = `done` | `duplicate` (inbox skip)
  | `skipped` (a type this consumer doesn't want) | `dlq`.
- **Stop:** Ctrl+C (or Ctrl+Break / SIGTERM) once = finish the message in hand, commit, leave the
  group. Twice = exit now (the redelivery + the inbox cover it).
- **Lag:** `docker run --rm --network cashflow_default apache/kafka:4.3.2 /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server kafka:19092 --describe --group cashflow.erp-writer`
  (`LAG` = messages not yet committed). In production: alert on lag growing for 5 minutes.

## 8. Read and replay a DLQ

```powershell
make dlq-list CONSUMER=erp-writer                 # offset, origin, event, tenant, error, attempts
make dlq-replay CONSUMER=erp-writer OFFSET=3      # after the cause is fixed
```

- A message lands there when it is **poison** (no tenant header, unreadable JSON, unknown event
  type or schema version) or when the handler **failed permanently** or **6 times** (waits 1, 2, 4,
  8, 16 s). Each also opens one `manual_action` task in its tenant (title "An event could not be
  processed: …", `details.dlq_key = topic:partition:offset`).
- **Before replaying, fix the cause:** deploy the code fix (an unknown event type = this consumer is
  older than the producer), bring the ERP back, or correct the data. A poison message that is still
  poison only comes back to the DLQ.
- Replay re-publishes the original key, value and headers to the original topic (same partition).
  Every group on that topic sees it again; each one's inbox skips it if it already did the work.
  It is **out of order** for its item: check the item's later events first. Audited as
  `events.dlq_replayed` (actor `platform`). A message without a valid tenant can't be replayed.
- Close the task by hand once the replay is processed.

## 9. Crash recovery

- **Consumer killed** (OOM, `kill -9`, laptop sleep): nothing to do. Restart it. The group gives
  its partitions to a member after `session.timeout.ms` (45 s); messages after the last committed
  offset are redelivered; those whose Postgres commit happened are skipped by the inbox
  (`outcome=duplicate`), the others are processed.
- **Kafka down:** the consumers log `kafka consumer error` and keep polling; they continue when it is
  back. A DLQ write that fails is retried, and the partition waits (nothing is lost).
- **Postgres or the ERP down for long:** each message is retried for ~31 s, then dead-lettered with a
  task. After the outage: `make dlq-list`, then replay them in offset order.
- **Reset a group** (re-read history; the inbox keeps effects once):
  `docker run --rm --network cashflow_default apache/kafka:4.3.2 /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server kafka:19092 --group cashflow.erp-writer --topic cashflow.invoice --reset-offsets --to-earliest --execute`
  (the consumers must be stopped).

## 10. A dependency is down: the consumer pauses (5.5, ADR-034 amendment)

Since 5.5 an error that says **the ERP, Temporal or our Postgres is down** counts on that system's
circuit breaker in the consumer (`events/dependencies.py`): 3 in a row → **open** → the consumer
**pauses** its partitions (it keeps polling, so it stays in its group), holds the message in hand
and tries it again every **15 s**. The messages behind it wait **in Kafka** (lag grows), not in the
DLQ, and those failures don't use up the message's 6 attempts. The first success closes the breaker
and consumption resumes. Poison and permanent errors still go to the DLQ at once; errors we can't
attribute to a system keep the 5.3 path (retries ~31 s, then the DLQ).

What you see:
- log `consumer paused: dependency down` (`dependency` = `erp` | `temporal` | `postgres`, the error),
  then `dependency probe` every 15 s, then `consumer resumed` with `paused_s`;
- the group's lag grows while it is paused and drains after (section 7 shows how to read it).

What to do:
- **The system is down:** nothing in Kafka; fix or wait for the system. In production alert on a
  pause longer than **10 minutes** and on lag growing for 5 minutes.
- **Only one message fails** (the ERP answers 503 for one invoice only): the consumer stays paused
  on it. Find it in the log (`event`, `topic`, `partition`, `offset` of the `paused` line), stop
  the consumer, move that one message aside with `kafka-consumer-groups.sh … --reset-offsets
  --to-offset <offset+1>` for that partition (section 9), restart, and handle the event by hand
  (its outbox row is still in Postgres; `make outbox-backfill` can re-send it later). Record it.

## 11. The chaos drill (5.5)

```powershell
make events-up; make debezium-register
make chaos-drill                    # all six scenarios, ~15 minutes, its own tenant chaos-drill
make chaos-drill SCENARIO=erp       # one: broker | poison | crash | erp | connect | backfill
```

It starts Temporal and the consumers itself and stops them at the end. Each scenario prints a
timeline (UTC), PASS/FAIL checks and measurements: `backlog` (payments committed in Postgres the
erp-writer hasn't handled: the end-to-end lag, readable even with the broker down), `lag` (the
erp-writer group's Kafka lag on `cashflow.invoice`, `-` while the broker is unreachable) and the
slot's retained WAL, sampled every 2 s. The librdkafka `%6|…|FAIL|…` lines while the broker is
down are the drill's own probes reconnecting: noise. Results: `docs/proofs/5.5/`; the incident it
found: `docs/runbooks/incident-001.md`.

**Reading lag by hand:** `LAG` in `kafka-consumer-groups.sh --describe` (section 7) = messages after
the group's committed offset. A paused consumer shows LAG growing on every partition while
CURRENT-OFFSET stands still; a dead one shows no CONSUMER-ID. Backlog in Postgres:

```powershell
docker exec cashflow-postgres-1 psql -U postgres -d cashflow -tAc "SELECT count(*) FROM outbox o WHERE o.occurred_at > now() - interval '1 hour' AND o.event_type = 'ar.payment.applied' AND NOT EXISTS (SELECT 1 FROM inbox i WHERE i.event_id = o.id AND i.consumer = 'erp-writer')"
```

## 12. Recovery cheat sheet (from the drill)

| Symptom | Cause | Do |
|---|---|---|
| Backlog stuck after a broker outage; connector `UNASSIGNED` (task may still say RUNNING); slot `active = f` | Connect lost its group coordinator, couldn't stop the task cleanly and never reassigned it (drill, 2 Dec) | `docker restart cashflow-connect-1` (a REST `restart` was not enough); check the slot is `active = t` and the backlog drains. **On Kubernetes (6.2b) the Connect watchdog does this by itself after 90 s** (k3d-events.md) |
| Consumer killed | — | restart it; `outcome=duplicate` lines = redeliveries the inbox skipped |
| `consumer paused: dependency down` | the ERP / Temporal / Postgres down | section 10 |
| Events missing from Kafka (slot dropped or `lost`) | no slot while rows were written | KIP-875 offsets reset (section 4), then `make outbox-backfill TENANT=… SINCE=… UNTIL=…` (range wide, never narrow: the inbox skips repeats) |
| DLQ entries | poison or permanent | section 8 |
