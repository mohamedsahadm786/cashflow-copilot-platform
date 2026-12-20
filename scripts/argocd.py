# ruff: noqa: T201, S603, S607, E501  (a command-line tool: it prints, runs the pinned tools and git)
"""Argo CD on k3d: install, the app-of-apps, repository access, status (6.3, ADR-039).

    make k3d-argocd                the cluster, images, TLS, Secrets (as 6.2a), then `deploy`
    argocd.py deploy [--git github|incluster] [--kafka]
                                   Argo CD (chart argo-cd 10.18.3, v3.6.2) -> the repository
                                   Secret -> the bootstrap (locked `default` project, the root's
                                   project, the root Application) -> every Application Synced +
                                   Healthy, wave by wave (bounded)
    make argocd-repo-key           an ed25519 deploy key in var/argocd/ (git-ignored), the exact
                                   `gh api` command that registers it read-only, the repository
                                   Secret from the private key (stdin, never a file in the repo)
    make argocd-repo-key-revoke    the commands that remove it again
    make argocd-status             every Application: wave, sync, health, revision, operation
    make argocd-ui                 the admin password + a bounded port-forward to the UI
    argocd.py check                offline (make helm-check): schemas, the project's rules
                                   against every child's rendered objects, PSA, chart digests

The repository: ARGOCD_REPO_URL (or --repo-url), else the `origin` remote turned into its SSH
URL; never written to the repo. `--git incluster` (CI) runs soft-serve in the cluster
(deploy/argocd/git-server/) seeded with this repo's deploy/ tree instead of GitHub.

Every wait is bounded. Secret values never pass through a command line: Secrets are applied
from a manifest on stdin. Needs PyYAML (the Makefile runs it with pyyaml==6.0.3).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import datetime as dt
import fnmatch
import itertools
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import k3d  # noqa: E402
import k8s_tools  # noqa: E402

ARGOCD_NS = "argocd"
GIT_NS = "argocd-git"
RELEASE = "argocd"
ARGOCD_VALUES = ROOT / "deploy/helm/values/argocd-k3d.yaml"
APPS_CHART = ROOT / "deploy/argocd/apps"
ENVS = ROOT / "deploy/argocd/envs"
NAMESPACES_DIR = ROOT / "deploy/argocd/namespaces"
GIT_SERVER_MANIFEST = ROOT / "deploy/argocd/git-server/git-server.yaml"
VAR = ROOT / "var/argocd"
GIT_VAR = VAR / "git-server"
DEPLOY_KEY = VAR / "deploy_key"
REPO_SECRET = "repo-cashflow"  # noqa: S105  (a Secret's name, not a value)
ROOT_APP = "cashflow-root"
PROJECT = "cashflow"
INCLUSTER_HOST = f"git-server.{GIT_NS}.svc.cluster.local"
GIT_PORT = 23231
INCLUSTER_URL = f"ssh://git@{INCLUSTER_HOST}:{GIT_PORT}/cashflow.git"
UI_PORT = 8444
# The upstream charts the children pull from Helm repositories -> their k3d.UPSTREAM_CHARTS key
# (the .tgz SHA-256 we pin; `check` proves each repository's index lists that digest).
UPSTREAM_KEYS = {
    "cloudnative-pg": "cloudnative-pg",
    "temporal": "temporal",
    "strimzi-kafka-operator": "strimzi",
    "kyverno": "kyverno",
    # 6.6 (ADR-042): the EKS environment's add-ons.
    "aws-load-balancer-controller": "aws-load-balancer-controller",
    "external-secrets": "external-secrets",
}
# The order the waves must give (6.3 plan): operators -> data -> Temporal -> Kafka -> app -> CDC.
WAVE_ORDER = [
    {"namespaces"},
    {"aws-load-balancer-controller", "external-secrets"},  # 6.6: EKS add-ons (their CRDs)
    {"kyverno"},  # 6.4: the admission engine, then the image policies, before any workload
    {"image-policy"},
    {"cnpg-operator", "strimzi-operator"},
    {"platform-dev", "eks-platform"},  # the data services (k3d) / their cloud glue (EKS)
    {"temporal"},
    {"odoo"},  # 6.6 amendment: the in-cluster demo ERP (EKS), before the app's seed connects to it
    {"kafka-platform"},
    {"cashflow"},
    {"kafka-cdc"},
]
# check(): each environment's children as rendered (env, kafka) -> {app: manifests}, for the
# 6.6 EKS checks (scripts/eks_check.py) that look inside them.
LAST_RENDERS: dict[tuple[str, bool], dict[str, str]] = {}
CLUSTER_SCOPED = {
    "Namespace", "CustomResourceDefinition", "ClusterRole", "ClusterRoleBinding",
    "MutatingWebhookConfiguration", "ValidatingWebhookConfiguration", "PriorityClass",
    "StorageClass", "PersistentVolume", "APIService", "IngressClass", "GatewayClass",
    "ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding", "RuntimeClass",
    "ImageValidatingPolicy", "ValidatingPolicy", "MutatingPolicy", "GeneratingPolicy",
    "DeletingPolicy", "ClusterPolicy", "ClusterPolicyReport",
    # 6.6: External Secrets' and the AWS Load Balancer Controller's cluster-wide kinds.
    "ClusterSecretStore", "ClusterExternalSecret", "ClusterGenerator", "ClusterPushSecret",
    "IngressClassParams",
}  # fmt: skip


# ------------------------------------------------------------------ small helpers
def kubectl(*args: str, **kw: Any) -> subprocess.CompletedProcess[str]:
    return k3d.kubectl(*args, **kw)


def kjson(*args: str) -> dict[str, Any]:
    r = kubectl(*args, "-o", "json", capture=True, check=False, timeout=60, echo=False)
    if r.returncode != 0 or not r.stdout.strip():
        return {}
    try:
        data: dict[str, Any] = json.loads(r.stdout)
    except json.JSONDecodeError:
        return {}
    return data


def ensure_namespace(name: str, level: str) -> None:
    k3d.apply_manifest(
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {
                "name": name,
                "labels": {
                    "pod-security.kubernetes.io/enforce": level,
                    "pod-security.kubernetes.io/enforce-version": "v1.37",
                    "pod-security.kubernetes.io/warn": "restricted",
                    "pod-security.kubernetes.io/audit": "restricted",
                },
            },
        }
    )


def git_tool(name: str) -> str:
    """ssh / ssh-keygen: on PATH, else Git for Windows' copies (usr/bin), which PowerShell's
    PATH doesn't include (the 6.2a openssl lesson)."""
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        for base in (
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            candidate = Path(base) / "Git" / "usr" / "bin" / f"{name}.exe"
            if base and candidate.is_file():
                return str(candidate)
    sys.exit(f"{name} not found: install Git for Windows (it ships OpenSSH) or OpenSSH")


def keygen(path: Path, comment: str) -> None:
    """An ed25519 key pair (no passphrase: a machine key) unless one exists."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        k3d.run(
            [
                git_tool("ssh-keygen"),
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                comment,
                "-f",
                str(path),
            ],
            timeout=60,
        )
    path.chmod(0o600)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class PortForward:
    """`kubectl port-forward` to 127.0.0.1, as a context manager; ready within 30 s or exit."""

    def __init__(self, namespace: str, target: str, remote: int, local: int = 0) -> None:
        self.namespace, self.target, self.remote = namespace, target, remote
        self.port = local or free_port()
        self.proc: subprocess.Popen[str] | None = None

    def __enter__(self) -> PortForward:
        self.proc = subprocess.Popen(
            [k3d.tool("kubectl"), "--context", k3d.CONTEXT, "-n", self.namespace, "port-forward",
             "--address", "127.0.0.1", self.target, f"{self.port}:{self.remote}"],
            env=k3d.env(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                sys.exit(
                    f"port-forward to {self.namespace}/{self.target} ended: {self.proc.stderr.read() if self.proc.stderr else ''}"
                )
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=2):
                    return self
            except OSError:
                time.sleep(0.5)
        self.__exit__()
        sys.exit(f"port-forward to {self.namespace}/{self.target} not ready in 30 s")

    def __exit__(self, *_: object) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# ------------------------------------------------------------------ the repository URL
GITHUB = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+)/([^/]+?)(?:\.git)?/?$"
)


def repo_url(explicit: str | None) -> str:
    """ARGOCD_REPO_URL / --repo-url, else `origin` as an SSH URL (the deploy key is SSH)."""
    url = explicit or os.environ.get("ARGOCD_REPO_URL", "")
    if not url:
        r = k3d.run(
            ["git", "-C", str(ROOT), "remote", "get-url", "origin"],
            capture=True,
            timeout=30,
            echo=False,
        )
        url = r.stdout.strip()
    m = GITHUB.match(url)
    if m:
        return f"ssh://git@github.com/{m.group(1)}/{m.group(2)}.git"
    if url.startswith("ssh://"):
        return url
    sys.exit(f"repository URL {url!r}: expected a GitHub URL or an ssh:// URL (ARGOCD_REPO_URL)")


def github_repo(url: str) -> tuple[str, str]:
    m = GITHUB.match(url)
    if not m:
        sys.exit(f"{url} is not a GitHub repository URL")
    return m.group(1), m.group(2)


def repo_secret(url: str, key: Path) -> None:
    """Argo CD's declarative repository: a Secret labelled secret-type=repository, the private
    key read from var/ and sent on stdin (never a command line, never the repo)."""
    k3d.apply_manifest(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "type": "Opaque",
            "metadata": {
                "name": REPO_SECRET,
                "namespace": ARGOCD_NS,
                "labels": {
                    "argocd.argoproj.io/secret-type": "repository",
                    "app.kubernetes.io/part-of": "cashflow-copilot",
                },
            },
            "data": {
                "type": k3d.b64("git"),
                "name": k3d.b64("cashflow"),
                "url": k3d.b64(url),
                "sshPrivateKey": k3d.b64(key.read_bytes()),
            },
        }
    )
    print(f"repository Secret {ARGOCD_NS}/{REPO_SECRET} -> {url}")


# ------------------------------------------------------------------ install
def crd_established(name: str) -> bool:
    return kubectl("wait", "--for=condition=Established", f"crd/{name}", "--timeout=10s",
                   capture=True, check=False, echo=False).returncode == 0  # fmt: skip


def rolled_out(kind_name: str, namespace: str = ARGOCD_NS) -> bool:
    return kubectl("-n", namespace, "rollout", "status", kind_name, "--timeout=10s",
                   capture=True, check=False, echo=False).returncode == 0  # fmt: skip


def env_fixture(env: str) -> list[Path]:
    """6.6: an environment whose apps need this session's infrastructure (eks-demo) renders
    offline with its test fixture (deploy/argocd/envs/<env>/tests/infra.yaml): the same
    shape as Terraform's gitops_values, documentation values only."""
    fixture = ENVS / env / "tests" / "infra.yaml"
    return [fixture] if fixture.exists() else []


def env_app_fixtures(env: str) -> dict[str, list[Path]]:
    """6.6: per child, a test overlay for values that only a release provides (digests, the
    KMS public key): deploy/argocd/envs/<env>/tests/apps/<app>.yaml."""
    folder = ENVS / env / "tests" / "apps"
    return {p.stem: [p] for p in sorted(folder.glob("*.yaml"))} if folder.exists() else {}


def install(extra_hosts: Path | None, extra_values: list[Path] | None = None) -> None:
    ensure_namespace(ARGOCD_NS, "restricted")
    cmd = [
        "upgrade", "--install", RELEASE, str(k3d.upstream_chart("argo-cd")),
        "--namespace", ARGOCD_NS, "-f", str(ARGOCD_VALUES), k3d.WAIT, "--timeout", "10m",
    ]  # fmt: skip
    for extra in extra_values or []:
        cmd += ["-f", str(extra)]
    if extra_hosts is not None:
        cmd += ["--set-file", f"configs.ssh.extraHosts={extra_hosts.as_posix()}"]
    k3d.helm(*cmd, timeout=720)
    for crd in ("applications.argoproj.io", "appprojects.argoproj.io"):
        k3d.wait_until(f"CRD {crd} established", lambda crd=crd: crd_established(crd), 120)
    for workload in ("statefulset/argocd-application-controller", "deployment/argocd-repo-server",
                     "deployment/argocd-server", "deployment/argocd-redis"):  # fmt: skip
        k3d.wait_until(f"{workload} ready", lambda w=workload: rolled_out(w), 300)


# ------------------------------------------------------------------ CI's in-cluster git server
class GitRemote:
    """The in-cluster repository through a port-forward, as its admin (the proof's
    "developer"): soft-serve commands over SSH and git push. Host key pinned."""

    def __init__(self, port: int) -> None:
        self.port = port
        host_type, host_key = (GIT_VAR / "host.pub").read_text(encoding="ascii").split()[:2]
        known = GIT_VAR / "known_hosts_local"
        known.write_text(f"[127.0.0.1]:{port} {host_type} {host_key}\n", encoding="ascii")
        self.ssh = [
            git_tool("ssh"), "-i", (GIT_VAR / "admin").as_posix(), "-o", "IdentitiesOnly=yes",
            "-o", f"UserKnownHostsFile={known.as_posix()}", "-o", "StrictHostKeyChecking=yes",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-p", str(port),
        ]  # fmt: skip
        self.url = f"ssh://git@127.0.0.1:{port}/cashflow.git"
        ssh_cmd = " ".join(
            shlex.quote(Path(a).as_posix() if i == 0 else a) for i, a in enumerate(self.ssh)
        )
        self.env = os.environ | {"GIT_SSH_COMMAND": ssh_cmd, "GIT_TERMINAL_PROMPT": "0"}

    def soft(self, *args: str, ok_if: str = "") -> None:
        r = subprocess.run(
            [*self.ssh, "git@127.0.0.1", *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if r.returncode != 0 and not (ok_if and ok_if in (r.stdout + r.stderr).lower()):
            sys.exit(
                f"soft-serve `{' '.join(args[:3])}` failed: {(r.stdout + r.stderr).strip()[-300:]}"
            )

    def git(self, work: Path, *args: str, timeout: float = 120) -> str:
        r = subprocess.run(["git", "-C", str(work), *args], capture_output=True, text=True,
                           timeout=timeout, check=False, env=self.env)  # fmt: skip
        if r.returncode != 0:
            sys.exit(f"git {' '.join(args[:2])} failed: {(r.stdout + r.stderr).strip()[-400:]}")
        return r.stdout.strip()


WORK = GIT_VAR / "work"
AUTHOR = ["-c", "user.name=cashflow-ci", "-c", "user.email=ci@cashflow.invalid"]


def seed_repository(remote: GitRemote) -> str:
    """A fresh clone-to-be with this repo's deploy/ tree as one commit on main; pushed."""
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    shutil.copytree(ROOT / "deploy", WORK / "deploy")
    remote.git(WORK, "init", "-q", "-b", "main")
    remote.git(WORK, "config", "core.autocrlf", "false")
    remote.git(WORK, "add", "-A")
    remote.git(WORK, *AUTHOR, "commit", "-q", "-m", "seed: deploy/ tree of this checkout")
    remote.git(WORK, "remote", "add", "origin", remote.url)
    remote.git(WORK, "push", "-q", "--force", "origin", "main", timeout=300)
    return remote.git(WORK, "rev-parse", "HEAD")


def git_server_up() -> Path:
    """soft-serve in `argocd-git`: host, admin and Argo CD keys made at run time (var/), the
    repository `cashflow` (private), Argo CD's user read-only on it, seeded with deploy/.
    Returns the known_hosts line file for Argo CD."""
    keygen(GIT_VAR / "host", "cashflow-ci-git-host")
    keygen(GIT_VAR / "admin", "cashflow-ci-admin")
    keygen(GIT_VAR / "argocd", "argocd-ci-read-only")
    ensure_namespace(GIT_NS, "restricted")
    k3d.apply_manifest(
        k3d.secret(
            "git-server-keys",
            GIT_NS,
            {
                "ssh_host_ed25519_key": (GIT_VAR / "host").read_text(encoding="ascii"),
                "admin.pub": (GIT_VAR / "admin.pub").read_text(encoding="ascii").strip(),
            },
        )
    )
    kubectl(
        "apply", "--server-side", "--force-conflicts", "-f", str(GIT_SERVER_MANIFEST), capture=True
    )
    k3d.wait_until(
        "the in-cluster git server ready", lambda: rolled_out("deployment/git-server", GIT_NS), 300
    )
    host_type, host_key = (GIT_VAR / "host.pub").read_text(encoding="ascii").split()[:2]
    known = GIT_VAR / "known_hosts_argocd"
    known.write_text(f"[{INCLUSTER_HOST}]:{GIT_PORT} {host_type} {host_key}\n", encoding="ascii")
    with PortForward(GIT_NS, "svc/git-server", GIT_PORT) as pf:
        remote = GitRemote(pf.port)
        remote.soft("repo", "create", "cashflow", "-p", ok_if="already exists")
        remote.soft("user", "create", "argocd", ok_if="already exists")
        argo_pub = (GIT_VAR / "argocd.pub").read_text(encoding="ascii").split()[:2]
        remote.soft("user", "add-pubkey", "argocd", *argo_pub, ok_if="already")
        remote.soft("repo", "collab", "add", "cashflow", "argocd", "read-only", ok_if="already")
        head = seed_repository(remote)
    print(f"in-cluster git: {INCLUSTER_URL} seeded at {head[:12]} (argocd: read-only)")
    return known


# ------------------------------------------------------------------ bootstrap + wait
def render(chart: Path, release: str, namespace: str, values: list[Path] | None = None,
           sets: list[str] | None = None) -> str:  # fmt: skip
    cmd = [
        k3d.tool("helm"),
        "template",
        release,
        str(chart),
        "--namespace",
        namespace,
        "--kube-version",
        "1.37.2",
    ]
    for v in values or []:
        cmd += ["-f", str(v)]
    for s in sets or []:
        cmd += ["--set", s]
    return k3d.run(cmd, capture=True, timeout=120, echo=False).stdout


def bootstrap(
    url: str, revision: str, env: str, kafka: bool | None, infra: Path | None = None
) -> None:
    """The locked `default` project, the root's project and the root Application, rendered
    from deploy/argocd/envs/<env>/ with the repository URL and applied server-side.
    `infra` (6.6, EKS): a values file `infra: {...}` (Terraform's gitops_values output)."""
    sets = [f"repoURL={url}", f"targetRevision={revision}"]
    if kafka is not None:
        sets.append(f"kafka.enabled={'true' if kafka else 'false'}")
    manifest = render(ENVS / env, "bootstrap", ARGOCD_NS, [infra] if infra else None, sets=sets)
    kubectl("apply", "--server-side", "--force-conflicts", "-f", "-", stdin=manifest, capture=True)
    print(f"bootstrap applied: {ROOT_APP} -> {url} @ {revision} (deploy/argocd/envs/{env})")


def applications() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = kjson("-n", ARGOCD_NS, "get", "applications.argoproj.io").get(
        "items", []
    )
    return items


def app_row(app: dict[str, Any]) -> dict[str, str]:
    st = app.get("status") or {}
    op = st.get("operationState") or {}
    sync = st.get("sync") or {}
    rev = sync.get("revision") or ",".join(sync.get("revisions") or [])
    conditions = ", ".join(c.get("type", "") for c in st.get("conditions") or [])
    return {
        "name": app["metadata"]["name"],
        "wave": (app["metadata"].get("annotations") or {}).get("argocd.argoproj.io/sync-wave", "-"),
        "sync": sync.get("status", "?"),
        "health": (st.get("health") or {}).get("status", "?"),
        "revision": rev[:8],
        "operation": op.get("phase", "-"),
        "conditions": conditions,
    }


def print_table(apps: list[dict[str, Any]]) -> None:
    rows = sorted(
        (app_row(a) for a in apps),
        key=lambda r: (int(r["wave"]) if r["wave"].lstrip("-").isdigit() else -99, r["name"]),
    )
    print(
        f"  {'application':18} {'wave':>4}  {'sync':10} {'health':12} {'revision':9} {'operation':10} conditions"
    )
    for r in rows:
        print(
            f"  {r['name']:18} {r['wave']:>4}  {r['sync']:10} {r['health']:12} {r['revision']:9} {r['operation']:10} {r['conditions']}"
        )


def expected_children(env: str, kafka: bool) -> set[str]:
    import yaml

    out = render(APPS_CHART, "cashflow-apps", ARGOCD_NS, [ENVS / env / "apps.yaml", *env_fixture(env)],
                 ["repoURL=ssh://render.invalid/x.git", f"kafka.enabled={'true' if kafka else 'false'}"])  # fmt: skip
    return {
        d["metadata"]["name"]
        for d in yaml.safe_load_all(out)
        if isinstance(d, dict) and d.get("kind") == "Application"
    }


def all_done(names: set[str]) -> bool:
    apps = {a["metadata"]["name"]: a for a in applications()}
    for name in names:
        a = apps.get(name)
        if a is None:
            return False
        r = app_row(a)
        if (
            r["sync"] != "Synced"
            or r["health"] != "Healthy"
            or r["operation"] not in ("Succeeded", "-")
        ):
            return False
    return True


LBC_NS, LBC_SECRET, LBC_WEBHOOK = "kube-system", "aws-load-balancer-tls", "aws-load-balancer-webhook"


def lbc_webhook_ca_repair() -> bool:
    """6.6 EKS: make the AWS Load Balancer Controller's webhooks trust the certificate it serves.

    The chart creates a self-signed CA + serving certificate at EVERY render (Argo CD renders
    without `lookup`); a retried first sync can leave the webhooks' caBundle from one render and
    the Secret from another (17 Dec live: "x509: certificate signed by unknown authority" on
    every TargetGroupBinding). The Secret is what the controller serves, so its ca.crt wins:
    patch both webhook configurations to it and restart the controller. ignoreDifferences on
    the three objects (envs/eks-demo/apps.yaml) keep Argo CD from undoing it. True = repaired."""
    secret = kjson("-n", LBC_NS, "get", "secret", LBC_SECRET)
    ca = (secret.get("data") or {}).get("ca.crt", "")
    if not ca:
        return False
    repaired = False
    for kind in ("mutatingwebhookconfiguration", "validatingwebhookconfiguration"):
        cfg = kjson("get", kind, LBC_WEBHOOK)
        hooks = cfg.get("webhooks") or []
        bad = [i for i, h in enumerate(hooks) if (h.get("clientConfig") or {}).get("caBundle") != ca]
        if not bad:
            continue
        ops = [{"op": "replace", "path": f"/webhooks/{i}/clientConfig/caBundle", "value": ca} for i in bad]
        r = kubectl("patch", kind, LBC_WEBHOOK, "--type", "json", "-p", json.dumps(ops),
                    capture=True, check=False, timeout=60, echo=False)  # fmt: skip
        print(f"lbc webhook CA: {kind} had {len(bad)} webhook(s) trusting another CA -> "
              f"{'patched to the served certificate' if r.returncode == 0 else 'PATCH FAILED ' + (r.stderr or '').strip()[:200]}")  # fmt: skip
        repaired = repaired or r.returncode == 0
    if repaired:
        kubectl("-n", LBC_NS, "rollout", "restart", "deployment/aws-load-balancer-controller",
                capture=True, check=False, timeout=60, echo=False)  # fmt: skip
        kubectl("-n", LBC_NS, "rollout", "status", "deployment/aws-load-balancer-controller",
                "--timeout=180s", capture=True, check=False, timeout=200, echo=False)  # fmt: skip
        print("lbc webhook CA: controller restarted on the same certificate")
    return repaired


def wait_apps(env: str, kafka: bool, timeout: float) -> None:
    names = expected_children(env, kafka) | {ROOT_APP}
    deadline = time.monotonic() + timeout
    last = 0.0
    last_resync = time.monotonic()
    while not all_done(names):
        # EKS: a webhook CA that doesn't match the served certificate blocks every
        # TargetGroupBinding; repair it, then ask again for the syncs it made fail.
        if env.startswith("eks") and lbc_webhook_ca_repair():
            resync()
        # EKS: an app whose sync operation failed (e.g. a first-install race: Synced + Healthy
        # now, but the last operation is Failed after its retries) holds the root's waves forever;
        # Argo CD never retries it on its own (19 Dec live: external-secrets, wave 1). Ask again,
        # at most every 5 minutes.
        if env.startswith("eks") and time.monotonic() - last_resync > 300:
            failed = [a["metadata"]["name"] for a in applications()
                      if app_row(a)["operation"] in ("Failed", "Error")]  # fmt: skip
            if failed:
                print(f"{time.strftime('%H:%M:%S')} failed sync operations {failed}: asking again", flush=True)
                resync()
                last_resync = time.monotonic()
        if time.monotonic() > deadline:
            diagnose()
            sys.exit(f"timed out after {timeout:.0f} s: not every Application is Synced + Healthy")
        if time.monotonic() - last > 60:
            print(time.strftime("%H:%M:%S"), flush=True)
            print_table(applications())
            last = time.monotonic()
        time.sleep(10)
    print(f"ok: all {len(names)} Applications Synced + Healthy")
    print_table(applications())


def server_side_diff(manifest: str, label: str) -> None:
    """`kubectl diff --server-side` of rendered manifests against the live objects: the same
    comparison Argo CD's server-side diff makes, printed field by field (Secrets are never
    passed here, and kubectl masks Secret data anyway)."""
    r = kubectl("diff", "--server-side", "--force-conflicts", "-f", "-", stdin=manifest,
                capture=True, check=False, echo=False, timeout=120)  # fmt: skip
    out = (r.stdout or "").strip()
    print(f"  --- server-side diff, {label} (exit {r.returncode}: 0 = equal, 1 = differs)")
    lines = out.splitlines()[-200:]
    print("\n".join("    " + line for line in lines) if out else "    (no difference)")
    if r.returncode > 1:
        print("    " + (r.stderr or "").strip()[-500:])


def diagnose() -> None:
    """Why the Applications aren't all Synced + Healthy: for each one that isn't, its
    conditions, its last operation, every resource whose sync status isn't Synced or whose
    health isn't Healthy, and a server-side diff naming the field (the root: the rendered
    app-of-apps vs the live Applications; a child: its OutOfSync objects, never Secrets)."""
    import yaml

    apps = applications()
    print_table(apps)
    values = yaml.safe_load((APPS_CHART / "values.yaml").read_text(encoding="utf-8"))
    for a in apps:
        name, st = a["metadata"]["name"], a.get("status") or {}
        op = st.get("operationState") or {}
        row = app_row(a)
        bad = [
            r for r in st.get("resources") or []
            if r.get("status") != "Synced" or (r.get("health") or {}).get("status") not in (None, "Healthy")
        ]  # fmt: skip
        if (
            row["sync"] == "Synced"
            and row["health"] == "Healthy"
            and not bad
            and not st.get("conditions")
        ):
            continue
        print(
            f"\n----- {name}: sync {row['sync']}, health {row['health']}, operation {op.get('phase', '-')}: {str(op.get('message', ''))[:300]}"
        )
        for c in st.get("conditions") or []:
            print(f"  condition {c.get('type')}: {str(c.get('message', ''))[:400]}")
        for r in bad:
            h = r.get("health") or {}
            print(f"  {r.get('group') or 'core'}/{r['kind']} {r.get('namespace', '')}/{r['name']}: "
                  f"{r.get('status')} {h.get('status', '')} {str(h.get('message', ''))[:200]}")  # fmt: skip
        for r in (op.get("syncResult") or {}).get("resources") or []:
            if r.get("status") not in (None, "Synced") or r.get("hookPhase") in ("Failed", "Error"):
                print(
                    f"  last sync: {r['kind']} {r.get('namespace', '')}/{r['name']}: {r.get('status')} {r.get('hookPhase', '')} {str(r.get('message', ''))[:300]}"
                )
        out_of_sync = {
            (r["kind"], r.get("namespace", ""), r["name"])
            for r in bad
            if r.get("status") != "Synced"
        }
        if not out_of_sync:
            continue
        try:
            if name == ROOT_APP:
                src = a["spec"]["source"]
                vo = (src.get("helm") or {}).get("valuesObject") or {}
                env = Path(src["helm"]["valueFiles"][0]).parent.name
                sets = [f"repoURL={vo['repoURL']}", f"targetRevision={vo['targetRevision']}"]
                if "kafka" in vo:
                    sets.append(f"kafka.enabled={str(vo['kafka']['enabled']).lower()}")
                docs = list(
                    yaml.safe_load_all(
                        render(
                            APPS_CHART, "cashflow-apps", ARGOCD_NS, [ENVS / env / "apps.yaml"], sets
                        )
                    )
                )
                dest = ARGOCD_NS
            else:
                docs = list(yaml.safe_load_all(child_render(a, values["helmRepos"])))
                dest = a["spec"]["destination"]["namespace"]
            pick = []
            for d in docs:
                if not isinstance(d, dict) or d.get("kind") in (None, "Secret"):
                    continue
                ns = "" if d["kind"] in CLUSTER_SCOPED else d["metadata"].get("namespace") or dest
                if (d["kind"], ns, d["metadata"]["name"]) in out_of_sync:
                    if ns:
                        d["metadata"]["namespace"] = ns
                    pick.append(d)
            if pick:
                manifest = "\n---\n".join(yaml.safe_dump(d) for d in pick)
                server_side_diff(manifest, f"{name}: {len(pick)} OutOfSync object(s)")
        except (KeyError, IndexError, SystemExit) as exc:
            print(f"  (no diff: {exc!r})")


def kafka_handoff_when_ready(timeout: float) -> None:
    """With Kafka on: once kafka-platform is Healthy, hand the cluster CA and the dev corpus to
    the app's namespace (k3d.kafka_handoff; 6.6's trust-manager / External Secrets replace it)."""
    k3d.wait_until(
        "kafka-platform Healthy (the cluster CA exists)",
        lambda: any(a["metadata"]["name"] == "kafka-platform" and app_row(a)["health"] == "Healthy" for a in applications()),
        timeout, every=15,
    )  # fmt: skip
    k3d.kafka_handoff()


# ------------------------------------------------------------------ commands
def cmd_deploy(args: argparse.Namespace) -> None:
    extra_hosts: Path | None = None
    extra_values = [Path(v) for v in args.argocd_values or []]
    if args.git == "public":
        # 6.6 (EKS): the repository over HTTPS while it is public, no credentials at all. A
        # private repository: --git github with the read-only deploy key (6.3).
        if not (args.repo_url or "").startswith("https://"):
            sys.exit("--git public needs --repo-url https://github.com/<owner>/<repo>.git")
        install(None, extra_values)
        bootstrap(args.repo_url, args.revision, args.env, None, Path(args.infra) if args.infra else None)
        wait_apps(args.env, False, args.timeout)
        return
    if args.git == "incluster":
        extra_hosts = git_server_up()
        url, key = INCLUSTER_URL, GIT_VAR / "argocd"
    else:
        url, key = repo_url(args.repo_url), DEPLOY_KEY
    install(extra_hosts, extra_values)
    if key.exists():
        repo_secret(url, key)
    elif not kjson("-n", ARGOCD_NS, "get", "secret", REPO_SECRET):
        sys.exit(
            "no repository credentials: run `make argocd-repo-key`, register the key it prints on GitHub, then again"
        )
    bootstrap(url, args.revision, args.env, args.kafka or None, Path(args.infra) if args.infra else None)
    if args.kafka:
        kafka_handoff_when_ready(args.timeout)
    wait_apps(args.env, args.kafka, args.timeout)


def cmd_teardown(args: argparse.Namespace) -> None:
    """6.6 (EKS, before `terraform destroy`): remove what controllers made that Terraform
    doesn't own, bounded. 1. Argo CD stops reconciling (selfHeal would re-create what we
    delete). 2. Load-balancer objects (Services of type LoadBalancer, Ingresses: none are
    expected, the ALB is Terraform's) are deleted while the LB controller still runs, so it
    removes their AWS load balancers. 3. Every PVC is deleted and its PV awaited (the EBS CSI
    driver deletes the volume). Whatever is left, `aws_infra.py down` sweeps after destroy."""
    kubectl("-n", ARGOCD_NS, "scale", "statefulset/argocd-application-controller", "--replicas=0",
            capture=True, check=False, timeout=60)  # fmt: skip
    # The pods holding a volume let go of it first (a PVC in use waits for its pod: the
    # pvc-protection finalizer), so the EBS CSI driver can delete the volume before destroy.
    for ns in ("cashflow", "odoo", "temporal"):
        for kind in ("deployment", "statefulset"):
            kubectl("-n", ns, "scale", kind, "--all", "--replicas=0",
                    capture=True, check=False, timeout=60)  # fmt: skip
    for kind in ("ingress", "service"):
        items = kjson("get", kind, "-A").get("items", [])
        for it in items:
            if kind == "service" and (it.get("spec") or {}).get("type") != "LoadBalancer":
                continue
            ns, name = it["metadata"]["namespace"], it["metadata"]["name"]
            kubectl("-n", ns, "delete", kind, name, "--wait=true", "--timeout=180s",
                    capture=True, check=False, timeout=240)  # fmt: skip
            print(f"deleted {kind} {ns}/{name}")
    pvcs = kjson("get", "pvc", "-A").get("items", [])
    for it in pvcs:
        ns, name = it["metadata"]["namespace"], it["metadata"]["name"]
        kubectl("-n", ns, "delete", "pvc", name, "--wait=false", capture=True, check=False, timeout=60)
        print(f"deleting pvc {ns}/{name} (volume {(it.get('spec') or {}).get('volumeName', '-')})")
    deadline = time.monotonic() + args.timeout
    while True:
        left = [pv["metadata"]["name"] for pv in kjson("get", "pv").get("items", [])
                if (pv.get("spec") or {}).get("csi", {}).get("driver") == "ebs.csi.aws.com"]  # fmt: skip
        if not left:
            print("teardown: no EBS volume left behind by the cluster")
            return
        if time.monotonic() > deadline:
            print(f"teardown: {len(left)} PV(s) still there after {args.timeout:.0f} s: {left} "
                  "(the post-destroy sweep deletes their volumes)")  # fmt: skip
            return
        time.sleep(10)


def cmd_status(_: argparse.Namespace) -> None:
    apps = applications()
    if not apps:
        sys.exit("no Applications in namespace argocd (make k3d-argocd first)")
    print_table(apps)


def cmd_diagnose(_: argparse.Namespace) -> None:
    diagnose()


def cmd_wait(args: argparse.Namespace) -> None:
    wait_apps(args.env, args.kafka, args.timeout)


def resync() -> list[str]:
    """Ask Argo CD for a fresh sync of every Application whose last operation failed or that
    isn't Synced (the root first). Automated sync stops retrying a revision after its retry
    limit, and a failed PostSync hook is only re-run by a new operation (6.6 live, 17 Dec:
    the fixed db-bootstrap SQL was in Git but never applied). Returns the names asked."""
    apps = applications()
    asked: list[str] = []
    ordered = sorted(apps, key=lambda a: a["metadata"]["name"] != "cashflow-root")
    for a in ordered:
        row = app_row(a)
        if row["sync"] == "Synced" and row["operation"] in ("Succeeded", "-") and row["health"] == "Healthy":
            continue
        name = a["metadata"]["name"]
        spec = a.get("spec") or {}
        revision = (spec.get("source") or {}).get("targetRevision") or "HEAD"
        policy = spec.get("syncPolicy") or {}
        # Argo CD does NOT copy spec.syncPolicy.syncOptions into an operation made with kubectl
        # (docs: user-guide/sync-kubectl.md): without them ServerSideApply=true is lost and a big
        # CRD fails client-side apply ("metadata.annotations: Too long", 19 Dec live:
        # external-secrets). Copy the app's own options and retry policy.
        sync: dict[str, Any] = {"revision": revision, "prune": True, "syncStrategy": {"hook": {}}}
        if policy.get("syncOptions"):
            sync["syncOptions"] = list(policy["syncOptions"])
        patch = json.dumps({"operation": {
            "initiatedBy": {"username": "ci-resync"},
            "retry": policy.get("retry") or {"limit": 5, "backoff": {"duration": "30s", "factor": 2, "maxDuration": "5m"}},
            "sync": sync,
        }})  # fmt: skip
        r = kubectl("-n", ARGOCD_NS, "patch", "application", name, "--type", "merge", "-p", patch,
                    capture=True, check=False, timeout=60, echo=False)  # fmt: skip
        print(f"resync {name}: {'asked' if r.returncode == 0 else 'FAILED ' + (r.stderr or '').strip()[:200]}")
        asked.append(name)
    if not asked:
        print("resync: every Application is already Synced + Healthy")
    return asked


def cmd_resync(args: argparse.Namespace) -> None:
    resync()
    wait_apps(args.env, args.kafka, args.timeout)


def cmd_ui(args: argparse.Namespace) -> None:
    r = kubectl("-n", ARGOCD_NS, "get", "secret", "argocd-initial-admin-secret", "-o", "jsonpath={.data.password}",
                capture=True, check=False, echo=False)  # fmt: skip
    if r.returncode == 0 and r.stdout.strip():
        print(f"user: admin   password: {base64.b64decode(r.stdout.strip()).decode()}")
        print(
            "  (generated by Argo CD at first start; change it in the UI: User Info -> Update Password,"
        )
        print(
            "   then delete the Secret argocd-initial-admin-secret: runbook docs/runbooks/argocd.md)"
        )
    else:
        print("user: admin   password: the one you set (argocd-initial-admin-secret was deleted)")
    print(
        f"open https://localhost:{UI_PORT}/ (argocd-server's own self-signed certificate: accept the warning)"
    )
    print(f"the port-forward stops after {args.minutes} minutes or Ctrl+C")
    with (
        PortForward(ARGOCD_NS, "svc/argocd-server", 443, UI_PORT),
        contextlib.suppress(KeyboardInterrupt),
    ):
        time.sleep(args.minutes * 60)


def cmd_repo_key(args: argparse.Namespace) -> None:
    url = repo_url(args.repo_url)
    owner, repo = github_repo(url)
    title_file = VAR / "deploy_key.title"
    if not DEPLOY_KEY.exists():
        title = f"argocd-k3d-{dt.datetime.now(dt.UTC).date().isoformat()}"
        keygen(DEPLOY_KEY, title)
        title_file.write_text(title, encoding="ascii")
    title = title_file.read_text(encoding="ascii").strip() if title_file.exists() else "argocd-k3d"
    pub = (DEPLOY_KEY.with_suffix(".pub")).read_text(encoding="ascii").strip()
    print(f"deploy key: {DEPLOY_KEY.relative_to(ROOT)} (private, git-ignored) + .pub")
    print("register it on GitHub as a READ-ONLY deploy key (run once):\n")
    print(
        f'  gh api -X POST repos/{owner}/{repo}/keys -f title={title} -f "key={pub}" -F read_only=true\n'
    )
    if (
        kubectl(
            "version", "--request-timeout=5s", capture=True, check=False, echo=False, timeout=30
        ).returncode
        == 0
    ):
        ensure_namespace(ARGOCD_NS, "restricted")
        repo_secret(url, DEPLOY_KEY)
    else:
        print(
            "note: the cluster is not reachable; `make k3d-argocd` creates the repository Secret from this key"
        )


def cmd_repo_key_revoke(args: argparse.Namespace) -> None:
    url = repo_url(args.repo_url)
    owner, repo = github_repo(url)
    title_file = VAR / "deploy_key.title"
    title = (
        title_file.read_text(encoding="ascii").strip()
        if title_file.exists()
        else "argocd-k3d-<date>"
    )
    print("remove the deploy key from GitHub (find its id, then delete it):\n")
    print(f'  gh api repos/{owner}/{repo}/keys --jq ".[] | select(.title == \\"{title}\\") | .id"')
    print(f"  gh api -X DELETE repos/{owner}/{repo}/keys/<id>\n")
    print("then the cluster's copy and the local files:\n")
    print(
        f"  {Path(k3d.tool('kubectl')).relative_to(ROOT)} --context {k3d.CONTEXT} -n {ARGOCD_NS} delete secret {REPO_SECRET}"
    )
    for p in (DEPLOY_KEY, DEPLOY_KEY.with_suffix(".pub"), title_file):
        print(f"  {'Remove-Item' if os.name == 'nt' else 'rm'} {p.relative_to(ROOT)}")


# ------------------------------------------------------------------ check (offline, helm-check)
def restricted_violations(rendered: str) -> list[str]:
    """Pod Security Standard `restricted`, the fields the chart controls, for every pod spec."""
    import yaml

    bad: list[str] = []
    for d in yaml.safe_load_all(rendered):
        if not isinstance(d, dict):
            continue
        kind = d.get("kind")
        if kind in ("Deployment", "StatefulSet", "Job", "DaemonSet"):
            spec = d["spec"]["template"]["spec"]
        elif kind == "Pod":
            spec = d["spec"]
        else:
            continue
        name = f"{kind}/{d['metadata']['name']}"
        psc = spec.get("securityContext") or {}
        if spec.get("hostNetwork") or spec.get("hostPID") or spec.get("hostIPC"):
            bad.append(f"{name}: host namespaces")
        if any("hostPath" in v for v in spec.get("volumes") or []):
            bad.append(f"{name}: hostPath volume")
        for c in (spec.get("initContainers") or []) + spec.get("containers", []):
            sc = c.get("securityContext") or {}
            where = f"{name}/{c['name']}"
            if not sc.get("runAsNonRoot", psc.get("runAsNonRoot")):
                bad.append(f"{where}: runAsNonRoot")
            if sc.get("allowPrivilegeEscalation") is not False:
                bad.append(f"{where}: allowPrivilegeEscalation")
            if sc.get("privileged"):
                bad.append(f"{where}: privileged")
            if "ALL" not in ((sc.get("capabilities") or {}).get("drop") or []):
                bad.append(f"{where}: capabilities.drop ALL")
            if (sc.get("seccompProfile") or psc.get("seccompProfile") or {}).get("type") not in (
                "RuntimeDefault",
                "Localhost",
            ):
                bad.append(f"{where}: seccompProfile")
            if not sc.get("readOnlyRootFilesystem"):
                bad.append(f"{where}: readOnlyRootFilesystem")
    return bad


def index_digest(repo: str, chart: str, version: str) -> tuple[str, list[str]]:
    import yaml

    data = yaml.safe_load(k8s_tools.download(repo.rstrip("/") + "/index.yaml"))
    for entry in data["entries"].get(chart, []):
        if entry["version"] == version:
            return str(entry.get("digest", "")), list(entry.get("urls", []))
    return "", []


def child_render(
    app: dict[str, Any], helm_repos: dict[str, str], extra: list[Path] | None = None
) -> str:
    """A child's manifests the way Argo CD renders them (helm template of its chart with its
    value files and valuesObject, CRDs included; plain files for a directory source)."""
    import yaml

    spec = app["spec"]
    sources = spec.get("sources") or [spec["source"]]
    main = sources[0]
    if "chart" not in main and not (ROOT / main["path"] / "Chart.yaml").exists():
        return "\n---\n".join(
            p.read_text(encoding="utf-8") for p in sorted((ROOT / main["path"]).glob("*.yaml"))
        )
    if "chart" in main:
        repo_by_url = {v: k for k, v in helm_repos.items()}
        if main["repoURL"] not in repo_by_url:
            sys.exit(
                f"{app['metadata']['name']}: chart repository {main['repoURL']} not in helmRepos"
            )
        chart = k3d.upstream_chart(UPSTREAM_KEYS[main["chart"]])
    else:
        chart = ROOT / main["path"]
    helm_spec = main.get("helm") or {}
    files = [ROOT / f.removeprefix("$values/") for f in helm_spec.get("valueFiles", [])]
    with tempfile.TemporaryDirectory() as tmp:
        files += extra or []  # test overlays (before valuesObject, as Git files are)
        if helm_spec.get("valuesObject"):
            obj = Path(tmp) / "values-object.yaml"
            obj.write_text(yaml.safe_dump(helm_spec["valuesObject"]), encoding="utf-8")
            files.append(obj)
        cmd = [k3d.tool("helm"), "template", helm_spec["releaseName"], str(chart), "--namespace",
               spec["destination"]["namespace"], "--kube-version", "1.37.2", "--include-crds"]  # fmt: skip
        for f in files:
            cmd += ["-f", str(f)]
        return k3d.run(cmd, capture=True, timeout=180, echo=False).stdout


def zero_value_blocks(src: dict[str, Any]) -> list[str]:
    """Source blocks Argo CD's controller would rewrite away (util/argo NormalizeSource: a
    `directory`, `helm` or `kustomize` block equal to its zero value is set to nil on the live
    Application). A parent rendering such a block never equals the live child: it stays
    OutOfSync forever (found in CI run 2 of #101: `directory: {recurse: false}`)."""
    found = []
    d = src.get("directory")
    if d is not None and not (
        d.get("recurse") or d.get("jsonnet") or d.get("disableExtensionFilter")
    ):
        found.append(f"`directory: {d}` is the zero value (Argo CD normalizes it away): drop it")
    for key in ("helm", "kustomize"):
        if key in src and not any(
            v not in (None, "", [], {}, False) for v in (src[key] or {}).values()
        ):
            found.append(
                f"`{key}: {src[key]}` is the zero value (Argo CD normalizes it away): drop it"
            )
    return found


def check_project(
    apps_rendered: str, label: str, extras: dict[str, list[Path]] | None = None
) -> dict[str, str]:
    """The AppProject's rules hold for every child: its namespace, its repositories, and every
    object it would create (cluster-scoped: on the named whitelist; namespaced: in an allowed
    namespace, never argoproj.io). Plus: waves in the planned order, automated prune +
    selfHeal + retry, release names as the Helm path's."""
    import yaml

    docs = [d for d in yaml.safe_load_all(apps_rendered) if isinstance(d, dict)]
    project = next(d for d in docs if d["kind"] == "AppProject")
    children = [d for d in docs if d["kind"] == "Application"]
    values = yaml.safe_load((APPS_CHART / "values.yaml").read_text(encoding="utf-8"))
    repos = dict(values["helmRepos"])
    for d in docs:  # an environment may add Helm repositories (6.6: eks-charts, external-secrets)
        for src in (d.get("spec") or {}).get("sources") or []:
            if "chart" in src:
                repos.setdefault(f"repo-{src['chart']}", src["repoURL"])
    ps = project["spec"]
    rendered_children: dict[str, str] = {}
    allowed_ns = {d["namespace"] for d in ps["destinations"]}
    problems: list[str] = []
    waves: dict[str, int] = {}
    for app in children:
        name, spec = app["metadata"]["name"], app["spec"]
        waves[name] = int(app["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])
        if spec["project"] != project["metadata"]["name"]:
            problems.append(f"{name}: project {spec['project']}")
        dest = spec["destination"]
        if dest["namespace"] not in allowed_ns or dest["server"] != values["destinationServer"]:
            problems.append(f"{name}: destination {dest} not allowed by the project")
        for src in spec.get("sources") or [spec["source"]]:
            if src["repoURL"] not in ps["sourceRepos"]:
                problems.append(f"{name}: source {src['repoURL']} not in the project's sourceRepos")
            problems += [f"{name}: {p}" for p in zero_value_blocks(src)]
        sp = spec["syncPolicy"]
        if not (
            sp["automated"]["prune"] and sp["automated"]["selfHeal"] and sp["retry"]["limit"] > 0
        ):
            problems.append(f"{name}: automated prune + selfHeal + retry required")
        if "CreateNamespace=false" not in sp["syncOptions"]:
            problems.append(f"{name}: CreateNamespace must be false (namespaces come from Git)")
        rendered_children[name] = child_render(app, repos, (extras or {}).get(name))
        for d in yaml.safe_load_all(rendered_children[name]):
            if not isinstance(d, dict) or "kind" not in d:
                continue
            group = d["apiVersion"].split("/")[0] if "/" in d["apiVersion"] else ""
            obj = f"{name}: {d['kind']} {d['metadata'].get('name')}"
            if d["kind"] in CLUSTER_SCOPED:
                if not any(
                    w["group"] == group
                    and w["kind"] == d["kind"]
                    and fnmatch.fnmatchcase(d["metadata"]["name"], w.get("name", "*"))
                    for w in ps["clusterResourceWhitelist"]
                ):
                    problems.append(f"{obj}: cluster-scoped and not on the project's whitelist")
            else:
                ns = d["metadata"].get("namespace") or dest["namespace"]
                if ns not in allowed_ns:
                    problems.append(f"{obj}: namespace {ns} not allowed")
                if group == "argoproj.io":
                    problems.append(f"{obj}: Argo CD objects are blacklisted in the project")
    present = [w for w in WAVE_ORDER if w & set(waves)]
    for earlier, later in itertools.pairwise(present):
        e = max(waves[n] for n in earlier & set(waves))
        lo = min(waves[n] for n in later & set(waves))
        if not e < lo:
            problems.append(
                f"waves: {sorted(earlier)} ({e}) must come before {sorted(later)} ({lo})"
            )
    if problems:
        sys.exit(f"Argo CD project check failed ({label}):\n  " + "\n  ".join(problems))
    print(f"[{label}] project `{project['metadata']['name']}`: {len(children)} Applications, every destination, "
          "repository and rendered object allowed; waves in order")  # fmt: skip
    return rendered_children


# The health checks we add to argocd-cm, run on sample objects (lupa: Lua 5.4; Argo CD runs
# gopher-lua 5.1, so the scripts use only Lua 5.1 syntax): what each state must map to.
APP, HPA = "argoproj.io_Application", "autoscaling_HorizontalPodAutoscaler"
IVPOL, VPOL = "policies.kyverno.io_ImageValidatingPolicy", "policies.kyverno.io_ValidatingPolicy"
HEALTHY_SYNCED = {"health": {"status": "Healthy"}, "sync": {"status": "Synced"}}
HEALTH_CASES: list[tuple[str, dict[str, Any], str]] = [
    (APP, {}, "Progressing"),
    (APP, {"status": HEALTHY_SYNCED | {"operationState": {"phase": "Succeeded"}}}, "Healthy"),
    (APP, {"status": HEALTHY_SYNCED}, "Healthy"),
    (
        APP,
        {"status": {"health": {"status": "Healthy"}, "sync": {"status": "OutOfSync"}}},
        "Progressing",
    ),
    (APP, {"status": HEALTHY_SYNCED | {"operationState": {"phase": "Running"}}}, "Progressing"),
    (
        APP,
        {"status": HEALTHY_SYNCED | {"operationState": {"phase": "Failed", "message": "x"}}},
        "Degraded",
    ),
    (APP, {"status": {"health": {"status": "Degraded"}, "sync": {"status": "Synced"}}}, "Degraded"),
    (HPA, {}, "Healthy"),
    (
        HPA,
        {
            "status": {
                "conditions": [
                    {"type": "ScalingActive", "status": "True", "reason": "ValidMetricFound"}
                ]
            }
        },
        "Healthy",
    ),
    (
        HPA,
        {
            "status": {
                "conditions": [
                    {
                        "type": "ScalingActive",
                        "status": "False",
                        "reason": "FailedGetResourceMetric",
                    }
                ]
            }
        },
        "Progressing",
    ),
    (
        HPA,
        {
            "status": {
                "conditions": [
                    {"type": "AbleToScale", "status": "False", "reason": "FailedGetScale"}
                ]
            }
        },
        "Degraded",
    ),
    (
        HPA,
        {
            "status": {
                "conditions": [
                    {"type": "ScalingActive", "status": "False", "reason": "InvalidSelector"}
                ]
            }
        },
        "Degraded",
    ),
    # 6.4: Kyverno policies are Healthy only once Kyverno reports them ready.
    *[(k, {}, "Progressing") for k in (IVPOL, VPOL)],
    *[(k, {"status": {"conditionStatus": {"ready": True}}}, "Healthy") for k in (IVPOL, VPOL)],
    *[
        (
            k,
            {
                "status": {
                    "conditionStatus": {
                        "ready": False,
                        "conditions": [{"type": "WebhookConfigured", "status": "False", "message": "x"}],
                    }
                }
            },
            "Progressing",
        )
        for k in (IVPOL, VPOL)
    ],
]


def lua_table(lua: Any, x: Any) -> Any:
    if isinstance(x, dict):
        return lua.table_from({k: lua_table(lua, v) for k, v in x.items()})
    if isinstance(x, list):
        return lua.table_from([lua_table(lua, i) for i in x])
    return x


def check_health_lua() -> None:
    import yaml
    from lupa import LuaRuntime  # helm-check runs with lupa (Makefile)

    cm = yaml.safe_load(ARGOCD_VALUES.read_text(encoding="utf-8"))["configs"]["cm"]
    problems = []
    for kind, obj, want in HEALTH_CASES:
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.globals().obj = lua_table(lua, obj)
        got = dict(lua.execute(cm[f"resource.customizations.health.{kind}"]))["status"]
        if got != want:
            problems.append(f"{kind} {json.dumps(obj)[:120]}: {got}, expected {want}")
    if problems:
        sys.exit("Argo CD health checks (Lua) wrong:\n  " + "\n  ".join(problems))
    print(f"[argocd-cm] custom health checks: {len(HEALTH_CASES)} sample states map as intended")


def check() -> None:
    import yaml

    argo_chart = k3d.upstream_chart("argo-cd")
    # 0. JSON schemas for Application / AppProject from the pinned chart's own CRDs.
    argo = k3d.template(argo_chart, RELEASE, ARGOCD_NS, [ARGOCD_VALUES])
    print(f"Argo CD CRD schemas written: {k3d.write_crd_schemas(argo)} (argo-cd 10.18.3, v3.6.2)")
    # 1. Argo CD itself: strict schemas, PSA restricted for every pod, images by digest.
    k3d.kubeconform(argo, "argo-cd k3d", skip="CustomResourceDefinition")
    problems = restricted_violations(argo)
    for d in yaml.safe_load_all(argo):
        if isinstance(d, dict) and d.get("kind") in ("Deployment", "StatefulSet", "Job"):
            for c in d["spec"]["template"]["spec"].get("containers", []) + (
                d["spec"]["template"]["spec"].get("initContainers") or []
            ):
                if "@sha256:" not in c["image"]:
                    problems.append(
                        f"{d['kind']}/{d['metadata']['name']}/{c['name']}: image not pinned by digest"
                    )
    if problems:
        sys.exit("Argo CD install check failed:\n  " + "\n  ".join(problems))
    print(
        "[argo-cd k3d] every pod restricted (non-root, read-only root, no capabilities), images by digest"
    )
    check_health_lua()
    # 2. CI's git server.
    git_server = GIT_SERVER_MANIFEST.read_text(encoding="utf-8")
    k3d.kubeconform(git_server, "git-server")
    if problems := restricted_violations(git_server):
        sys.exit("git server check failed:\n  " + "\n  ".join(problems))
    # 3. The bootstrap of each environment and the app-of-apps (Kafka off and on).
    for env_dir in sorted(p for p in ENVS.iterdir() if (p / "Chart.yaml").exists()):
        env = env_dir.name
        k3d.run(
            [
                k3d.tool("helm"),
                "lint",
                "--strict",
                str(env_dir),
                "--set",
                "repoURL=ssh://git@github.com/o/r.git",
            ],
            timeout=120,
        )
        boot = render(
            env_dir, "bootstrap", ARGOCD_NS, env_fixture(env), sets=["repoURL=ssh://git@github.com/o/r.git"]
        )
        k3d.kubeconform(boot, f"bootstrap {env}")
        docs = [d for d in yaml.safe_load_all(boot) if isinstance(d, dict)]
        root = next(d for d in docs if d["kind"] == "Application")
        root_project = next(
            d
            for d in docs
            if d["kind"] == "AppProject" and d["metadata"]["name"] == root["spec"]["project"]
        )
        default = next(
            d for d in docs if d["kind"] == "AppProject" and d["metadata"]["name"] == "default"
        )
        if (
            root["spec"]["source"]["repoURL"] not in root_project["spec"]["sourceRepos"]
            or root["spec"]["destination"]["namespace"] != ARGOCD_NS
        ):
            sys.exit(f"bootstrap {env}: the root Application is not allowed by its own project")
        if default["spec"]["sourceRepos"] or default["spec"]["destinations"]:
            sys.exit(f"bootstrap {env}: the default project must be locked")
        if zero := zero_value_blocks(root["spec"]["source"]):
            sys.exit(f"bootstrap {env}: the root Application: {'; '.join(zero)}")
        for kafka in (False, True):
            label = f"apps {env} kafka={'on' if kafka else 'off'}"
            sets = [
                "repoURL=ssh://git@github.com/o/r.git",
                f"kafka.enabled={'true' if kafka else 'false'}",
            ]
            files = [env_dir / "apps.yaml", *env_fixture(env)]
            k3d.run([k3d.tool("helm"), "lint", "--strict", str(APPS_CHART), *[a for f in files for a in ("-f", str(f))],
                     *[a for s in sets for a in ("--set", s)]], timeout=120)  # fmt: skip
            rendered = render(APPS_CHART, "cashflow-apps", ARGOCD_NS, files, sets)
            k3d.kubeconform(rendered, label)
            LAST_RENDERS[(env, kafka)] = check_project(rendered, label, env_app_fixtures(env))
    # 4. The namespaces from Git = the project's namespaces, PSA-labelled, never pruned.
    values = yaml.safe_load((APPS_CHART / "values.yaml").read_text(encoding="utf-8"))
    nss = [
        yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted(NAMESPACES_DIR.glob("*.yaml"))
    ]
    if sorted(n["metadata"]["name"] for n in nss) != sorted(values["project"]["namespaces"]):
        sys.exit("deploy/argocd/namespaces/ must hold exactly the project's namespaces")
    for n in nss:
        labels, ann = n["metadata"]["labels"], n["metadata"].get("annotations") or {}
        if "pod-security.kubernetes.io/enforce" not in labels or "Prune=false" not in ann.get(
            "argocd.argoproj.io/sync-options", ""
        ):
            sys.exit(
                f"namespace {n['metadata']['name']}: needs a PSA enforce label and Prune=false"
            )
    # 4b. 6.6: an environment's own namespaces folder (eks-demo) = its project's namespaces
    #     minus the ones that exist already (kube-system), same rules.
    for env_dir in sorted(p for p in ENVS.iterdir() if (p / "namespaces").is_dir()):
        env_values = yaml.safe_load((env_dir / "apps.yaml").read_text(encoding="utf-8"))
        files = sorted((env_dir / "namespaces").glob("*.yaml"))
        names = sorted(yaml.safe_load(p.read_text(encoding="utf-8"))["metadata"]["name"] for p in files)
        wanted = sorted(set(env_values["project"]["namespaces"]) - {"kube-system"})
        if names != wanted:
            sys.exit(f"{env_dir.relative_to(ROOT)}/namespaces holds {names}, the project wants {wanted}")
        for p in files:
            n = yaml.safe_load(p.read_text(encoding="utf-8"))
            same = NAMESPACES_DIR / p.name
            if same.exists() and same.read_text(encoding="utf-8") != p.read_text(encoding="utf-8"):
                sys.exit(f"{p.relative_to(ROOT)} differs from {same.relative_to(ROOT)}: one definition per namespace")
            if "Prune=false" not in (n["metadata"].get("annotations") or {}).get("argocd.argoproj.io/sync-options", ""):
                sys.exit(f"{p.relative_to(ROOT)}: needs Prune=false")
    # 5. The Helm repositories still list our pinned .tgz (same URL, same SHA-256 digest), so
    #    what Argo CD pulls by version is what `make k3d-deps` (or the EKS up job) installs.
    every_app = dict(values["apps"])
    every_repo = dict(values["helmRepos"])
    for env_dir in sorted(p for p in ENVS.iterdir() if (p / "apps.yaml").exists()):
        env_values = yaml.safe_load((env_dir / "apps.yaml").read_text(encoding="utf-8"))
        every_repo |= env_values.get("helmRepos") or {}
        for name, a in (env_values.get("apps") or {}).items():
            if (a or {}).get("source", {}).get("type") == "helm":
                every_app[f"{env_dir.name}/{name}"] = a
    for key, repo in every_repo.items():
        app = next(a for a in every_app.values() if a["source"].get("repo") == key)
        chart, version = app["source"]["chart"], app["source"]["version"]
        url, sha = k3d.UPSTREAM_CHARTS[UPSTREAM_KEYS[chart]]
        digest, urls = index_digest(repo, chart, version)
        if digest != sha or url not in urls:
            sys.exit(
                f"{repo} {chart} {version}: index digest {digest or 'missing'} / urls {urls} != pinned {sha} / {url}"
            )
        print(f"[helm repo] {chart} {version}: index digest = pinned SHA-256 {sha[:12]}...")
    print("argocd check: Argo CD, the app-of-apps, the bootstrap and the git server all pass")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("deploy", "wait", "resync"):
        p = sub.add_parser(name)
        p.add_argument("--git", choices=("github", "incluster", "public"), default="github")
        p.add_argument("--infra", default=None,
                       help="6.6 EKS: a values file `infra: {...}` (Terraform gitops_values) for the root Application")  # fmt: skip
        p.add_argument("--argocd-values", action="append", default=None,
                       help="6.6 EKS: more Argo CD values files after argocd-k3d.yaml (deploy/helm/values/argocd-eks.yaml)")  # fmt: skip
        p.add_argument(
            "--repo-url", default=None, help="default: ARGOCD_REPO_URL, else origin as SSH"
        )
        p.add_argument("--revision", default="main")
        p.add_argument("--env", default="k3d")
        p.add_argument(
            "--kafka", action="store_true", help="also Strimzi, Kafka and CDC (RAM: run alone)"
        )
        p.add_argument(
            "--timeout",
            type=float,
            default=2700,
            help="seconds for every Application to be Synced + Healthy",
        )
    td = sub.add_parser("teardown", help="6.6 EKS: before terraform destroy, controller-made leftovers")
    td.add_argument("--timeout", type=float, default=300)
    sub.add_parser("status")
    sub.add_parser("diagnose")
    sub.add_parser("check")
    ui = sub.add_parser("ui")
    ui.add_argument("--minutes", type=int, default=60)
    for name in ("repo-key", "repo-key-revoke"):
        p = sub.add_parser(name)
        p.add_argument("--repo-url", default=None)
    args = parser.parse_args()
    if args.command == "check":
        check()
        return
    {
        "deploy": cmd_deploy,
        "teardown": cmd_teardown,
        "wait": cmd_wait,
        "resync": cmd_resync,
        "status": cmd_status,
        "diagnose": cmd_diagnose,
        "ui": cmd_ui,
        "repo-key": cmd_repo_key,
        "repo-key-revoke": cmd_repo_key_revoke,
    }[args.command](args)


if __name__ == "__main__":
    main()
