# Runbook: the event road on Kubernetes (k3d), 6.2b

The 6.2a core stack plus Kafka on Kubernetes: the **Strimzi operator 1.3.1**, **Kafka 4.3.2**
(KRaft, one TLS + SCRAM-SHA-512 listener, ACLs), **Kafka Connect** with our own Debezium image
(`cashflow-connect`), the outbox connector, the **Connect watchdog**, and the app chart in
**Kafka mode** (one Deployment and one Kafka user per consumer). ADR-038 says why; this page
says how. CI runs the same targets in the job `helm-events` (the integration test of record).

Postgres mode stays the default everywhere (`make k3d-core`, BYOC). This profile is for proving
and demoing the production event road.

## 1. Before you start (8 GB laptop)

Everything in [k3d.md §1](k3d.md) applies (WSL `memory=5GB`, Compose down, one-line RAM
check), plus: **nothing else in the cluster**. If a 6.2a cluster exists, `make k3d-down` first
(or keep it: every step below is an idempotent `upgrade --install`, but the core install's
Postgres mode must be replaced by the Kafka-mode install).

`make env` once more: it adds the five Kafka user passwords to `.env`
(`CASHFLOW_KAFKA_*_PASSWORD`; never committed).

## 2. Bring it up (about 15–25 minutes the first time)

```
make helm-check        # offline: lint, unit tests, schemas (Strimzi + CNPG CRDs), ACL audit
make k3d-events        # = the steps below, in order
```

| Step (target) | What it does | Waits (bounded) |
|---|---|---|
| `k3d.py up` | the cluster; namespaces incl. `kafka` (PSA `restricted`) | 300 s each |
| `k3d.py images --events` (`make k3d-images EVENTS=1`) | builds backend + web + **cashflow-connect** and imports them | 15 + 30 min |
| `k3d.py tls`, `make k3d-secrets` | as 6.2a, plus the Kafka users' passwords (`kafka`: `cashflow-kafka-user-<user>`; `cashflow`: `cashflow-kafka-<user>`) and Debezium's login (`cashflow-data/cashflow-pg-debezium`, `kafka/cashflow-debezium-db`) | — |
| `make k3d-deps-events` | 6.2a's deps with `cdc.enabled`: the CNPG managed role `cashflow_debezium` (waits until it exists), the kafka namespace's road to Postgres | 5 + 10 + 12 min |
| `make k3d-kafka` | Strimzi operator (chart SHA-256 verified) → CRDs → `kafka-platform` with CDC off: Kafka, node pool, 13 topics (17 once CDC is on), 5 users → the cluster CA copied to `cashflow/cashflow-kafka-ca`; the dev corpus ConfigMap (fake ERP) | 15 min for Kafka, 5 for topics/users |
| `make k3d-install-events` | the app chart with `values-k3d.yaml` + `values-k3d-events.yaml`: migrations (0026 publication, **0028 grants to Debezium**), three consumer Deployments, worker-agents 0 | 10 min |
| `make k3d-cdc` | `kafka-platform` again with CDC on: KafkaConnect `cashflow-cdc`, KafkaConnector `cashflow-outbox`, the watchdog; waits for the connector **and its task RUNNING** and the watchdog Ready | 15 + 5 + 5 min |
| `k3d.py test` | `helm test`; in Kafka mode it adds `checks cdc` (the slot is active, from the app role) | 5 min |

Order matters and is enforced: the Debezium login exists before the migrations (0028 grants to
it only if it exists); Connect starts after the migrations (the publication and the grants).

## 3. Prove it

`make k3d-events-proof` (`scripts/k3d_events_proof.py`; `--keep-pod` keeps the proof pod).
A proof pod in `cashflow` runs as the ops user `cashflow-ops`; the consumers are the chart's.

| | Check |
|---|---|
| (a) | a real approve + apply → outbox → Debezium → Kafka (TLS + SCRAM) → each of the three consumers: one inbox row each, one ERP registration (fake corpus ERP) |
| (b) | the same event published again (as `make outbox-backfill` does) → still one row each, one registration; the erp-writer logs `outcome=duplicate` |
| (c) | unreadable JSON with a valid tenant on `cashflow.invoice` → every consumer's DLQ at once (1 attempt), one task naming the three consumers |
| (e) | as `cashflow-erp-writer` (inside its pod): reading `cashflow.dispute` and writing `cashflow.invoice` are denied by the broker; it sees only its topic and its DLQ |
| (f) | PLAINTEXT to 9093, anything on 9092, TLS without SCRAM, a wrong password: all refused; one listener in the Kafka resource; the control login works |
| (g) | memory per pod and namespace; pods ≤ 4.5 GiB, the whole k3d stack ≤ 5 GiB |
| (d) | the broker pod killed (grace 0) → a change committed meanwhile → the broker back → the connector RUNNING with the slot active with no person (it prints how many Connect restarts the watchdog made) → the outage's event delivered once to each consumer → a later change flows as before |

## 4. RAM budget (k3d values; planning numbers: trust the proof's step (g))

| Pod (namespace) | Request | Limit | Expected |
|---|---|---|---|
| 6.2a core (k3s, Traefik, CNPG, Postgres, Redis, RustFS, Temporal, api ×2, mcp, worker-workflows, web ×2) | — | — | 6.2a measured 1,154 Mi pods / 2,944 Mi stack, minus worker-agents (~180) |
| events-erp-writer / -signaller / -collections (cashflow) | 3 × 160 Mi | 3 × 288 Mi | ~3 × 140 MB |
| Strimzi operator (kafka) | 384 Mi | 384 Mi | ~300 MB |
| Kafka `cashflow-dual-0` (heap 256 MB) | 512 Mi | 768 Mi | ~450 MB (Compose: 355–392 MB) |
| Entity operator (topic + user operators, two JVMs) | 2 × 192 Mi | 2 × 256 Mi | ~350 MB |
| Connect `cashflow-cdc-connect-0` (heap ≤ 320 MB) | 512 Mi | 768 Mi | ~400 MB (Compose: 288–300 MB) |
| Connect watchdog | 96 Mi | 160 Mi | ~60 MB |
| **Plan** | | | **pods ~2.8 GB, stack ~4.6 GB** (gates 4.5 GiB / 5 GiB) |

## 5. Day to day

| Task | Command |
|---|---|
| Kafka resources | `var/tools/windows/kubectl --context k3d-cashflow -n kafka get kafka,kafkanodepools,kafkatopics,kafkausers,kafkaconnects,kafkaconnectors` |
| Connector status (as Strimzi sees it) | `... -n kafka get kafkaconnector cashflow-outbox -o jsonpath='{.status.connectorStatus}'` |
| CDC health (watchdog) | `... -n kafka get pods -l app.kubernetes.io/name=connect-watchdog` (0/1 = unhealthy); `... -n kafka logs deploy/cashflow-connect-watchdog` |
| The slot from the app's side | `... -n cashflow exec deploy/cashflow-api -- python -m cashflow.ops.checks cdc` |
| Consumer logs | `... -n cashflow logs deploy/cashflow-events-erp-writer -f` |
| A DLQ | `... -n cashflow exec <a pod as cashflow-ops> -- python -m cashflow.events.dlq list erp-writer` (the proof pod is one: `python scripts/k3d_events_proof.py --keep-pod`) |
| Pause / resume the connector | `kubectl -n kafka patch kafkaconnector cashflow-outbox --type merge -p '{"spec":{"state":"paused"}}'` (`running` to resume) |
| Restart the connector + tasks | `kubectl -n kafka annotate kafkaconnector cashflow-outbox strimzi.io/restart=true` |
| Remove the event road | `helm -n kafka uninstall kafka-platform strimzi`, then drop the slot (below) |

## 6. The replication slot (as on Compose, events-kafka.md §3–§5)

The slot `cashflow_outbox` pins WAL while Connect is down; the cap is
`max_slot_wal_keep_size = 768MB` (platform-dev), then the slot is `lost` and Postgres keeps
running. Look: `kubectl -n cashflow-data exec cashflow-pg-1 -c postgres -- psql -d cashflow -tAc "SELECT slot_name, active, wal_status, pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)), pg_size_pretty(safe_wal_size) FROM pg_replication_slots"`.
Drop it when the event road is removed for good:
`... psql -d cashflow -c "SELECT pg_drop_replication_slot('cashflow_outbox')"`. After a dropped
or lost slot, reset Connect's stored offsets (KIP-875) **through the KafkaConnector**: set
`spec.state: stopped`, then `spec.alterOffsets` with a ConfigMap that removes the offsets
(Strimzi's offsets API), then `running`; and `make outbox-backfill` the gap from a pod running
as `cashflow-ops` (events-kafka.md §5).

## 7. Turning Kafka mode on for an install that already ran its migrations

Migration 0028 grants to `cashflow_debezium` only if the role existed when it ran. If you enable
CDC on a database migrated earlier, run once as the migrator (it owns the objects):
`GRANT CONNECT ON DATABASE cashflow TO cashflow_debezium; GRANT USAGE ON SCHEMA public TO
cashflow_debezium; GRANT SELECT ON outbox TO cashflow_debezium;`
(or `alembic downgrade 0027` + `upgrade head`). Then `make k3d-cdc`.

## 8. Troubleshooting

| Symptom | Cause → fix |
|---|---|
| `make k3d-kafka` waits on "Kafka cashflow Ready" | `kubectl -n kafka describe kafka cashflow` (conditions) and the operator log `kubectl -n kafka logs deploy/strimzi-cluster-operator`. A pending PVC → local-path; an image pull → network to quay.io |
| KafkaUser not Ready | its password Secret is missing: `make k3d-secrets` (after `make env`) |
| A consumer pod in CrashLoop with "topics missing or not granted" | a topic not declared in `kafka-platform` values or not in the user's ACLs (unit test `test_kafka_platform_values.py` should have caught it) |
| A consumer pod: SSL handshake / certificate verify failed | the CA Secret is stale (Strimzi renewed its CA): `make k3d-kafka` copies it again; then restart the consumers |
| A consumer: `SASL authentication failed` | its password in `cashflow` differs from `kafka`: `make k3d-secrets`, restart the pods (the User Operator updates the broker within a reconcile) |
| Connector `FAILED`: "permission denied for table outbox" / "publication does not exist" | Connect started before the migrations or 0028 ran without the role: §7, then `kubectl annotate kafkaconnector cashflow-outbox strimzi.io/restart=true` |
| Connector `UNASSIGNED` after a broker restart (incident-001) | the watchdog restarts Connect after 90 s; watch its log. If it can't (RBAC, network), `kubectl -n kafka delete pod cashflow-cdc-connect-0` |
| Watchdog 0/1 with "replication slot lost" | WAL past the cap was removed: no restart helps. §6: reset offsets, backfill the gap |
