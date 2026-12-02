# Runbook: the `events` profile (Kafka + Debezium, phase 5.2)

ADR-033. Kafka mode is **optional**: `core` and every demo run on `EVENTS_BACKEND=postgres`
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
- `EVENTS_BACKEND` in `.env`: leave `postgres` while no Kafka consumer exists (5.3). With
  `kafka`, `make events` refuses to start (Debezium owns the outbox: no event is delivered twice).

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
them yet). Kafka mode has no automatic back-fill in 5.2; the Postgres poller is the fallback for
consumers. Re-publishing a time range to Kafka (Debezium's incremental snapshot with a filter, or a
one-off producer) is a 5.5 drill item.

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
