# ruff: noqa: T201, E501  (a command-line proof: it prints, runs the pinned tools)
"""The 6.2a proof on a live k3d cluster (CI on every push; `make k3d-proof` on the laptop).

    make k3d-proof               (= uv run --no-project python scripts/k3d_proof.py)
    python scripts/k3d_proof.py --keep      everything except the final uninstall

Needs: the cluster and the dependencies (`make k3d-up k3d-images k3d-tls k3d-secrets k3d-deps`).
Installs the app chart if it isn't, then proves, printing one PASS / FAIL line each:

 1. the release is deployed, every Deployment available;
 2. `helm test` passes (api health + readiness, web + its /api proxy, Temporal pollers on
    wf/io/llm, migrations at head), and Postgres has pgvector (its version printed);
 3. deleting an api pod: a new one becomes Ready, the api Service never has 0 ready endpoints;
 4. NetworkPolicy: a pod in another namespace and an unlabelled pod in ours can't open
    Postgres or Redis; an api pod can;
 5. Pod Security Admission `restricted` is enforced: a privileged pod is rejected;
 6. `helm upgrade` with a changed value rolls every Deployment while requests loop through
    the ingress (https, our CA verified): zero failed requests to /healthz and /api/v1/me;
 7. memory: every pod (kubectl top) and the whole stack (docker stats of the k3d containers)
    vs the 4.5 GB budget;
 8. `helm uninstall` leaves no object of the release behind (PVCs by design are reported).

Exit code = the number of failures. Targets are gates: never lower one to pass (rt-027).
Standard library only; every wait is bounded.
"""

from __future__ import annotations

import argparse
import json
import socket
import ssl
import sys
import threading
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import k3d

APP_NS, DATA_NS = k3d.APP_NS, k3d.DATA_NS
BUDGET_MIB = 4.5 * 1024  # the whole k3d core stack (k3s + every pod), 6.2a plan
NP_PROBE_NS = "np-probe"
TARGETS = [
    ("postgres", f"cashflow-pg-rw.{DATA_NS}.svc.cluster.local", 5432),
    ("redis", f"redis.{DATA_NS}.svc.cluster.local", 6379),
]
CONNECT_SCRIPT = (
    "import socket\n"
    f"for name, host, port in {TARGETS!r}:\n"
    "    try:\n"
    "        s = socket.create_connection((host, port), timeout=4); s.close(); r = 'open'\n"
    "    except OSError as e:\n"
    "        r = 'blocked:' + type(e).__name__\n"
    "    print(name, r, flush=True)\n"
)

failures: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}  {what}" + (f"  ({detail})" if detail else ""), flush=True)
    if not ok:
        failures.append(what)
    return ok


def kc(
    *args: str, timeout: float = 120, stdin: str | None = None, check_rc: bool = False
) -> tuple[int, str]:
    r = k3d.run(
        [k3d.tool("kubectl"), "--context", k3d.CONTEXT, *args],
        capture=True,
        check=check_rc,
        timeout=timeout,
        stdin=stdin,
        echo=False,
    )
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def stdout_json(cmd: list[str], timeout: float = 120) -> dict:  # type: ignore[type-arg]
    """stdout only (warnings on stderr never break the JSON); {} when the command fails."""
    r = k3d.run(cmd, capture=True, check=False, timeout=timeout, echo=False)
    if r.returncode != 0 or not r.stdout.strip():
        return {}
    try:
        return json.loads(r.stdout)  # type: ignore[no-any-return]
    except json.JSONDecodeError:
        return {}


def kjson(*args: str) -> dict:  # type: ignore[type-arg]
    return stdout_json([k3d.tool("kubectl"), "--context", k3d.CONTEXT, *args, "-o", "json"])


def helm(*args: str, timeout: float = 900) -> tuple[int, str]:
    r = k3d.run(
        [k3d.tool("helm"), "--kube-context", k3d.CONTEXT, *args],
        capture=True,
        check=False,
        timeout=timeout,
    )
    return r.returncode, (r.stdout or "") + (r.stderr or "")


# ------------------------------------------------------------------ 1 + 2
def release_deployed() -> bool:
    status = stdout_json(
        [k3d.tool("helm"), "--kube-context", k3d.CONTEXT, "status", "cashflow", "-n", APP_NS,
         "-o", "json"], timeout=60,
    )  # fmt: skip
    return status.get("info", {}).get("status") == "deployed"


def proof_install_and_test() -> None:
    if not release_deployed():
        rc, out = helm(
            "upgrade",
            "--install",
            "cashflow",
            str(k3d.CHART),
            "-n",
            APP_NS,
            "-f",
            str(k3d.CHART / "values-k3d.yaml"),
            "--wait",
            "--timeout",
            "10m",
            timeout=720,
        )
        if not check(
            rc == 0, "helm install (migrations hook, then every Deployment)", out.strip()[-300:]
        ):
            return
    check(release_deployed(), "release cashflow is deployed")
    deps = kjson("-n", APP_NS, "get", "deployments", "-l", "app.kubernetes.io/instance=cashflow")
    for d in deps.get("items", []):
        want, ready = d["spec"].get("replicas", 0), d.get("status", {}).get("availableReplicas", 0)
        check(ready >= want > 0, f"deployment {d['metadata']['name']} available", f"{ready}/{want}")
    rc, out = helm("test", "cashflow", "-n", APP_NS, "--logs", "--timeout", "5m", timeout=420)
    kc(
        "-n",
        APP_NS,
        "delete",
        "pods,serviceaccounts",
        "-l",
        "cashflow.io/helm-test=true",
        "--ignore-not-found",
        "--wait=true",
        "--timeout=60s",
        timeout=90,
    )
    check(rc == 0, "helm test passes", "" if rc == 0 else out.strip()[-600:])
    for line in (
        "PASS  migrations at head",
        "PASS  workflow pollers on task queue wf",
        "PASS  activity pollers on task queue io",
        "PASS  activity pollers on task queue llm",
        "/api/v1/me -> 401 application/problem+json",
    ):
        check(line in out, f"helm test reported: {line.replace('PASS  ', '')}")
    rc, out = kc(
        "-n",
        DATA_NS,
        "exec",
        "cashflow-pg-1",
        "-c",
        "postgres",
        "--",
        "psql",
        "-d",
        "cashflow",
        "-tAc",
        "SELECT extversion FROM pg_extension WHERE extname = 'vector'",
    )
    version = out.strip().splitlines()[-1] if rc == 0 and out.strip() else ""
    check(
        bool(version), "pgvector is installed in cashflow", f"pgvector {version} (Compose: 0.8.7)"
    )


# ------------------------------------------------------------------ 3
def ready_api_endpoints() -> int:
    data = kjson(
        "-n", APP_NS, "get", "endpointslices", "-l", "kubernetes.io/service-name=cashflow-api"
    )
    return sum(
        1
        for s in data.get("items", [])
        for e in s.get("endpoints") or []
        if (e.get("conditions") or {}).get("ready")
    )


def ready_api_pods() -> list[str]:
    pods = kjson("-n", APP_NS, "get", "pods", "-l", "app.kubernetes.io/component=api")
    return sorted(
        p["metadata"]["name"]
        for p in pods.get("items", [])
        if not p["metadata"].get("deletionTimestamp")
        and any(
            c["type"] == "Ready" and c["status"] == "True"
            for c in p.get("status", {}).get("conditions", [])
        )
    )


def proof_pod_loss() -> None:
    # The HPA (minReplicas 2) owns the replica count: right after an install it may still be
    # scaling 1 -> 2. Wait for two Ready pods (bounded) before taking one away.
    deadline = time.monotonic() + 180
    names = ready_api_pods()
    while len(names) < 2 and time.monotonic() < deadline:
        time.sleep(3)
        names = ready_api_pods()
    if not check(len(names) >= 2, "two api pods before the deletion", str(len(names))):
        return
    seen: list[int] = []
    kc("-n", APP_NS, "delete", "pod", names[0], "--wait=false")
    deadline = time.monotonic() + 180
    back = False
    while time.monotonic() < deadline:
        seen.append(ready_api_endpoints())
        pods = kjson("-n", APP_NS, "get", "pods", "-l", "app.kubernetes.io/component=api")
        ready = [
            p
            for p in pods.get("items", [])
            if p["metadata"]["name"] not in names
            and any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in p.get("status", {}).get("conditions", [])
            )
        ]
        if ready and seen[-1] >= 2:
            back = True
            break
        time.sleep(0.5)
    check(back, "a new api pod became Ready after one was deleted")
    check(
        min(seen, default=0) >= 1,
        "the api Service always had a ready endpoint",
        f"min {min(seen, default=0)} over {len(seen)} samples",
    )


# ------------------------------------------------------------------ 4
def probe_pod(namespace: str, name: str) -> dict:  # type: ignore[type-arg]
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": namespace, "labels": {"cashflow.io/proof": "np"}},
        "spec": {
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 10001,
                "runAsGroup": 10001,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "probe",
                    "image": "cashflow-backend:dev",
                    "imagePullPolicy": "Never",
                    "command": ["python", "-c", CONNECT_SCRIPT],
                    "resources": {
                        "requests": {"cpu": "20m", "memory": "48Mi"},
                        "limits": {"cpu": "200m", "memory": "96Mi"},
                    },
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "runAsNonRoot": True,
                        "capabilities": {"drop": ["ALL"]},
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                }
            ],
        },
    }


def run_probe(namespace: str, name: str) -> dict[str, str]:
    k3d.apply_manifest(probe_pod(namespace, name))
    deadline = time.monotonic() + 120
    phase = ""
    while time.monotonic() < deadline:
        phase = kjson("-n", namespace, "get", "pod", name).get("status", {}).get("phase", "")
        if phase in ("Succeeded", "Failed"):
            break
        time.sleep(2)
    _, logs = kc("-n", namespace, "logs", name)
    kc("-n", namespace, "delete", "pod", name, "--ignore-not-found", "--wait=false")
    return dict(line.split(" ", 1) for line in logs.strip().splitlines() if " " in line)


def proof_network_policy() -> None:
    k3d.apply_manifest(
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {
                "name": NP_PROBE_NS,
                "labels": {"pod-security.kubernetes.io/enforce": "restricted"},
            },
        }
    )
    for where, ns in (
        ("another namespace", NP_PROBE_NS),
        ("an unlabelled pod in cashflow", APP_NS),
    ):
        result = run_probe(ns, "np-probe")
        for name, _, _ in TARGETS:
            got = result.get(name, "no result")
            check(got.startswith("blocked"), f"{where} cannot reach {name}", got)
    kc("delete", "namespace", NP_PROBE_NS, "--ignore-not-found", "--wait=false")
    _, out = kc(
        "-n",
        APP_NS,
        "exec",
        "deploy/cashflow-api",
        "-c",
        "api",
        "--",
        "python",
        "-c",
        CONNECT_SCRIPT,
    )
    result = dict(
        line.split(" ", 1)
        for line in out.strip().splitlines()
        if line.split(" ", 1)[0] in {"postgres", "redis"}
    )
    for name, _, _ in TARGETS:
        check(
            result.get(name) == "open",
            f"the api reaches {name}",
            result.get(name, out.strip()[-200:]),
        )


# ------------------------------------------------------------------ 5
def proof_psa() -> None:
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "psa-probe", "namespace": APP_NS},
        "spec": {
            "containers": [
                {
                    "name": "c",
                    "image": "cashflow-backend:dev",
                    "imagePullPolicy": "Never",
                    "securityContext": {"privileged": True},
                }
            ]
        },
    }
    rc, out = kc("apply", "--dry-run=server", "-f", "-", stdin=json.dumps(pod))
    check(
        rc != 0 and "violates PodSecurity" in out and "restricted" in out,
        "PSA restricted rejects a privileged pod in cashflow",
        out.strip().splitlines()[-1][:160] if out.strip() else "",
    )


# ------------------------------------------------------------------ 6
class Loop(threading.Thread):
    """GETs through the ingress (https, our CA, SNI cashflow.localhost) until stopped."""

    def __init__(self, path: str, expect: int) -> None:
        super().__init__(daemon=True)
        self.path, self.expect = path, expect
        self.results: Counter[str] = Counter()
        self.stop = threading.Event()
        self.ctx = ssl.create_default_context(cafile=str(k3d.TLS_DIR / "ca.crt"))

    def once(self) -> str:
        try:
            with (
                socket.create_connection(("127.0.0.1", k3d.HTTPS_PORT), timeout=5) as raw,
                self.ctx.wrap_socket(raw, server_hostname=k3d.HOST) as tls,
            ):
                tls.settimeout(5)
                tls.sendall(
                    f"GET {self.path} HTTP/1.1\r\nHost: {k3d.HOST}\r\nConnection: close\r\n\r\n".encode()
                )
                head = tls.recv(64).decode("latin-1")
            status = int(head.split(" ", 2)[1])
            return "ok" if status == self.expect else f"status {status}"
        except (OSError, ValueError, IndexError) as exc:
            return type(exc).__name__

    def run(self) -> None:
        while not self.stop.is_set():
            self.results[self.once()] += 1
            time.sleep(0.1)


def deployments_rolled(before: dict[str, str]) -> bool:
    data = kjson("-n", APP_NS, "get", "deployments", "-l", "app.kubernetes.io/instance=cashflow")
    for d in data.get("items", []):
        st, name = d.get("status", {}), d["metadata"]["name"]
        if st.get("observedGeneration", 0) < d["metadata"].get("generation", 0):
            return False
        if d["metadata"].get("generation") == before.get(name):
            return False
        want = d["spec"].get("replicas", 0)
        if (
            st.get("updatedReplicas", 0) < want
            or st.get("availableReplicas", 0) < want
            or st.get("replicas", 0) != want
        ):
            return False
    return True


def proof_upgrade() -> None:
    for path, expect in (("/healthz", 200), ("/api/v1/me", 401)):
        probe = Loop(path, expect).once()
        if not check(
            probe == "ok",
            f"https://{k3d.HOST}:{k3d.HTTPS_PORT}{path} answers {expect} (CA verified)",
            probe,
        ):
            return
    before = {
        d["metadata"]["name"]: d["metadata"]["generation"]
        for d in kjson(
            "-n", APP_NS, "get", "deployments", "-l", "app.kubernetes.io/instance=cashflow"
        ).get("items", [])
    }
    loops = [Loop("/healthz", 200), Loop("/api/v1/me", 401)]
    for loop in loops:
        loop.start()
    marker = time.strftime("%Y%m%dT%H%M%S")
    rc, out = helm(
        "upgrade",
        "cashflow",
        str(k3d.CHART),
        "-n",
        APP_NS,
        "-f",
        str(k3d.CHART / "values-k3d.yaml"),
        "--set",
        "app.logLevel=DEBUG",
        "--set",
        f"podAnnotations.cashflow\\.io/rollout={marker}",
        "--wait",
        "--timeout",
        "10m",
        timeout=720,
    )
    check(
        rc == 0,
        "helm upgrade with a changed value (migrations hook again, then a rolling update)",
        out.strip()[-300:] if rc else "",
    )
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline and not deployments_rolled(before):
        time.sleep(3)
    time.sleep(5)  # a few more requests on the new pods
    for loop in loops:
        loop.stop.set()
        loop.join(timeout=15)
    check(deployments_rolled(before), "every Deployment rolled to the new revision")
    for loop in loops:
        total = sum(loop.results.values())
        bad = {k: v for k, v in loop.results.items() if k != "ok"}
        check(
            total > 50 and not bad,
            f"zero failed requests to {loop.path} during the rollout",
            f"{total} requests, failures {bad or 0}",
        )
    # Back to the committed values (the laptop keeps a clean release).
    helm(
        "upgrade",
        "cashflow",
        str(k3d.CHART),
        "-n",
        APP_NS,
        "-f",
        str(k3d.CHART / "values-k3d.yaml"),
        "--wait",
        "--timeout",
        "10m",
        timeout=720,
    )


# ------------------------------------------------------------------ 7
def mib(q: str) -> float:
    units = {"Ki": 1 / 1024, "Mi": 1, "Gi": 1024}
    for u, f in units.items():
        if q.endswith(u):
            return float(q[: -len(u)]) * f
    return float(q) / (1024 * 1024)


def proof_memory() -> None:
    deadline = time.monotonic() + 180
    out = ""
    while time.monotonic() < deadline:
        rc, out = kc("top", "pods", "-A", "--no-headers")
        if rc == 0 and out.strip() and "error" not in out.lower():
            break
        time.sleep(10)
    rows = []
    for line in out.strip().splitlines():
        parts = line.split()
        if len(parts) >= 4:
            rows.append((parts[0], parts[1], mib(parts[3])))
    print("\n  namespace        pod                                              memory")
    for ns, pod, m in sorted(rows, key=lambda r: (r[0], -r[2])):
        print(f"  {ns:16} {pod:48} {m:7.0f} Mi")
    pods_total = sum(m for _, _, m in rows)
    stack = k3d_containers_mib()
    print(
        f"  pods total (kubectl top) {pods_total:.0f} Mi; the k3d containers (docker stats: "
        f"k3s + containerd + every pod) {sum(stack.values()):.0f} Mi "
        f"({', '.join(f'{k} {v:.0f}' for k, v in sorted(stack.items()))}); "
        f"budget {BUDGET_MIB:.0f} Mi\n"
    )
    check(bool(rows), "kubectl top reports every pod (metrics-server)")
    check(
        pods_total <= BUDGET_MIB, "the running pods fit the 4.5 GB budget", f"{pods_total:.0f} Mi"
    )
    # The whole stack as the host sees it. (kubectl top nodes is not used for the gate: a k3d
    # node may report its host's memory, and two nodes would count it twice.)
    total = sum(stack.values())
    check(
        0 < total <= BUDGET_MIB,
        "the whole k3d core stack fits the 4.5 GB budget",
        f"{total:.0f} Mi",
    )


def k3d_containers_mib() -> dict[str, float]:
    """Memory of each k3d container (server, agent, load balancer) from `docker stats`."""
    r = k3d.run(
        ["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}"],
        capture=True,
        check=False,
        timeout=60,
        echo=False,
    )
    usage: dict[str, float] = {}
    for line in (r.stdout or "").splitlines():
        name, _, rest = line.partition(" ")
        if name.startswith(f"k3d-{k3d.CLUSTER}-"):
            usage[name] = docker_mib(rest.split("/")[0].strip())
    return usage


def docker_mib(q: str) -> float:
    """`1.234GiB`, `512.5MiB`, `900kB` (docker's units) in MiB."""
    units = {
        "KiB": 1 / 1024,
        "MiB": 1,
        "GiB": 1024,
        "kB": 1 / 1048.576,
        "MB": 1 / 1.048576,
        "GB": 953.674,
        "B": 1 / 1048576,
    }
    for unit, factor in units.items():
        if q.endswith(unit):
            return float(q[: -len(unit)]) * factor
    return 0.0


# ------------------------------------------------------------------ 8
LEFTOVER_KINDS = "deployments,statefulsets,replicasets,pods,services,configmaps,secrets,serviceaccounts,jobs,poddisruptionbudgets,horizontalpodautoscalers,ingresses,networkpolicies,persistentvolumeclaims"


def proof_uninstall() -> None:
    rc, out = helm("uninstall", "cashflow", "-n", APP_NS, "--wait", "--timeout", "5m", timeout=360)
    check(rc == 0, "helm uninstall", out.strip()[-200:] if rc else "")
    deadline = time.monotonic() + 120
    left: list[str] = []
    while time.monotonic() < deadline:
        data = kjson(
            "-n", APP_NS, "get", LEFTOVER_KINDS, "-l", "app.kubernetes.io/instance=cashflow"
        )
        left = [f"{i['kind']}/{i['metadata']['name']}" for i in data.get("items", [])]
        if not [x for x in left if not x.startswith("PersistentVolumeClaim/")]:
            break
        time.sleep(3)
    pvcs = [x for x in left if x.startswith("PersistentVolumeClaim/")]
    others = [x for x in left if x not in pvcs]
    check(
        not others, "no object of the release is left after uninstall", ", ".join(others) or "none"
    )
    print(
        f"  kept by design (helm.sh/resource-policy: keep): {', '.join(pvcs) or 'no PVC (embed off)'}"
    )
    external = kjson("-n", APP_NS, "get", "secrets", "-l", "cashflow.io/source=make-k3d-secrets")
    print(
        "  Secrets made outside the chart (make k3d-secrets, kept): "
        + ", ".join(i["metadata"]["name"] for i in external.get("items", []))
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keep", action="store_true", help="skip the final helm uninstall")
    args = parser.parse_args()
    started = time.monotonic()
    proof_install_and_test()
    proof_pod_loss()
    proof_network_policy()
    proof_psa()
    proof_upgrade()
    proof_memory()
    if not args.keep:
        proof_uninstall()
    print(f"\nk3d proof: {len(failures)} failure(s) in {time.monotonic() - started:.0f} s")
    for f in failures:
        print(f"  - {f}")
    sys.exit(len(failures))


if __name__ == "__main__":
    main()
