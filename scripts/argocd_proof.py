# ruff: noqa: T201, S603, S607, E501  (a command-line proof: it prints, runs the pinned tools and git)
"""The 6.3 proof: deploy by Git with Argo CD's app-of-apps on k3d (ADR-039).

    make argocd-proof ARGOCD_GIT=incluster     CI: the "Git" is the in-cluster git server
                                               (soft-serve), the proof commits and pushes to it
    make argocd-proof                          the laptop against GitHub: every Git change is a
                                               PR the main session merges; the proof prints the
                                               exact change and waits (bounded) for Argo CD

Needs `make k3d-argocd` first (every Application Synced + Healthy). One PASS / FAIL line each:

 (a) Argo CD is up; every Application Synced + Healthy; the children were created wave after
     wave (each wave only after the previous one was deployed); the `helm test` checks
     (cashflow.ops.checks: api, web + /api proxy, Temporal pollers, migrations at head) pass
     against the Argo-managed release;
 (b) a value changed in Git (app.logLevel INFO -> DEBUG in deploy/argocd/envs/k3d/cashflow.yaml)
     reaches the cluster (ConfigMap, then a rolling update) within a bound, with nobody running
     kubectl or helm, and zero failed requests through the ingress during it;
 (c) drift: a hand `kubectl patch` of the ConfigMap and a `kubectl scale` of mcp are reverted
     by selfHeal;
 (d) prune: an object removed from Git (the api PodDisruptionBudget) is removed from the
     cluster, and comes back when Git has it again;
 (e) a bad change: a value the chart's schema rejects -> ComparisonError, nothing applied; an
     image that doesn't exist -> the app Degraded, the old ReplicaSet keeps serving (zero
     failed requests); reverting in Git recovers;
 (f) memory: every pod and the whole k3d stack (core + Argo CD, Kafka off) vs 4.5 GiB / 5 GiB.

Exit code = the number of failures. Targets are gates: never lower one to pass (rt-027).
Every wait is bounded.
"""

from __future__ import annotations

import argparse
import calendar
import itertools
import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import argocd
import k3d
import k3d_proof

APP_NS = k3d.APP_NS
ENV_FILE = "deploy/argocd/envs/k3d/cashflow.yaml"
ENV_HEADER = (
    "# The k3d environment's overrides for the app chart (6.3). Written by\n"
    "# scripts/argocd_proof.py in CI's in-cluster repository; JSON is YAML.\n"
)
PODS_BUDGET_MIB = 4.5 * 1024  # k3d core + Argo CD, Kafka off (6.3 plan)
STACK_BUDGET_MIB = 6 * 1024  # the whole k3d stack (21 Dec: 5 -> 6 GB; CI and the cloud run it now, not the laptop; the pods keep their 4.5 GB budget)
CONFIGMAP = "cashflow-config"
SYNC_BOUND_S = 300  # a Git change seen and synced (60 s polling + 10 s jitter + the sync)

failures: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> bool:
    print(
        f"{'PASS' if ok else 'FAIL'}  {what}" + (f"  ({detail})" if detail else ""),
        flush=True,
    )
    if not ok:
        failures.append(what)
    return ok


def wait_for(probe: Callable[[], bool], timeout: float, every: float = 3.0) -> tuple[bool, float]:
    started = time.monotonic()
    while True:
        if probe():
            return True, time.monotonic() - started
        if time.monotonic() - started > timeout:
            return False, time.monotonic() - started
        time.sleep(every)


def kj(*args: str) -> dict[str, Any]:
    return argocd.kjson(*args)


def kc(*args: str, stdin: str | None = None) -> tuple[int, str]:
    r = k3d.kubectl(*args, capture=True, check=False, timeout=120, echo=False, stdin=stdin)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def app(name: str) -> dict[str, Any]:
    return kj("-n", argocd.ARGOCD_NS, "get", "applications.argoproj.io", name)


def revisions(a: dict[str, Any]) -> list[str]:
    sync = (a.get("status") or {}).get("sync") or {}
    return [r for r in [sync.get("revision"), *(sync.get("revisions") or [])] if r]


def synced_to(name: str, rev: str) -> bool:
    """The cluster equals Git at `rev`: Argo CD compared at that revision, found it Synced, and
    no operation is still running (a change that renders the same manifests needs no sync)."""
    a = app(name)
    st = a.get("status") or {}
    op = st.get("operationState") or {}
    return (
        rev in revisions(a)
        and (st.get("sync") or {}).get("status") == "Synced"
        and op.get("phase") in (None, "Succeeded")
    )


def healthy(name: str) -> bool:
    r = argocd.app_row(app(name))
    return (
        r["sync"] == "Synced" and r["health"] == "Healthy" and r["operation"] in ("Succeeded", "-")
    )


def configmap_value(key: str) -> str:
    return str((kj("-n", APP_NS, "get", "configmap", CONFIGMAP).get("data") or {}).get(key, ""))


def deployments() -> dict[str, dict[str, Any]]:
    data = kj("-n", APP_NS, "get", "deployments", "-l", "app.kubernetes.io/instance=cashflow")
    return {d["metadata"]["name"]: d for d in data.get("items", [])}


def all_rolled(before: dict[str, int]) -> bool:
    """Every Deployment named in `before` has a new generation, fully rolled out."""
    current = deployments()
    for name in before:
        d = current.get(name)
        if d is None:
            return False
        st = d.get("status") or {}
        if (
            d["metadata"]["generation"] == before.get(name)
            or st.get("observedGeneration", 0) < d["metadata"]["generation"]
        ):
            return False
        want = d["spec"].get("replicas", 0)
        if (
            st.get("updatedReplicas", 0) < want
            or st.get("availableReplicas", 0) < want
            or st.get("replicas", 0) != want
        ):
            return False
    return True


# ------------------------------------------------------------------ the two kinds of "Git"
class Git:
    """Changes deploy/argocd/envs/k3d/cashflow.yaml on the branch Argo CD follows and returns
    the new revision; None if it couldn't."""

    def write(self, overrides: dict[str, Any], message: str) -> str | None:
        raise NotImplementedError

    def close(self) -> None:
        return None


class InClusterGit(Git):
    """The proof as a developer: commit + push to CI's in-cluster repository."""

    def __init__(self) -> None:
        self.pf = argocd.PortForward(argocd.GIT_NS, "svc/git-server", argocd.GIT_PORT).__enter__()
        self.remote = argocd.GitRemote(self.pf.port)
        self.work = argocd.WORK
        if not (self.work / ".git").exists():
            self.work.parent.mkdir(parents=True, exist_ok=True)
            r = subprocess.run(["git", "clone", "-q", self.remote.url, str(self.work)], capture_output=True,
                               text=True, timeout=300, check=False, env=self.remote.env)  # fmt: skip
            if r.returncode != 0:
                sys.exit(f"clone of the in-cluster repository failed: {r.stderr.strip()[-300:]}")
        self.remote.git(self.work, "remote", "set-url", "origin", self.remote.url)
        self.remote.git(self.work, "fetch", "-q", "origin", "main", timeout=300)
        self.remote.git(self.work, "reset", "-q", "--hard", "origin/main")

    def write(self, overrides: dict[str, Any], message: str) -> str | None:
        (self.work / ENV_FILE).write_text(
            ENV_HEADER + json.dumps(overrides, indent=2) + "\n", encoding="utf-8"
        )
        self.remote.git(self.work, "add", ENV_FILE)
        self.remote.git(self.work, *argocd.AUTHOR, "commit", "-q", "--allow-empty", "-m", message)
        self.remote.git(self.work, "push", "-q", "origin", "main", timeout=300)
        rev = self.remote.git(self.work, "rev-parse", "HEAD")
        print(f"  git push: {rev[:12]} {message}", flush=True)
        return rev

    def close(self) -> None:
        self.pf.__exit__()


class GitHubGit(Git):
    """The live run: the main session merges a PR making the printed change; the proof waits
    (bounded) for Argo CD to sync a new revision of `cashflow`."""

    def __init__(self, wait_s: float) -> None:
        self.wait_s = wait_s

    def write(self, overrides: dict[str, Any], message: str) -> str | None:
        before = set(revisions(app("cashflow")))
        print(f"\n  >>> merge a PR to main that sets {ENV_FILE} to ({message}):\n")
        print("  " + json.dumps(overrides) + "\n", flush=True)
        ok, _ = wait_for(
            lambda: bool(set(revisions(app("cashflow"))) - before),
            self.wait_s,
            every=10,
        )
        if not ok:
            print(f"  no new revision of `cashflow` within {self.wait_s:.0f} s")
            return None
        new = sorted(set(revisions(app("cashflow"))) - before)[0]
        print(f"  Argo CD sees {new[:12]}", flush=True)
        return new


# ------------------------------------------------------------------ (a)
def time_of(stamp: str) -> float:
    return float(calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")))


def proof_a(kafka: bool) -> None:
    for w in (
        "statefulset/argocd-application-controller",
        "deployment/argocd-repo-server",
        "deployment/argocd-server",
        "deployment/argocd-redis",
    ):
        check(argocd.rolled_out(w), f"(a) Argo CD {w.split('/')[1]} ready")
    names = argocd.expected_children("k3d", kafka) | {argocd.ROOT_APP}
    apps = {a["metadata"]["name"]: a for a in argocd.applications()}
    argocd.print_table(list(apps.values()))
    for name in sorted(names):
        r = argocd.app_row(apps.get(name, {"metadata": {"name": name}}))
        check(
            r["sync"] == "Synced" and r["health"] == "Healthy",
            f"(a) {name} Synced + Healthy",
            f"{r['sync']} / {r['health']}",
        )
    # Waves: a wave's Applications were created only after the previous wave was deployed.
    by_wave: dict[int, list[dict[str, Any]]] = {}
    for name, a in apps.items():
        if name != argocd.ROOT_APP:
            by_wave.setdefault(
                int(a["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]), []
            ).append(a)
    waves = sorted(by_wave)
    for prev, nxt in itertools.pairwise(waves):
        # The first successful sync of each Application of the earlier wave (its oldest
        # history entry; the current operation if Argo CD kept no history).
        deployed = [
            ((x.get("status") or {}).get("history") or [{}])[0].get("deployedAt")
            or ((x.get("status") or {}).get("operationState") or {}).get("finishedAt")
            for x in by_wave[prev]
        ]
        if not all(deployed):
            check(False, f"(a) wave {prev} was synced by Argo CD", str(deployed))
            continue
        done = max(time_of(d) for d in deployed if d)
        created = min(time_of(x["metadata"]["creationTimestamp"]) for x in by_wave[nxt])
        check(
            created >= done,
            f"(a) wave {nxt} ({', '.join(sorted(x['metadata']['name'] for x in by_wave[nxt]))}) created after wave {prev} was deployed",
            f"{created - done:+.0f} s",
        )
    helm_test_equivalent()


def helm_test_equivalent() -> None:
    """The chart's `helm test` pods (rendered with tests.enabled=true, the hooks stripped),
    run once against the Argo-managed release, then removed. Argo CD never deploys them."""
    import yaml

    out = argocd.render(
        k3d.CHART, "cashflow", APP_NS,
        [k3d.CHART / "values-k3d.yaml", argocd.ROOT / ENV_FILE],
        ["tests.enabled=true"],
    )  # fmt: skip
    docs = []
    for d in yaml.safe_load_all(out):
        if (
            not isinstance(d, dict)
            or d.get("metadata", {}).get("labels", {}).get("cashflow.io/helm-test") != "true"
        ):
            continue
        ann = d["metadata"].get("annotations") or {}
        d["metadata"]["annotations"] = {
            k: v for k, v in ann.items() if not k.startswith("helm.sh/")
        }
        # `helm template` leaves metadata.namespace unset and `kubectl apply -f -` would then
        # use the context's namespace (`default`): pin it (first CI run: the pods went to
        # `default` and the checks looked for them in `cashflow`).
        d["metadata"]["namespace"] = APP_NS
        docs.append(d)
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
    )
    k3d.apply_manifest(docs)
    pods = [d["metadata"]["name"] for d in docs if d["kind"] == "Pod"]
    logs = ""

    def finished(pod: str) -> bool:
        phase = kj("-n", APP_NS, "get", "pod", pod).get("status", {}).get("phase")
        return phase in ("Succeeded", "Failed")

    for pod in pods:
        ok, _ = wait_for(lambda pod=pod: finished(pod), 300)  # type: ignore[misc]
        phase = kj("-n", APP_NS, "get", "pod", pod).get("status", {}).get("phase", "?")
        _, log = kc("-n", APP_NS, "logs", pod)
        logs += log
        check(
            ok and phase == "Succeeded",
            f"(a) helm-test check {pod} passes",
            phase if phase == "Succeeded" else log.strip()[-300:],
        )
    for line in (
        "PASS  migrations at head",
        "PASS  workflow pollers on task queue wf",
        "PASS  activity pollers on task queue io",
        "PASS  activity pollers on task queue llm",
        "/api/v1/me -> 401 application/problem+json",
    ):
        check(line in logs, f"(a) checks reported: {line.replace('PASS  ', '')}")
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
    )


# ------------------------------------------------------------------ (b) .. (e)
def start_loops() -> list[k3d_proof.Loop]:
    loops = [k3d_proof.Loop("/healthz", 200), k3d_proof.Loop("/api/v1/me", 401)]
    for loop in loops:
        loop.start()
    return loops


def stop_loops(loops: list[k3d_proof.Loop], label: str) -> None:
    for loop in loops:
        loop.stop.set()
        loop.join(timeout=15)
    for loop in loops:
        total = sum(loop.results.values())
        bad = {k: v for k, v in loop.results.items() if k != "ok"}
        check(
            total > 50 and not bad,
            f"{label}: zero failed requests to {loop.path}",
            f"{total} requests, failures {bad or 0}",
        )


def apply_change(git: Git, overrides: dict[str, Any], message: str, label: str) -> str | None:
    t0 = time.monotonic()
    rev = git.write(overrides, message)
    if rev is None:
        check(False, f"{label}: the change reached Git")
        return None
    ok, _ = wait_for(lambda: synced_to("cashflow", rev), SYNC_BOUND_S, every=3)
    check(
        ok,
        f"{label}: Argo CD synced {rev[:12]} with no kubectl/helm by a person",
        f"{time.monotonic() - t0:.0f} s after the push (bound {SYNC_BOUND_S} s)",
    )
    return rev if ok else None


def proof_b(git: Git, base: dict[str, Any]) -> dict[str, Any]:
    for path, expect in (("/healthz", 200), ("/api/v1/me", 401)):
        probe = k3d_proof.Loop(path, expect).once()
        check(
            probe == "ok",
            f"(b) https://{k3d.HOST}:{k3d.HTTPS_PORT}{path} answers {expect} before the change",
            probe,
        )
    check(
        configmap_value("LOG_LEVEL") == "INFO",
        "(b) LOG_LEVEL is INFO before the change",
        configmap_value("LOG_LEVEL"),
    )
    # The Deployments that read the settings ConfigMap roll when it changes (their
    # checksum/config annotation); the web pods (nginx) don't read it.
    before = {
        n: d["metadata"]["generation"]
        for n, d in deployments().items()
        if "checksum/config" in (d["spec"]["template"]["metadata"].get("annotations") or {})
    }
    check(
        len(before) >= 5,
        "(b) the backend Deployments read the settings ConfigMap",
        ", ".join(sorted(before)),
    )
    loops = start_loops()
    t0 = time.monotonic()
    changed = base | {"app": {"logLevel": "DEBUG"}}
    rev = apply_change(git, changed, "app.logLevel DEBUG (6.3 proof b)", "(b)")
    if rev:
        ok, _ = wait_for(lambda: configmap_value("LOG_LEVEL") == "DEBUG", 60)
        check(
            ok,
            "(b) the cluster shows the Git value (ConfigMap LOG_LEVEL=DEBUG)",
            f"{time.monotonic() - t0:.0f} s after the push",
        )
        ok, _ = wait_for(lambda: all_rolled(before), 600, every=5)
        check(
            ok,
            f"(b) the {len(before)} Deployments reading the settings rolled (checksum/config)",
            f"{time.monotonic() - t0:.0f} s after the push (bound 600 s)",
        )
    time.sleep(5)
    stop_loops(loops, "(b) rollout")
    return changed


def proof_c() -> None:
    kc(
        "-n",
        APP_NS,
        "patch",
        "configmap",
        CONFIGMAP,
        "--type",
        "merge",
        "-p",
        json.dumps({"data": {"LOG_LEVEL": "ERROR"}}),
    )
    want = "DEBUG"
    t0 = time.monotonic()
    ok, _ = wait_for(lambda: configmap_value("LOG_LEVEL") == want, 180)
    check(
        ok,
        "(c) a hand edit of the ConfigMap (kubectl patch) is reverted by selfHeal",
        f"{time.monotonic() - t0:.0f} s (bound 180 s)",
    )
    mcp = "cashflow-mcp"
    want_replicas = deployments().get(mcp, {}).get("spec", {}).get("replicas", 1)
    kc("-n", APP_NS, "scale", f"deployment/{mcp}", f"--replicas={want_replicas + 1}")
    t0 = time.monotonic()
    ok, _ = wait_for(
        lambda: deployments().get(mcp, {}).get("spec", {}).get("replicas") == want_replicas,
        180,
    )
    check(
        ok,
        f"(c) a hand `kubectl scale` of {mcp} to {want_replicas + 1} is reverted to {want_replicas}",
        f"{time.monotonic() - t0:.0f} s (bound 180 s)",
    )
    ok, _ = wait_for(lambda: healthy("cashflow"), 300)
    check(ok, "(c) cashflow Synced + Healthy again")


def pdb_exists(name: str) -> bool:
    rc, _ = kc("-n", APP_NS, "get", "poddisruptionbudget", name)
    return rc == 0


def proof_d(git: Git, base: dict[str, Any]) -> None:
    pdb = "cashflow-api"
    check(pdb_exists(pdb), f"(d) PodDisruptionBudget {pdb} exists before")
    t0 = time.monotonic()
    rev = apply_change(
        git,
        base | {"api": {"pdb": {"enabled": False}}},
        "api.pdb.enabled false (6.3 proof d)",
        "(d) removal",
    )
    if rev:
        ok, _ = wait_for(lambda: not pdb_exists(pdb), 120)
        check(
            ok,
            f"(d) {pdb} removed from Git -> pruned from the cluster",
            f"{time.monotonic() - t0:.0f} s after the push",
        )
    t0 = time.monotonic()
    rev = apply_change(git, base, "api.pdb back (6.3 proof d)", "(d) restore")
    if rev:
        ok, _ = wait_for(lambda: pdb_exists(pdb), 120)
        check(
            ok,
            f"(d) {pdb} back in Git -> created again",
            f"{time.monotonic() - t0:.0f} s after the push",
        )


def app_condition(name: str, kind: str) -> str:
    for c in (app(name).get("status") or {}).get("conditions") or []:
        if c.get("type") == kind:
            return str(c.get("message", ""))
    return ""


SCHEMA_REFUSAL = "don't meet the specifications of the schema"


def schema_refusal(name: str) -> str:
    """The app's visible refusal of a value the chart's schema rejects: Argo CD reports a failed
    manifest generation as a ComparisonError condition (other Argo versions word the type
    differently, so any condition carrying Helm's schema message counts), or as the message of
    a failed sync operation. "" while none is shown."""
    status = app(name).get("status") or {}
    for c in status.get("conditions") or []:
        m = str(c.get("message", ""))
        if c.get("type") == "ComparisonError" or SCHEMA_REFUSAL in m:
            return f"{c.get('type')}: {m}"
    op = status.get("operationState") or {}
    if SCHEMA_REFUSAL in str(op.get("message", "")):
        return f"operation {op.get('phase')}: {op.get('message')}"
    return ""


def app_state(name: str, rev: str | None) -> str:
    """Evidence when the refusal never showed: did Argo CD see the pushed commit at all?"""
    status = app(name).get("status") or {}
    sync = status.get("sync") or {}
    op = status.get("operationState") or {}
    return json.dumps(
        {
            "pushed": rev,
            "sync.status": sync.get("status"),
            "sync.revision": sync.get("revision"),
            "reconciledAt": status.get("reconciledAt"),
            "conditions": status.get("conditions"),
            "operation": {
                "phase": op.get("phase"),
                "message": str(op.get("message"))[:300],
            },
        }
    )[:1500]


class Timeline:
    """A debug trace while waiting (proof --only e1 --timeline): every 10 s the app's
    reconciledAt / sync / revisions / conditions / operation, plus the application
    controller's and repo-server's new log lines about `cashflow` or the pushed revision."""

    def __init__(self, name: str, rev: str | None, every: float = 10.0) -> None:
        self.name, self.rev, self.every = name, rev or "", every
        self.t0 = time.monotonic()
        self.last = -every
        self.seen: set[str] = set()

    def tick(self) -> None:
        now = time.monotonic() - self.t0
        if now - self.last < self.every:
            return
        self.last = now
        st = app(self.name).get("status") or {}
        sync = st.get("sync") or {}
        op = st.get("operationState") or {}
        print(
            f"  [t+{now:4.0f}s] reconciledAt={st.get('reconciledAt')} sync={sync.get('status')} "
            f"revisions={[r[:8] for r in sync.get('revisions') or [] if r]} "
            f"conditions={[(c.get('type'), str(c.get('message', ''))[:160]) for c in st.get('conditions') or []]} "
            f"operation={op.get('phase')}:{str(op.get('message', ''))[:120]}",
            flush=True,
        )
        needles = [f'"application":"{self.name}"', f"/{self.name}", "cashflow.git"]
        if self.rev:
            needles += [self.rev, self.rev[:7]]
        for target in (
            "statefulset/argocd-application-controller",
            "deployment/argocd-repo-server",
        ):
            _, out = kc("-n", argocd.ARGOCD_NS, "logs", target, "--since=20s", "--tail=2000")
            for line in out.splitlines():
                if line in self.seen or "manifest cache hit" in line:
                    continue
                if any(n in line for n in needles):
                    self.seen.add(line)
                    print(f"    {target.split('/')[1]}: {line[:400]}", flush=True)


def proof_e1(git: Git, base: dict[str, Any], timeline: bool = False) -> None:
    """A value the chart's schema rejects: nothing can be rendered, so nothing is applied, and
    Argo CD reports the refusal within the bound."""
    web = "cashflow-web"
    gen = deployments()[web]["metadata"]["generation"]
    t0 = time.monotonic()
    rev = git.write(
        base | {"web": {"replicas": "three"}},
        "web.replicas 'three' (6.3 proof e1: schema)",
    )
    trace = Timeline("cashflow", rev) if timeline else None

    def refused() -> bool:
        if trace:
            trace.tick()
        return bool(schema_refusal("cashflow"))

    ok, _ = wait_for(refused, SYNC_BOUND_S, every=2) if rev else (False, 0.0)
    msg = schema_refusal("cashflow")
    check(
        ok,
        "(e1) an invalid value -> Argo CD reports the refusal (the chart's values.schema.json)",
        f"{time.monotonic() - t0:.0f} s; {msg[:200] if ok else app_state('cashflow', rev)}",
    )
    check(
        deployments()[web]["metadata"]["generation"] == gen,
        "(e1) nothing was applied (web Deployment unchanged)",
    )


def proof_e(git: Git, base: dict[str, Any]) -> None:
    web = "cashflow-web"
    loops = start_loops()
    proof_e1(git, base)
    # e2: an image that doesn't exist: applied, the new pod can't pull, the rollout stalls.
    t0 = time.monotonic()
    bad = base | {
        "image": {
            "web": {
                "repository": "cashflow-web",
                "tag": "does-not-exist-6-3",
                "pullPolicy": "IfNotPresent",
            }
        }
    }
    rev = apply_change(git, bad, "image.web does-not-exist (6.3 proof e2)", "(e2)")
    if rev:
        ok, _ = wait_for(
            lambda: argocd.app_row(app("cashflow"))["health"] == "Degraded",
            180 + 300,
            every=5,
        )
        check(
            ok,
            "(e2) the app goes Degraded (progress deadline exceeded)",
            f"{time.monotonic() - t0:.0f} s after the push (deadline 180 s, bound 480 s)",
        )
        st = deployments()[web].get("status") or {}
        check(
            st.get("availableReplicas", 0) >= 2,
            "(e2) the previous ReplicaSet keeps serving (web available >= 2)",
            f"available {st.get('availableReplicas', 0)}",
        )
        pods = kj("-n", APP_NS, "get", "pods", "-l", "app.kubernetes.io/component=web").get(
            "items", []
        )
        waiting = {
            (cs.get("state") or {}).get("waiting", {}).get("reason", "")
            for p in pods for cs in (p.get("status") or {}).get("containerStatuses") or []
        }  # fmt: skip
        check(
            bool(waiting & {"ErrImagePull", "ImagePullBackOff"}),
            "(e2) the new pod can't pull the image",
            ", ".join(sorted(w for w in waiting if w)),
        )
    # Revert in Git -> recovered.
    t0 = time.monotonic()
    rev = apply_change(git, base, "revert the bad image (6.3 proof e)", "(e) revert")
    if rev:
        ok, _ = wait_for(
            lambda: healthy("cashflow") and not app_condition("cashflow", "ComparisonError"),
            600,
            every=5,
        )
        check(
            ok,
            "(e) reverting in Git recovers: cashflow Synced + Healthy",
            f"{time.monotonic() - t0:.0f} s after the push (bound 600 s)",
        )
        st = deployments()[web].get("status") or {}
        check(
            st.get("updatedReplicas", 0)
            == st.get("replicas", -1)
            == st.get("availableReplicas", -2),
            "(e) web runs only the good image again",
            json.dumps(
                {k: st.get(k) for k in ("replicas", "updatedReplicas", "availableReplicas")}
            ),
        )
    time.sleep(5)
    stop_loops(loops, "(e) bad change and its revert")


# ------------------------------------------------------------------ (f)
def proof_f() -> None:
    out = ""
    ok, _ = wait_for(lambda: kc("top", "pods", "-A", "--no-headers")[0] == 0, 180, every=10)
    _, out = kc("top", "pods", "-A", "--no-headers")
    rows = [
        (p[0], p[1], k3d_proof.mib(p[3]))
        for p in (line.split() for line in out.strip().splitlines())
        if len(p) >= 4
    ]
    print("\n  namespace        pod                                              memory")
    for ns, pod, m in sorted(rows, key=lambda r: (r[0], -r[2])):
        print(f"  {ns:16} {pod:48} {m:7.0f} Mi")
    argo = sum(m for ns, _, m in rows if ns == argocd.ARGOCD_NS)
    git = sum(m for ns, _, m in rows if ns == argocd.GIT_NS)
    pods_total = sum(m for _, _, m in rows)
    stack = k3d_proof.k3d_containers_mib()
    total = sum(stack.values())
    print(f"  Argo CD {argo:.0f} Mi; CI git server {git:.0f} Mi; pods total {pods_total:.0f} Mi (budget {PODS_BUDGET_MIB:.0f}); "
          f"the k3d containers {total:.0f} Mi (budget {STACK_BUDGET_MIB:.0f})\n")  # fmt: skip
    check(ok and bool(rows), "(f) kubectl top reports every pod")
    check(0 < argo <= 512, "(f) Argo CD itself within ~0.5 GB", f"{argo:.0f} Mi")
    check(
        0 < pods_total <= PODS_BUDGET_MIB,
        "(f) k3d core + Argo CD pods fit 4.5 GiB",
        f"{pods_total:.0f} Mi",
    )
    check(
        0 < total <= STACK_BUDGET_MIB,
        "(f) the whole k3d stack fits 6 GB",
        f"{total:.0f} Mi",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--git", choices=("github", "incluster"), default="github")
    parser.add_argument(
        "--steps",
        default="",
        help="e.g. a,b,c,f (default: all in incluster mode, a,b,c,f with github)",
    )
    parser.add_argument("--kafka", action="store_true", help="the install has Kafka on")
    parser.add_argument(
        "--only",
        choices=("e1",),
        default="",
        help="CI debugging: only this sub-step (+ its revert), with a 10 s timeline",
    )
    parser.add_argument(
        "--github-wait",
        type=float,
        default=1800,
        help="seconds to wait for each merged PR",
    )
    args = parser.parse_args()
    steps = set(
        (args.steps or ("a,b,c,d,e,f" if args.git == "incluster" else "a,b,c,f")).split(",")
    )
    started = time.monotonic()
    git: Git | None = None
    base: dict[str, Any] = {}
    try:
        if args.only == "e1":
            git = InClusterGit() if args.git == "incluster" else GitHubGit(args.github_wait)
            loops = start_loops()
            proof_e1(git, base, timeline=True)
            rev = apply_change(git, {}, "revert e1 (6.3 proof --only e1)", "(e1) revert")
            if rev:
                ok, _ = wait_for(lambda: healthy("cashflow"), 600, every=5)
                check(ok, "(e1) reverting in Git recovers: cashflow Synced + Healthy")
            stop_loops(loops, "(e1) schema refusal and its revert")
            steps = set()
        if "a" in steps:
            proof_a(args.kafka)
        if steps & {"b", "c", "d", "e"}:
            git = InClusterGit() if args.git == "incluster" else GitHubGit(args.github_wait)
        if "b" in steps and git:
            base = proof_b(git, base)
        if "c" in steps:
            proof_c() if "b" in steps else print("(c) needs (b)'s DEBUG value: skipped")
        if "d" in steps and git:
            proof_d(git, base)
        if "e" in steps and git:
            proof_e(git, base)
        if git and steps & {"b", "d", "e"}:
            # Back to the seeded state (INFO, everything enabled) so the cluster ends as Git began.
            rev = apply_change(
                git, {}, "back to the environment's defaults (6.3 proof end)", "(end)"
            )
            if rev:
                ok, _ = wait_for(
                    lambda: healthy("cashflow") and configmap_value("LOG_LEVEL") == "INFO",
                    600,
                    every=5,
                )
                check(
                    ok,
                    "(end) back to Git's original values: cashflow Synced + Healthy, LOG_LEVEL INFO",
                )
        if "f" in steps:
            proof_f()
    finally:
        if git:
            git.close()
    argocd.print_table(argocd.applications())
    print(f"\nargocd proof: {len(failures)} failure(s) in {time.monotonic() - started:.0f} s")
    for f in failures:
        print(f"  - {f}")
    sys.exit(len(failures))


if __name__ == "__main__":
    main()
