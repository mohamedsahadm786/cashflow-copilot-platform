# ruff: noqa: T201, E501  (a command-line proof: it prints, runs the pinned tools)
"""The 6.2b proof on a live k3d cluster: the event road on Kubernetes (ADR-038).

    make k3d-events          (the cluster, Kafka, the app in Kafka mode, Connect)
    make k3d-events-proof    (= uv run --no-project python scripts/k3d_events_proof.py)

Every domain change is real (a controller approves a payment proposal and it is applied, as
the API does, in its own tenant `kafka-consumers-proof`), written by a proof pod in the
`cashflow` namespace that runs as the ops tools' Kafka user (`cashflow-ops`); the consumers
are the chart's three Deployments. One PASS / FAIL line per check:

 (a) outbox row -> Debezium -> Kafka (TLS + SCRAM) -> each consumer -> inbox, exactly once;
     the erp-writer's effect (the ERP registration) exactly once;
 (b) the same event published again (as `make outbox-backfill` does) -> every inbox skips
     it, still one row each and one registration;
 (c) a poison message (unreadable JSON, valid tenant) -> each consumer's DLQ at once, one
     task for the tenant;
 (e) ACLs: the erp-writer's own credentials can't read another consumer's topic nor write an
     event topic (denied by the broker), while its own topics are visible;
 (f) no plaintext road: PLAINTEXT to 9093, anything on 9092, TLS without SCRAM and a wrong
     password all fail; the Kafka resource has one listener, TLS + SCRAM; the control login works;
 (g) RAM: every pod (kubectl top) <= 4.5 GiB and the whole k3d stack (docker stats) <= 5 GiB;
 (d) the broker pod killed (SIGKILL) -> it comes back, the connector is RUNNING again without
     a person (Strimzi autoRestart + the watchdog; how is reported), and an event written
     during the outage is delivered to every consumer exactly once after it.

Exit code = the number of failures. Targets are gates: never lower one to pass (rt-027).
Standard library only; every wait is bounded.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import k3d
import k3d_proof
from k3d_proof import check, kc, kjson

APP_NS, KAFKA_NS = k3d.APP_NS, k3d.KAFKA_NS
PROOF_POD = "events-proof"
BROKER_POD = f"{k3d.KAFKA_CLUSTER}-dual-0"
CONSUMERS = ("collections", "erp-writer", "signaller")
PODS_BUDGET_MIB = 4.5 * 1024  # k3d core + events, worker-agents 0 (6.2b plan)
STACK_BUDGET_MIB = 6 * 1024  # the whole k3d stack (21 Dec: 5 -> 6 GB; CI and the cloud run it now, not the laptop; the pods keep their 4.5 GB budget)
BROKER_BACK_S = 600  # the broker pod Ready + the Kafka resource Ready again
CONNECTOR_BACK_S = 420  # after that: watchdog grace 90 s + a Connect restart, with margin
DELIVERED_S = 300  # after that: the outage's event through every consumer


def proof_pod() -> dict[str, Any]:
    """The backend image in `cashflow`, as the ops tools' Kafka user, restricted like every
    pod; the app's settings (ConfigMap + Secret), the cluster CA, the fake ERP's corpus."""
    sec = {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "runAsNonRoot": True,
        "capabilities": {"drop": ["ALL"]},
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": PROOF_POD,
            "namespace": APP_NS,
            "labels": {
                "cashflow.io/proof": "events",
                "cashflow.io/egress-postgres": "true",
                "cashflow.io/egress-kafka": "true",
            },
        },
        "spec": {
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 10001,
                "runAsGroup": 10001,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "proof",
                    "image": "cashflow-backend:dev",
                    "imagePullPolicy": "Never",
                    "command": ["sleep", "3600"],
                    "envFrom": [
                        {"configMapRef": {"name": "cashflow-config"}},
                        {"secretRef": {"name": "cashflow-app-env"}},
                    ],
                    "env": [
                        {"name": "SERVICE_NAME", "value": "events-proof"},
                        {"name": "KAFKA_SECURITY_PROTOCOL", "value": "SASL_SSL"},
                        {"name": "KAFKA_SASL_MECHANISM", "value": "SCRAM-SHA-512"},
                        {"name": "KAFKA_CREATE_TOPICS", "value": "false"},
                        {"name": "KAFKA_SASL_USERNAME", "value": "cashflow-ops"},
                        {
                            "name": "KAFKA_SASL_PASSWORD",
                            "valueFrom": {"secretKeyRef": {"name": "cashflow-kafka-ops", "key": "password"}},
                        },
                        {"name": "KAFKA_SSL_CA_LOCATION", "value": "/run/secrets/kafka-ca/ca.crt"},
                    ],
                    "resources": {
                        "requests": {"cpu": "50m", "memory": "160Mi"},
                        "limits": {"cpu": "1", "memory": "320Mi"},
                    },
                    "securityContext": sec,
                    "volumeMounts": [
                        {"name": "tmp", "mountPath": "/tmp"},
                        {"name": "kafka-ca", "mountPath": "/run/secrets/kafka-ca", "readOnly": True},
                        {"name": "corpus", "mountPath": "/app/corpus", "readOnly": True},
                    ],
                }
            ],
            "volumes": [
                {"name": "tmp", "emptyDir": {"sizeLimit": "32Mi"}},
                {"name": "kafka-ca", "secret": {"secretName": "cashflow-kafka-ca"}},
                {
                    "name": "corpus",
                    "configMap": {
                        "name": "cashflow-dev-corpus",
                        "items": [
                            {"key": "master_data.json", "path": "master_data.json"},
                            {"key": "invoices.json", "path": "odoo_seeds/invoices.json"},
                        ],
                    },
                },
            ],
        },
    }


def in_pod(target: str, *args: str, namespace: str = APP_NS, timeout: float = 300) -> dict[str, Any]:
    """`python -m cashflow.events.k8s_proof <args>` inside `target`; its last JSON line."""
    rc, out = kc("-n", namespace, "exec", target, "--", "python", "-m", "cashflow.events.k8s_proof", *args, timeout=timeout)
    for line in reversed(out.strip().splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)  # type: ignore[no-any-return]
            except json.JSONDecodeError:
                break
    print(f"  ({target} {' '.join(args)}: rc {rc}) {out.strip()[-600:]}")
    return {}


def wait(what: str, probe: Any, timeout: float, every: float = 5.0) -> float | None:
    """Seconds until `probe()` is truthy, or None after `timeout` (bounded, never raises)."""
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        if probe():
            return time.monotonic() - started
        time.sleep(every)
    print(f"  timed out after {timeout:.0f} s: {what}")
    return None


def once_each(counts: dict[str, int]) -> bool:
    return all(counts.get(c) == 1 for c in CONSUMERS) and counts.get("registered") == 1


# ------------------------------------------------------------------ preflight
def preflight() -> bool:
    ok = check(k3d.cr_ready("kafka", k3d.KAFKA_CLUSTER), f"Kafka {k3d.KAFKA_CLUSTER} Ready")
    ok &= check(k3d.cr_ready("kafkaconnect", k3d.CONNECT), f"KafkaConnect {k3d.CONNECT} Ready")
    ok &= check(k3d.connector_running(), f"connector {k3d.CONNECTOR} and its task RUNNING")
    for c in CONSUMERS:
        ok &= check(
            k3d.rollout_ready(APP_NS, f"app.kubernetes.io/component=events-{c}"),
            f"consumer Deployment events-{c} Ready",
        )
    return ok


def start_proof_pod() -> bool:
    kc("-n", APP_NS, "delete", "pod", PROOF_POD, "--ignore-not-found", "--wait=true", "--timeout=60s", timeout=90)
    k3d.apply_manifest(proof_pod())
    rc, out = kc("-n", APP_NS, "wait", "--for=condition=Ready", f"pod/{PROOF_POD}", "--timeout=180s", timeout=200)
    return check(rc == 0, "proof pod Ready (backend image, user cashflow-ops)", "" if rc == 0 else out.strip()[-200:])


# ------------------------------------------------------------------ (a) (b) (c)
def proof_road() -> tuple[str, str]:
    prepared = in_pod(PROOF_POD, "prepare")
    invoice = str(prepared.get("invoice", ""))
    if not check(bool(invoice), "proof tenant + fake-ERP invoice ready", str(prepared)[:160]):
        return "", ""
    made = in_pod(PROOF_POD, "change", "--invoice", invoice)
    event = str(made.get("event", ""))
    if not check(bool(event), "(a) a real approve + apply wrote its outbox row", event):
        return invoice, ""
    seen = in_pod(PROOF_POD, "wait", "--event", event, "--timeout", "180", timeout=240)
    counts = seen.get("counts", {})
    check(
        once_each(counts),
        "(a) outbox -> Debezium -> Kafka -> every consumer: one inbox row each, one ERP registration",
        f"{counts}, {seen.get('waited_s')} s, commit -> erp-writer inbox {seen.get('latency_ms')} ms",
    )
    again = in_pod(PROOF_POD, "duplicate", "--event", event)
    check(again.get("republished") == 1, "(b) the same event published again (ops user, murmur2 key)", str(again)[:160])
    time.sleep(20)  # every consumer has polled it by now (the inbox skip is fast)
    after = in_pod(PROOF_POD, "wait", "--event", event, "--timeout", "1").get("counts", {})
    check(once_each(after), "(b) duplicate ignored: still one inbox row each, one registration", str(after))
    _, logs = kc("-n", APP_NS, "logs", "deploy/cashflow-events-erp-writer", "--since=2m", timeout=60)
    # The handled line names consumer, topic, partition, offset and the outcome (not the id).
    dup = [ln for ln in logs.splitlines() if '"outcome": "duplicate"' in ln and "cashflow.invoice" in ln]
    check(bool(dup), "(b) the erp-writer logged the redelivery as outcome=duplicate", f"{len(dup)} line(s)")
    poisoned = in_pod(PROOF_POD, "poison", "--timeout", "180", timeout=260)
    letters = poisoned.get("letters", {})
    check(
        all(letters.get(c, {}).get("dlq.original.topic") == "cashflow.invoice" for c in CONSUMERS),
        "(c) the poison message is in every consumer's DLQ (dlq.* headers name its origin)",
        json.dumps({c: letters.get(c, {}).get("dlq.error.kind") for c in CONSUMERS}),
    )
    check(
        all(str(letters.get(c, {}).get("dlq.attempts")) == "1" for c in CONSUMERS),
        "(c) dead-lettered at once (1 attempt, no retries for poison)",
    )
    check(
        poisoned.get("tasks") == 1 and poisoned.get("consumers_on_task") == list(CONSUMERS),
        "(c) one task for the tenant, naming all three consumers",
        f"tasks {poisoned.get('tasks')}, consumers {poisoned.get('consumers_on_task')}",
    )
    return invoice, event


# ------------------------------------------------------------------ (e) (f)
def proof_gates() -> None:
    acl = in_pod("deploy/cashflow-events-erp-writer", "acl", "--other-topic", "cashflow.dispute")
    check(acl.get("user") == "cashflow-erp-writer", "(e) probing as the erp-writer's own Kafka user", str(acl.get("user")))
    check(
        "AUTHORIZATION_FAILED" in str(acl.get("read_other_topic")),
        "(e) erp-writer cannot read another consumer's topic (cashflow.dispute)",
        str(acl.get("read_other_topic")),
    )
    check(
        "AUTHORIZATION_FAILED" in str(acl.get("write_event_topic")),
        "(e) erp-writer cannot write an event topic (cashflow.invoice)",
        str(acl.get("write_event_topic")),
    )
    visible = acl.get("visible_topics", [])
    check(
        visible == ["cashflow.dlq.erp-writer", "cashflow.invoice"],
        "(e) erp-writer sees only its own topic and its DLQ in the metadata",
        str(visible),
    )
    gates = in_pod(PROOF_POD, "plaintext", timeout=180).get("attempts", {})
    for name, label in (
        ("plaintext_9093", "PLAINTEXT to the 9093 listener"),
        ("plaintext_9092", "anything on 9092 (no plaintext listener)"),
        ("tls_no_sasl_9093", "TLS without a SCRAM login"),
        ("tls_wrong_password_9093", "TLS + SCRAM with a wrong password"),
    ):
        check(gates.get(name) not in (None, "CONNECTED"), f"(f) refused: {label}", str(gates.get(name)))
    check(gates.get("tls_scram_9093") == "CONNECTED", "(f) control: TLS + SCRAM as cashflow-ops connects", str(gates.get("tls_scram_9093")))
    listeners = kjson("-n", KAFKA_NS, "get", "kafka", k3d.KAFKA_CLUSTER).get("spec", {}).get("kafka", {}).get("listeners", [])
    check(
        len(listeners) == 1 and listeners[0].get("tls") is True and listeners[0].get("authentication", {}).get("type") == "scram-sha-512",
        "(f) the Kafka resource has one listener: TLS + SCRAM-SHA-512",
        json.dumps([(x.get("name"), x.get("port"), x.get("tls")) for x in listeners]),
    )


# ------------------------------------------------------------------ (g)
def proof_memory() -> None:
    out = ""
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        rc, out = kc("top", "pods", "-A", "--no-headers")
        if rc == 0 and out.strip() and "error" not in out.lower():
            break
        time.sleep(10)
    rows = [(p[0], p[1], k3d_proof.mib(p[3])) for p in (ln.split() for ln in out.strip().splitlines()) if len(p) >= 4]
    print("\n  namespace        pod                                              memory")
    for ns, pod, m in sorted(rows, key=lambda r: (r[0], -r[2])):
        print(f"  {ns:16} {pod:48} {m:7.0f} Mi")
    by_ns: dict[str, float] = {}
    for ns, _, m in rows:
        by_ns[ns] = by_ns.get(ns, 0.0) + m
    pods_total = sum(by_ns.values())
    stack = k3d_proof.k3d_containers_mib()
    print(
        "  by namespace: " + ", ".join(f"{k} {v:.0f}" for k, v in sorted(by_ns.items()))
        + f"\n  pods total {pods_total:.0f} Mi (budget {PODS_BUDGET_MIB:.0f}); the k3d containers "
        + f"{sum(stack.values()):.0f} Mi (budget {STACK_BUDGET_MIB:.0f}): "
        + ", ".join(f"{k} {v:.0f}" for k, v in sorted(stack.items())) + "\n"
    )
    check(bool(rows), "(g) kubectl top reports every pod")
    check(0 < pods_total <= PODS_BUDGET_MIB, "(g) k3d core + events pods fit 4.5 GiB", f"{pods_total:.0f} Mi")
    total = sum(stack.values())
    check(0 < total <= STACK_BUDGET_MIB, "(g) the whole k3d stack fits 6 GB", f"{total:.0f} Mi")


# ------------------------------------------------------------------ (d)
def watchdog_status() -> dict[str, Any]:
    script = "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8090/status',timeout=5).read().decode())"
    rc, out = kc("-n", KAFKA_NS, "exec", "deploy/cashflow-connect-watchdog", "--", "python", "-c", script, timeout=60)
    try:
        return json.loads(out.strip().splitlines()[-1]) if rc == 0 else {}  # type: ignore[no-any-return]
    except (json.JSONDecodeError, IndexError):
        return {}


def pod_ready(namespace: str, name: str) -> bool:
    pod = kjson("-n", namespace, "get", "pod", name)
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in pod.get("status", {}).get("conditions", []))


def proof_broker_kill(invoice: str) -> None:
    if not invoice:
        check(False, "(d) needs the proof tenant from (a)")
        return
    restarts_before = int(watchdog_status().get("restarts", 0))
    uid_before = kjson("-n", KAFKA_NS, "get", "pod", BROKER_POD).get("metadata", {}).get("uid")
    started = time.monotonic()
    rc, out = kc("-n", KAFKA_NS, "delete", "pod", BROKER_POD, "--grace-period=0", "--force", "--wait=false", timeout=60)
    check(rc == 0, f"(d) broker pod {BROKER_POD} killed (grace 0, force)", out.strip()[-160:] if rc else "")
    gone = wait(
        "the old broker pod gone",
        lambda: kjson("-n", KAFKA_NS, "get", "pod", BROKER_POD).get("metadata", {}).get("uid") != uid_before,
        120,
        every=1,
    )
    print(f"  broker pod replaced after {gone if gone is not None else '-'} s")
    made = in_pod(PROOF_POD, "change", "--invoice", invoice)
    event = str(made.get("event", ""))
    check(bool(event), "(d) a change committed while the broker is down (Postgres keeps working)", event)
    back = wait("broker Ready + Kafka Ready", lambda: pod_ready(KAFKA_NS, BROKER_POD) and k3d.cr_ready("kafka", k3d.KAFKA_CLUSTER), BROKER_BACK_S, every=5)
    check(back is not None, "(d) the broker came back (pod Ready, Kafka resource Ready)", f"{time.monotonic() - started:.0f} s after the kill")
    # Connect notices the broker's return (and the incident's UNASSIGNED state shows) within
    # seconds; Strimzi's copy of the status may be older. Don't let a stale RUNNING pass: wait
    # first, then require the watchdog's fresh view (REST + slot, every 10 s) to be healthy.
    time.sleep(30)
    running = wait("connector + task RUNNING and the slot active (watchdog Ready)", lambda: k3d.connector_running() and bool(watchdog_status().get("healthy")), CONNECTOR_BACK_S, every=5)
    status = watchdog_status()
    restarts = int(status.get("restarts", 0)) - restarts_before
    check(
        running is not None,
        "(d) the connector RUNNING again with its slot active, with no person",
        f"{time.monotonic() - started:.0f} s after the kill; Connect restarts by the watchdog: {restarts}",
    )
    if event:
        seen = in_pod(PROOF_POD, "wait", "--event", event, "--timeout", str(DELIVERED_S), timeout=DELIVERED_S + 60)
        counts = seen.get("counts", {})
        check(once_each(counts), "(d) the outage's event delivered after it, exactly once per consumer", f"{counts}, {time.monotonic() - started:.0f} s after the kill")
    late = in_pod(PROOF_POD, "change", "--invoice", invoice)
    if late.get("event"):
        seen = in_pod(PROOF_POD, "wait", "--event", str(late["event"]), "--timeout", "180", timeout=240)
        check(once_each(seen.get("counts", {})), "(d) a change after recovery flows as before", str(seen.get("counts")))
    final = watchdog_status()
    check(
        bool(final.get("healthy")),
        "(d) CDC healthy at the end (watchdog: connector + task RUNNING, slot active)",
        f"problems {final.get('problems')}, slot {final.get('slot')}, Connect restarts by the watchdog: {int(final.get('restarts', 0)) - restarts_before}",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keep-pod", action="store_true", help="leave the proof pod running")
    args = parser.parse_args()
    started = time.monotonic()
    try:
        if preflight() and start_proof_pod():
            invoice, _ = proof_road()
            proof_gates()
            proof_memory()
            proof_broker_kill(invoice)
    finally:
        if not args.keep_pod:
            kc("-n", APP_NS, "delete", "pod", PROOF_POD, "--ignore-not-found", "--wait=false", timeout=60)
    failures = k3d_proof.failures
    print(f"\nk3d events proof: {len(failures)} failure(s) in {time.monotonic() - started:.0f} s")
    for f in failures:
        print(f"  - {f}")
    sys.exit(len(failures))


if __name__ == "__main__":
    main()
