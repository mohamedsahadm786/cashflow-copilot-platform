# ruff: noqa: T201, S603, E501  (a command-line tool: it prints, runs the pinned tools it downloaded)
"""The k3d cluster and the Helm releases, step by step (6.2a, ADR-037).

    make helm-check      lint + helm-unittest + kubeconform of every chart and values file (no cluster)
    make k3d-up          the cluster (deploy/k3d/cluster.yaml, k3s v1.37.2 by digest)
    make k3d-images      build the 6.1 images and import them into the cluster
    make k3d-tls         a local CA + certificate for cashflow.localhost (var/k3d-tls/, never committed)
    make k3d-secrets     the Secrets from .env + the dev JWT keys (nothing written to the repo)
    make k3d-deps        CloudNativePG operator, platform-dev (Postgres, Redis, RustFS), Temporal
    make k3d-install     the app chart (migrations hook first)
    make k3d-test        helm test, then the test pods are removed
    make k3d-down        delete the cluster

6.4 (supply chain, ADR-040; runbook docs/runbooks/supply-chain.md):
    make k3d-kyverno     Kyverno 1.20 (admission controller only on k3d) + the image policies
                         (deploy/helm/image-policy; POLICY=k3d: local builds allowed by exact
                         name, POLICY=registry: only our signed images from the local registry)
    k3d.py up --registry the cluster pulling from k3d-cashflow-registry:5000 (--registry-use)

6.2b (Kafka on Kubernetes, ADR-038; runbook docs/runbooks/k3d-events.md):
    make k3d-events      the core steps in Kafka mode: images incl. cashflow-connect, secrets,
                         deps with CDC on, `kafka`, the app chart in Kafka mode, `cdc`
    k3d.py kafka         the Strimzi operator + the kafka-platform release (Kafka, node pool,
                         topics, users; CDC off), the cluster CA copied to the app namespace
    k3d.py cdc           kafka-platform again with CDC on (Connect, the outbox connector, the
                         watchdog): after the app's migrations (publication + grants)

Every step waits with a timeout and stops at the first failure; the order is explicit
(operator -> its CRDs -> the database -> its bootstrap -> Temporal -> the app), never luck.
Tools come from var/tools/ (`make k8s-tools`, checksums verified). Secret values never pass
through a command line: Secrets are applied from a manifest on stdin. Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import k8s_tools  # noqa: E402

CLUSTER = "cashflow"
# The kube context every kubectl / helm call names. k3d by default; 6.6's EKS deploy (the
# aws-apply `up` job) points the same Argo CD install / bootstrap / wait code at the EKS
# cluster (`aws eks update-kubeconfig --alias cashflow-demo`, CASHFLOW_KUBE_CONTEXT).
CONTEXT = os.environ.get("CASHFLOW_KUBE_CONTEXT", f"k3d-{CLUSTER}")
K3S_IMAGE = "rancher/k3s:v1.37.2-k3s1@sha256:21ea6e0fac4e3930c2ce8aa40ddd41a8b18cb3e9a0222c030dc005e7e88c4332"
APP_NS, DATA_NS, TEMPORAL_NS, CNPG_NS = "cashflow", "cashflow-data", "temporal", "cnpg-system"
KAFKA_NS = "kafka"
KYVERNO_NS = "kyverno"
HOST = "cashflow.localhost"
HTTPS_PORT = 8443

CHART = ROOT / "deploy/helm/cashflow"
PLATFORM_CHART = ROOT / "deploy/helm/platform-dev"
EKS_PLATFORM_CHART = ROOT / "deploy/helm/eks-platform"  # 6.6, ADR-042
ODOO_CHART = ROOT / "deploy/helm/odoo"  # 6.6 amendment: the in-cluster demo ERP (EKS)
TEMPORAL_VALUES = ROOT / "deploy/helm/values/temporal-k3d.yaml"
CNPG_VALUES = ROOT / "deploy/helm/values/cnpg-k3d.yaml"
KAFKA_CHART = ROOT / "deploy/helm/kafka-platform"
STRIMZI_VALUES = ROOT / "deploy/helm/values/strimzi.yaml"
EVENTS_VALUES = CHART / "values-k3d-events.yaml"
KYVERNO_VALUES = ROOT / "deploy/helm/values/kyverno-k3d.yaml"
POLICY_CHART = ROOT / "deploy/helm/image-policy"
POLICY_VALUES = {
    "k3d": POLICY_CHART / "values-k3d.yaml",
    "registry": POLICY_CHART / "values-k3d-registry.yaml",
}
SIGNING_PUB = ROOT / "deploy/signing/cosign.pub"
KAFKA_CLUSTER = "cashflow"
CONNECT = "cashflow-cdc"
CONNECTOR = "cashflow-outbox"
# The Kafka users (KafkaUser cashflow-<name>) and the .env key holding each SCRAM password.
KAFKA_USERS = {
    "erp-writer": "CASHFLOW_KAFKA_ERP_WRITER_PASSWORD",
    "signaller": "CASHFLOW_KAFKA_SIGNALLER_PASSWORD",
    "collections": "CASHFLOW_KAFKA_COLLECTIONS_PASSWORD",
    "cdc": "CASHFLOW_KAFKA_CDC_PASSWORD",
    "ops": "CASHFLOW_KAFKA_OPS_PASSWORD",
}
TLS_DIR = ROOT / "var/k3d-tls"

# Upstream charts: exact version + the SHA-256 of the .tgz (downloaded 5 Dec 2026), so a
# re-published tag can't change what we install. Fetched with our own bounded download.
UPSTREAM_CHARTS = {
    "cloudnative-pg": (
        "https://github.com/cloudnative-pg/charts/releases/download/cloudnative-pg-v0.29.2/cloudnative-pg-0.29.2.tgz",
        "9df3f074ecaa8af10277ad155899470618ea9a565d7c7c48187bdc7887655960",
    ),
    "temporal": (
        "https://github.com/temporalio/helm-charts/releases/download/temporal-1.8.0/temporal-1.8.0.tgz",
        "e65b454d620129f3d7da2c16611a7f754e2d89b20b7a135dc5f0916a062f3a9e",
    ),
    # Strimzi 1.3.1 (4 Nov 2026): the release asset's SHA-256 as GitHub records it (7 Dec 2026).
    "strimzi": (
        "https://github.com/strimzi/strimzi-kafka-operator/releases/download/1.3.1/strimzi-kafka-operator-helm-3-chart-1.3.1.tgz",
        "a244949a63447acc2630f00b89d3854f013cf84601654ae27b1c687cf1d70dfe",
    ),
    # Argo CD v3.6.2 (chart argo-cd 10.18.3, 23 Nov 2026; the argo-helm index's digest, the
    # same as the downloaded file's, 8 Dec 2026). 6.3, ADR-039.
    "argo-cd": (
        "https://github.com/argoproj/argo-helm/releases/download/argo-cd-10.18.3/argo-cd-10.18.3.tgz",
        "947e85672c3f0417506540d562b8b4ab4a6cfcb55f4dea1d1b44772417c62549",
    ),
    # Kyverno v1.20.0 (chart kyverno 3.10.0, 11 Nov 2026; = the kyverno.github.io index digest,
    # 9 Dec 2026). 6.4, ADR-040.
    "kyverno": (
        "https://kyverno.github.io/kyverno/kyverno-3.10.0.tgz",
        "55961392dc0821eb367323f0e9585c061dd4407ef7ada921bd56ea1642c2a301",
    ),
    # 6.6 (ADR-042), the EKS environment only. AWS Load Balancer Controller v3.7.0 (chart
    # 3.7.0, appVersion v3.7.0, 24 Nov 2026): the eks-charts index digest = the downloaded
    # file's SHA-256 (16 Dec 2026).
    "aws-load-balancer-controller": (
        "https://aws.github.io/eks-charts/aws-load-balancer-controller-3.7.0.tgz",
        "18cf3fd4e3281cf52a4d925435ad1f85a4a7659e16ec83163edcaf333345d867",
    ),
    # External Secrets Operator v2.15.0 (chart 2.15.0, released 10 Nov 2026; the
    # charts.external-secrets.io index digest = the release asset's SHA-256, 16 Dec 2026).
    "external-secrets": (
        "https://github.com/external-secrets/external-secrets/releases/download/helm-chart-2.15.0/external-secrets-2.15.0.tgz",
        "ed94d41cc67e392ea45e370345eb491b0fdc21387f1aaaefcf8e2e6c85089e1d",
    ),
}

# kubeconform: Kubernetes 1.37.2 schemas and the CRD catalog, both pinned by commit.
K8S_SCHEMAS = (
    "https://raw.githubusercontent.com/yannh/kubernetes-json-schema/"
    "88b0235585da4efb0e4bc6cc00baccf0e327e54d/"
    "{{.NormalizedKubernetesVersion}}-standalone{{.StrictSuffix}}/{{.ResourceKind}}{{.KindSuffix}}.json"
)
CRD_SCHEMAS = (
    "https://raw.githubusercontent.com/datreeio/CRDs-catalog/"
    "784ec895547a36e548e6810b41f27baade3a0890/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"
)
# 6.2b: schemas made from the CRDs of the exact operator charts we install (Strimzi 1.3.1's
# kafka.strimzi.io/v1, CloudNativePG 1.30.2's), checked first: a community catalog may lag a
# new API version (Strimzi's v1 since 1.0) or a new field.
LOCAL_CRD_DIR = ROOT / "var/tools/kubeconform-crds"
LOCAL_CRD_SCHEMAS = LOCAL_CRD_DIR.as_posix() + "/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"

OS = k8s_tools.os_name()


# ------------------------------------------------------------------ running things
def tool(name: str) -> str:
    path = k8s_tools.exe(OS, name)
    if not path.exists():
        sys.exit(f"{name} is not in var/tools/{OS}: run `make k8s-tools` first")
    return str(path)


# P3-19: Helm 4.3's default `--wait` (the kstatus "watcher") sometimes ends after ~3 s with
# "resource Deployment/... not ready. status: InProgress" although the timeout is minutes
# (CI, 17 Dec: Temporal at pod age 3 s; the same symptom is reported upstream on 4.3.1,
# helm/helm#31526, team-loco/loco#2996). `legacy` is Helm 3's polling check, a documented
# Helm 4 strategy: it waits for the Deployments/StatefulSets/Jobs to be ready until --timeout.
WAIT = "--wait=legacy"

def env() -> dict[str, str]:
    e = os.environ | k8s_tools.helm_env(OS)
    e["PATH"] = str(k8s_tools.tools_dir(OS)) + os.pathsep + e.get("PATH", "")
    return e


def run(
    cmd: Sequence[str],
    *,
    timeout: float = 300,
    check: bool = True,
    capture: bool = False,
    stdin: str | None = None,
    echo: bool = True,
) -> subprocess.CompletedProcess[str]:
    shown = " ".join(cmd)
    if echo:
        print(f"$ {shown}", flush=True)
    try:
        result = subprocess.run(
            list(cmd),
            env=env(),
            text=True,
            input=stdin,
            capture_output=capture,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        sys.exit(f"timed out after {timeout:.0f} s: {shown}")
    if check and result.returncode != 0:
        if capture:
            sys.stderr.write(result.stdout + result.stderr)
        sys.exit(f"failed ({result.returncode}): {shown}")
    return result


def kubectl(*args: str, **kw: object) -> subprocess.CompletedProcess[str]:
    return run([tool("kubectl"), "--context", CONTEXT, *args], **kw)  # type: ignore[arg-type]


def helm(*args: str, **kw: object) -> subprocess.CompletedProcess[str]:
    return run([tool("helm"), "--kube-context", CONTEXT, *args], **kw)  # type: ignore[arg-type]


def wait_until(what: str, probe: object, timeout: float, every: float = 5.0) -> None:
    """Poll `probe()` (truthy = done) until `timeout`; never an unbounded wait."""
    deadline = time.monotonic() + timeout
    while True:
        if probe():  # type: ignore[operator]
            print(f"ok: {what}", flush=True)
            return
        if time.monotonic() > deadline:
            sys.exit(f"timed out after {timeout:.0f} s waiting for: {what}")
        time.sleep(every)


def apply_manifest(manifest: dict[str, object] | list[dict[str, object]]) -> None:
    """kubectl apply from stdin (server-side): values never appear in a command line."""
    docs = manifest if isinstance(manifest, list) else [manifest]
    text = "\n---\n".join(json.dumps(d) for d in docs)
    kubectl("apply", "--server-side", "--force-conflicts", "-f", "-", stdin=text, capture=True)


# ------------------------------------------------------------------ helm-check (offline)
def upstream_chart(name: str) -> Path:
    """The pinned upstream chart .tgz in var/tools/charts/, verified by SHA-256."""
    url, sha = UPSTREAM_CHARTS[name]
    out = ROOT / "var/tools/charts" / Path(url).name
    if out.exists() and hashlib.sha256(out.read_bytes()).hexdigest() == sha:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    data = k8s_tools.verified(k8s_tools.Asset(name, url, sha, "bin", ""))
    out.write_bytes(data)
    return out


def kubeconform(manifests: str, label: str, skip: str = "") -> None:
    """Strict: unknown fields fail. `skip`: kinds with no published schema (the upstream
    CRDs themselves: kubernetes-json-schema has none for apiextensions; the API server
    validates a CRD when it is applied)."""
    cache = ROOT / "var/tools/kubeconform-cache"
    cache.mkdir(parents=True, exist_ok=True)
    result = run(
        [
            tool("kubeconform"),
            "-strict",
            "-summary",
            "-kubernetes-version",
            "1.37.2",
            "-cache",
            str(cache),
            "-schema-location",
            K8S_SCHEMAS,
            "-schema-location",
            LOCAL_CRD_SCHEMAS,
            "-schema-location",
            CRD_SCHEMAS,
            *(["-skip", skip] if skip else []),
            "-output",
            "text",
            "-",
        ],
        stdin=manifests,
        capture=True,
        check=False,
        timeout=300,
    )
    sys.stdout.write(f"[{label}] " + result.stdout)
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        sys.exit(f"kubeconform failed for {label}")


def template(
    chart: Path, release: str, namespace: str, values: Sequence[Path] = (), sets: Sequence[str] = ()
) -> str:
    cmd = [
        tool("helm"),
        "template",
        release,
        str(chart),
        "--namespace",
        namespace,
        "--kube-version",
        "1.37.2",
        "--include-crds",
    ]
    for v in values:
        cmd += ["-f", str(v)]
    for s in sets:
        cmd += ["--set", s]
    return run(cmd, capture=True).stdout


def openapi_to_jsonschema(node: object, branch: bool = False) -> object:
    """A CRD's openAPIV3Schema as a strict JSON schema (what kubeconform's own
    openapi2jsonschema does): objects with `properties` refuse unknown keys unless the CRD says
    `x-kubernetes-preserve-unknown-fields`; int-or-string becomes either; `nullable` allows null.
    A `oneOf` / `anyOf` / `allOf` branch only adds constraints to its parent (Strimzi uses
    `oneOf: [{properties: {value}, required: [value]}, ...]`): it is never closed itself."""
    if isinstance(node, list):
        return [openapi_to_jsonschema(n, branch) for n in node]
    if not isinstance(node, dict):
        return node
    out = {
        k: openapi_to_jsonschema(v, k in ("oneOf", "anyOf", "allOf"))
        for k, v in node.items()
    }
    if out.pop("x-kubernetes-int-or-string", False):
        out.pop("type", None)
        out["oneOf"] = [{"type": "string"}, {"type": "integer"}]
    if out.pop("nullable", False) and isinstance(out.get("type"), str):
        out["type"] = [out["type"], "null"]
    if (
        "properties" in out
        and not branch
        and "additionalProperties" not in out
        and not out.get("x-kubernetes-preserve-unknown-fields")
    ):
        out["additionalProperties"] = False
    return out


def write_crd_schemas(rendered: str) -> int:
    """Every CustomResourceDefinition in `rendered` -> var/tools/kubeconform-crds/<group>/
    <kind>_<version>.json (kubeconform's layout). Returns how many were written."""
    import yaml  # helm-check runs with PyYAML (Makefile); the cluster steps don't need it

    count = 0
    for doc in yaml.safe_load_all(rendered):
        if not isinstance(doc, dict) or doc.get("kind") != "CustomResourceDefinition":
            continue
        spec = doc["spec"]
        for version in spec["versions"]:
            schema = (version.get("schema") or {}).get("openAPIV3Schema")
            if not schema:
                continue
            out = LOCAL_CRD_DIR / spec["group"] / f"{spec['names']['kind'].lower()}_{version['name']}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(openapi_to_jsonschema(schema)), encoding="utf-8")
            count += 1
    return count


ALLOWED_OPERATIONS = {"Read", "Write", "Describe", "DescribeConfigs"}


def audit_acls(rendered: str, label: str) -> None:
    """Least privilege over every KafkaUser rule the chart renders (6.2b, ADR-038):
    - operations only Read / Write / Describe / DescribeConfigs (+ Create, only for Kafka
      Connect on its own three internal topics); never Delete, Alter, All;
    - no `*` resource, no prefix pattern except the ops tools' group prefix;
    - a DLQ is written only by its own consumer; Debezium writes no DLQ."""
    import yaml

    problems: list[str] = []
    users = [
        d
        for d in yaml.safe_load_all(rendered)
        if isinstance(d, dict) and d.get("kind") == "KafkaUser"
    ]
    connect_topics = {"cashflow-cdc-configs", "cashflow-cdc-offsets", "cashflow-cdc-status"}
    for user in users:
        name = user["metadata"]["name"]
        for rule in user["spec"]["authorization"]["acls"]:
            res, ops = rule["resource"], set(rule["operations"])
            where = f"{name}: {res.get('type')} {res.get('name')}"
            extra = ops - ALLOWED_OPERATIONS
            if extra and not (
                extra == {"Create"} and name == "cashflow-cdc" and res.get("name") in connect_topics
            ):
                problems.append(f"{where}: {sorted(extra)} not allowed")
            if res.get("name") in (None, "", "*"):
                problems.append(f"{where}: wildcard resource")
            if res.get("patternType") == "prefix" and not (
                name == "cashflow-ops" and res.get("type") == "group"
            ):
                problems.append(f"{where}: prefix pattern")
            if (
                res.get("type") == "topic"
                and str(res.get("name", "")).startswith("cashflow.dlq.")
                and "Write" in ops
                and name != "cashflow-" + str(res["name"]).removeprefix("cashflow.dlq.")
            ):
                problems.append(f"{where}: writes another consumer's DLQ")
    if not users:
        problems.append("no KafkaUser rendered")
    if problems:
        sys.exit(f"ACL audit failed for {label}:\n  " + "\n  ".join(problems))
    print(f"[{label}] ACL audit: {len(users)} users, every rule least-privilege")


KAFKA_CLOUD_SETS = ["cdc.database.host=cashflow.cluster-example.me-central-1.rds.amazonaws.com"]


def cmd_check(_: argparse.Namespace) -> None:
    k3d_values = CHART / "values-k3d.yaml"
    byoc_values = CHART / "values-byoc.yaml"
    kafka_k3d = KAFKA_CHART / "values-k3d.yaml"
    # 0. Local JSON schemas from the CRDs of the operator charts we pin (Strimzi, CNPG).
    crds = template(upstream_chart("strimzi"), "strimzi", KAFKA_NS, [STRIMZI_VALUES]) + "\n---\n"
    crds += template(upstream_chart("cloudnative-pg"), "cnpg", CNPG_NS, [CNPG_VALUES])
    print(f"CRD schemas written: {write_crd_schemas(crds)} (Strimzi 1.3.1, CloudNativePG 1.30.2)")
    # 1. lint: the app chart with each environment's values (the bare chart refuses to
    #    render on purpose: its unit tests check that message), platform-dev, kafka-platform.
    for values in ([k3d_values], [byoc_values], [k3d_values, EVENTS_VALUES]):
        run([tool("helm"), "lint", "--strict", str(CHART), *[a for v in values for a in ("-f", str(v))]], timeout=120)
    run([tool("helm"), "lint", "--strict", str(PLATFORM_CHART)], timeout=120)
    run([tool("helm"), "lint", "--strict", str(PLATFORM_CHART), "--set", "cdc.enabled=true"], timeout=120)
    run([tool("helm"), "lint", "--strict", str(KAFKA_CHART), "-f", str(kafka_k3d)], timeout=120)
    run([tool("helm"), "lint", "--strict", str(KAFKA_CHART), *[a for s in KAFKA_CLOUD_SETS for a in ("--set", s)]], timeout=120)
    # 2. unit tests (helm-unittest), every chart of ours.
    run([tool("helm"), "unittest", "--strict", str(CHART), str(PLATFORM_CHART), str(KAFKA_CHART), str(EKS_PLATFORM_CHART), str(ODOO_CHART)], timeout=300)
    run([tool("helm"), "lint", "--strict", str(ODOO_CHART), "-f", str(ODOO_CHART / "tests/values.yaml")], timeout=120)
    run([tool("helm"), "lint", "--strict", str(EKS_PLATFORM_CHART), "-f", str(ROOT / "deploy/argocd/envs/eks-demo/tests/infra.yaml")], timeout=120)
    run([tool("helm"), "lint", "--strict", str(KAFKA_CHART), "-f", str(kafka_k3d), "--set", "cluster.enabled=false,networkPolicy.enabled=false,cdc.enabled=true"], timeout=120)
    # 3. schemas: every rendered object against Kubernetes 1.37.2 (+ CRDs), strict.
    kubeconform(template(CHART, "cashflow", APP_NS, [k3d_values]), "cashflow k3d")
    kubeconform(template(CHART, "cashflow", APP_NS, [byoc_values]), "cashflow byoc")
    kubeconform(template(CHART, "cashflow", APP_NS, [k3d_values, EVENTS_VALUES]), "cashflow k3d kafka mode")
    kubeconform(
        template(
            CHART,
            "cashflow",
            APP_NS,
            [k3d_values],
            [
                "workerAgents.embed.enabled=true",
                "app.eventsBackend=kafka",
                "app.kafkaBootstrapServers=kafka:9093",
                "gatewayApi.enabled=true",
                "gatewayApi.parentRefs[0].name=public",
                "ingress.hsts.enabled=true",
            ],
        ),
        "cashflow every option on",
    )
    kubeconform(template(PLATFORM_CHART, "platform-dev", DATA_NS), "platform-dev")
    kubeconform(template(PLATFORM_CHART, "platform-dev", DATA_NS, sets=["cdc.enabled=true"]), "platform-dev cdc")
    for label, rendered in (
        ("kafka-platform k3d", template(KAFKA_CHART, "kafka-platform", KAFKA_NS, [kafka_k3d])),
        ("kafka-platform cloud", template(KAFKA_CHART, "kafka-platform", KAFKA_NS, sets=KAFKA_CLOUD_SETS)),
    ):
        kubeconform(rendered, label)
        audit_acls(rendered, label)
    kubeconform(
        template(upstream_chart("temporal"), "temporal", TEMPORAL_NS, [TEMPORAL_VALUES]),
        "temporal k3d",
    )
    kubeconform(
        template(upstream_chart("cloudnative-pg"), "cnpg", CNPG_NS, [CNPG_VALUES]),
        "cloudnative-pg k3d",
        skip="CustomResourceDefinition",
    )
    kubeconform(
        template(upstream_chart("strimzi"), "strimzi", KAFKA_NS, [STRIMZI_VALUES]),
        "strimzi operator",
        skip="CustomResourceDefinition",
    )
    # 6.3 (ADR-039): Argo CD, the app-of-apps, the bootstrap, CI's git server; the project's
    # rules against every child's rendered objects; the chart repositories' digests.
    import argocd

    argocd.check()
    # 6.4 (ADR-040): Kyverno, the image policies, the release key, the image allowlist.
    import image_policy_check

    image_policy_check.check()
    # 6.6 (ADR-042): the EKS demo environment as Argo CD renders it (from argocd.check above).
    import eks_check

    eks_check.check()
    print("helm-check: lint, unit tests and schemas all pass")


# ------------------------------------------------------------------ cluster
def docker_ok() -> None:
    if shutil.which("docker") is None:
        sys.exit("docker is not on PATH")
    if (
        run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture=True,
            check=False,
            timeout=30,
        ).returncode
        != 0
    ):
        sys.exit("Docker is not running: start Docker Desktop first (runbook docs/runbooks/k3d.md)")


def cluster_exists() -> bool:
    out = run([tool("k3d"), "cluster", "list", "-o", "json"], capture=True, timeout=60).stdout
    return any(c.get("name") == CLUSTER for c in json.loads(out or "[]"))


def cmd_up(args: argparse.Namespace) -> None:
    docker_ok()
    if cluster_exists():
        print(f"cluster {CLUSTER} exists; starting it")
        run([tool("k3d"), "cluster", "start", CLUSTER, "--wait", "--timeout", "300s"], timeout=360)
    else:
        # 6.4: pull our signed images from the local registry (made first by
        # `supply_chain.py registry-up`); k3d connects it to the cluster network and writes the
        # nodes' registries.yaml.
        registry = []
        if getattr(args, "registry", False):
            import supply_chain

            supply_chain.cmd_registry_up(args)
            # TLS only: --registry-config overrides the http:// endpoint --registry-use writes,
            # and the CA is mounted where that config points (6.4, ADR-040).
            registry = [
                "--registry-use", supply_chain.REF_HOST,
                "--registry-config", str(supply_chain.REGISTRY_DIR / "registries.yaml"),
                "--volume", f"{supply_chain.REGISTRY_CA.resolve().as_posix()}:{supply_chain.NODE_CA_PATH}@server:*;agent:*",
            ]  # fmt: skip
        run(
            [
                tool("k3d"),
                "cluster",
                "create",
                "--config",
                str(ROOT / "deploy/k3d/cluster.yaml"),
                "--image",
                K3S_IMAGE,
                *registry,
                "--timeout",
                "300s",
                "--wait",
            ],
            timeout=420,
        )
    wait_until(
        "both nodes Ready",
        lambda: (
            kubectl(
                "wait",
                "--for=condition=Ready",
                "node",
                "--all",
                "--timeout=10s",
                capture=True,
                check=False,
            ).returncode
            == 0
        ),
        300,
    )
    for name, label in (
        ("traefik", "app.kubernetes.io/name=traefik"),
        ("metrics-server", "k8s-app=metrics-server"),
        ("coredns", "k8s-app=kube-dns"),
    ):
        wait_until(
            f"{name} running",
            lambda label=label: (
                kubectl(
                    "-n",
                    "kube-system",
                    "wait",
                    "--for=condition=Ready",
                    "pod",
                    "-l",
                    label,
                    "--timeout=10s",
                    capture=True,
                    check=False,
                ).returncode
                == 0
            ),
            300,
        )
    # Pod Security Admission: our namespaces, `restricted` enforced (ADR-037). Temporal's
    # upstream chart is `baseline` (its jobs are not restricted-ready), warned at restricted.
    for ns, level in (
        (APP_NS, "restricted"),
        (DATA_NS, "restricted"),
        (CNPG_NS, "restricted"),
        (TEMPORAL_NS, "baseline"),
        # 6.2b: Strimzi's restricted pod security provider makes its pods restricted-ready.
        (KAFKA_NS, "restricted"),
        # 6.4: Kyverno's pods are restricted-ready (non-root, read-only root, no capabilities).
        (KYVERNO_NS, "restricted"),
    ):
        apply_manifest(
            {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {
                    "name": ns,
                    "labels": {
                        "pod-security.kubernetes.io/enforce": level,
                        "pod-security.kubernetes.io/enforce-version": "v1.37",
                        "pod-security.kubernetes.io/warn": "restricted",
                        "pod-security.kubernetes.io/audit": "restricted",
                    },
                },
            }
        )
    print(f"cluster {CLUSTER} ready (context {CONTEXT})")


def cmd_down(_: argparse.Namespace) -> None:
    if not cluster_exists():
        print(f"no cluster {CLUSTER}")
        return
    run([tool("k3d"), "cluster", "delete", CLUSTER], timeout=300)


IMAGES = ["cashflow-backend:dev", "cashflow-web:dev"]
CONNECT_IMAGE = "cashflow-connect:dev"


def cmd_images(args: argparse.Namespace) -> None:
    docker_ok()
    images = IMAGES + ([CONNECT_IMAGE] if args.events else [])
    if not args.no_build:
        run(["make", "images-app"], timeout=3600)
        if args.events:
            run(["make", "images-connect"], timeout=1800)
    for image in images:
        if (
            run(
                ["docker", "image", "inspect", image], capture=True, check=False, timeout=30
            ).returncode
            != 0
        ):
            sys.exit(f"{image} is not built (make images-app)")
    import_images(images)


# `k3d image import` streams `docker save` into each node; once (CI run 2 of #101) the stream
# broke ("write unix @->/run/docker.sock: use of closed network connection") and k3d then
# hung until the CI step timed out. So: one image per call, each attempt bounded, bounded
# retries, and the result checked on every node instead of trusting k3d's exit code.
IMPORT_ATTEMPTS = 3
IMPORT_TIMEOUT_S = 180  # one image (backend ~0.5 GB) takes well under a minute when healthy


def k3d_nodes() -> list[str]:
    """The cluster's node containers (servers and agents; not the load balancer or tools)."""
    out = run(
        ["docker", "ps", "--filter", f"label=k3d.cluster={CLUSTER}", "--format", "{{.Names}}"],
        capture=True, timeout=60, echo=False,
    ).stdout  # fmt: skip
    pattern = re.compile(rf"^k3d-{re.escape(CLUSTER)}-(server|agent)-\d+$")
    return sorted(n for n in out.split() if pattern.match(n))


def containerd_ref(image: str) -> str:
    """How containerd names a short Docker reference (cashflow-backend:dev)."""
    name = image.split(":", 1)[0]
    if "/" not in name:
        return f"docker.io/library/{image}"
    first = name.split("/", 1)[0]
    return image if "." in first or ":" in first or first == "localhost" else f"docker.io/{image}"


def node_images(node: str) -> set[str] | None:
    r = run(["docker", "exec", node, "ctr", "-n", "k8s.io", "images", "ls", "-q"],
            capture=True, check=False, timeout=60, echo=False)  # fmt: skip
    return set(r.stdout.split()) if r.returncode == 0 else None


def import_images(images: Sequence[str]) -> None:
    nodes = k3d_nodes()
    if not nodes:
        sys.exit(f"no node containers of cluster {CLUSTER} (make k3d-up)")
    for image in images:
        ref = containerd_ref(image)
        # Drop the old reference first, so "present afterwards" can only mean this import
        # (a rebuilt image under the same tag would otherwise pass as the stale one).
        for node in nodes:
            run(["docker", "exec", node, "ctr", "-n", "k8s.io", "images", "rm", ref],
                capture=True, check=False, timeout=60, echo=False)  # fmt: skip
        for attempt in range(1, IMPORT_ATTEMPTS + 1):
            cmd = [tool("k3d"), "image", "import", image, "--cluster", CLUSTER, "--mode", "direct"]
            print(f"$ {' '.join(cmd)}  (attempt {attempt}/{IMPORT_ATTEMPTS}, {IMPORT_TIMEOUT_S} s)", flush=True)
            try:
                rc = subprocess.run(cmd, env=env(), text=True, timeout=IMPORT_TIMEOUT_S, check=False).returncode
            except subprocess.TimeoutExpired:
                rc = -1
                print(f"k3d image import {image} timed out after {IMPORT_TIMEOUT_S} s (killed)", flush=True)
            missing = [n for n in nodes if ref not in (node_images(n) or set())]
            if rc == 0 and not missing:
                print(f"ok: {image} is on {', '.join(nodes)}", flush=True)
                break
            print(f"import of {image}: exit {rc}, missing on {missing or 'none'}", flush=True)
            if attempt == IMPORT_ATTEMPTS:
                sys.exit(f"{image} could not be imported into {missing or nodes} after {IMPORT_ATTEMPTS} attempts")
            time.sleep(5 * attempt)


# ------------------------------------------------------------------ TLS (laptop only)
def cmd_tls(_: argparse.Namespace) -> None:
    """A local CA and a certificate for cashflow.localhost (P-256, 825 days max for the leaf,
    the CA/Browser Forum's old ceiling; browsers accept it once the CA is trusted). Made at
    run time in var/k3d-tls/ (git-ignored); the private keys never leave the laptop / runner."""
    openssl = shutil.which("openssl")
    if openssl is None and os.name == "nt":
        # Git for Windows ships openssl but doesn't put it on PowerShell's PATH (found in the
        # 6.2a live run, 6 Dec 2026): look in its standard install folders.
        for base in (os.environ.get("PROGRAMFILES", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            candidate = Path(base) / "Git" / "usr" / "bin" / "openssl.exe"
            if base and candidate.is_file():
                openssl = str(candidate)
                break
    if openssl is None:
        sys.exit("openssl not found: install Git for Windows (it ships openssl) or put openssl on PATH")
    TLS_DIR.mkdir(parents=True, exist_ok=True)
    ca_key, ca_crt = TLS_DIR / "ca.key", TLS_DIR / "ca.crt"
    key, csr, crt = TLS_DIR / "tls.key", TLS_DIR / "tls.csr", TLS_DIR / "tls.crt"
    ext = TLS_DIR / "san.ext"
    if not ca_crt.exists():
        # Our own config (not the system's default one, whose v3_ca section would add a
        # second basicConstraints next to an -addext one: an invalid CA on OpenSSL 1.1).
        ca_cnf = TLS_DIR / "ca.cnf"
        ca_cnf.write_text(
            "[req]\ndistinguished_name = dn\nprompt = no\nx509_extensions = v3_ca\n"
            "[dn]\nCN = Cashflow Copilot local dev CA\n"
            "[v3_ca]\nbasicConstraints = critical,CA:TRUE\n"
            "keyUsage = critical,keyCertSign,cRLSign\n"
            "subjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid:always\n",
            encoding="ascii",
        )
        run(
            [
                openssl,
                "req",
                "-x509",
                "-new",
                "-config",
                str(ca_cnf),
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-nodes",
                "-keyout",
                str(ca_key),
                "-out",
                str(ca_crt),
                "-days",
                "825",
            ],
            timeout=60,
        )
    ext.write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        f"extendedKeyUsage=serverAuth\nsubjectAltName=DNS:{HOST}\n"
        # Python 3.13 verifies in X509_STRICT mode: the leaf needs its key identifiers.
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n",
        encoding="ascii",
    )
    run(
        [
            openssl,
            "req",
            "-new",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(csr),
            "-subj",
            f"/CN={HOST}",
        ],
        timeout=60,
    )
    run(
        [
            openssl,
            "x509",
            "-req",
            "-in",
            str(csr),
            "-CA",
            str(ca_crt),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(crt),
            "-days",
            "397",
            "-sha256",
            "-extfile",
            str(ext),
        ],
        timeout=60,
    )
    for p in (ca_key, key):
        p.chmod(0o600)
    apply_manifest(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "type": "kubernetes.io/tls",
            "metadata": {"name": "cashflow-tls", "namespace": APP_NS},
            "data": {"tls.crt": b64(crt.read_bytes()), "tls.key": b64(key.read_bytes())},
        }
    )
    print(
        f"TLS: https://{HOST}:{HTTPS_PORT}/ is served with {crt.relative_to(ROOT)}; "
        f"trust {ca_crt.relative_to(ROOT)} in the browser (runbook) or accept the warning"
    )


# ------------------------------------------------------------------ Secrets
def b64(data: bytes | str) -> str:
    return base64.b64encode(data.encode() if isinstance(data, str) else data).decode()


def read_env_file() -> dict[str, str]:
    path = ROOT / ".env"
    if not path.exists():
        sys.exit(".env is missing: run `make env` first")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, _, v = line.partition("=")
            values[k.strip()] = v.strip()
    return values


def need(values: dict[str, str], *keys: str) -> None:
    missing = [k for k in keys if not values.get(k)]
    if missing:
        sys.exit(f".env lacks {', '.join(missing)}: run `make env` (it adds missing keys)")


PG_RW = f"cashflow-pg-rw.{DATA_NS}.svc.cluster.local:5432"
# Optional provider / integration keys copied into the app Secret when set in .env.
OPTIONAL_APP_KEYS = (
    "SSO_FLOW_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "OIDC_ENTRA_CLIENT_ID",
    "OIDC_ENTRA_CLIENT_SECRET",
    "OIDC_GOOGLE_CLIENT_ID",
    "OIDC_GOOGLE_CLIENT_SECRET",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
)


def secret(
    name: str, namespace: str, data: dict[str, str], kind: str = "Opaque"
) -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "type": kind,
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {
                "app.kubernetes.io/part-of": "cashflow-copilot",
                "cashflow.io/source": "make-k3d-secrets",
            },
        },
        "data": {k: b64(v) for k, v in data.items()},
    }


def cmd_secrets(_: argparse.Namespace) -> None:
    """The Secrets the charts reference (by name only), from .env and the dev JWT keys.
    Applied from stdin; 6.6 replaces this with External Secrets (same names, same keys)."""
    v = read_env_file()
    need(
        v,
        "CASHFLOW_MIGRATOR_PASSWORD",
        "CASHFLOW_APP_PASSWORD",
        "CASHFLOW_TEMPORAL_PASSWORD",
        "S3_ACCESS_KEY",
        "S3_SECRET_KEY",
        "LOCAL_MASTER_KEY",
    )
    keys = ROOT / "var/keys"
    if not (keys / "jwt.pem").exists():
        run(["make", "keys"], timeout=120)
    app_env = {
        "DATABASE_URL": f"postgresql+asyncpg://cashflow_app:{v['CASHFLOW_APP_PASSWORD']}@{PG_RW}/cashflow",
        "REDIS_URL": f"redis://redis.{DATA_NS}.svc.cluster.local:6379/0",
        "S3_ACCESS_KEY": v["S3_ACCESS_KEY"],
        "S3_SECRET_KEY": v["S3_SECRET_KEY"],
        "LOCAL_MASTER_KEY": v["LOCAL_MASTER_KEY"],
    } | {k: v[k] for k in OPTIONAL_APP_KEYS if v.get(k)}
    manifests = [
        # cashflow namespace: what the app chart references.
        secret("cashflow-app-env", APP_NS, app_env),
        secret(
            "cashflow-migrator",
            APP_NS,
            {
                "DATABASE_MIGRATOR_URL": f"postgresql+psycopg://cashflow_migrator:{v['CASHFLOW_MIGRATOR_PASSWORD']}@{PG_RW}/cashflow",
            },
        ),
        secret(
            "cashflow-jwt",
            APP_NS,
            {
                "jwt.pem": (keys / "jwt.pem").read_text(encoding="ascii"),
                "jwt.pub": (keys / "jwt.pub").read_text(encoding="ascii"),
            },
        ),
        # cashflow-data: the database roles (CNPG bootstrap + platform-dev's role job) and RustFS.
        secret(
            "cashflow-pg-migrator",
            DATA_NS,
            {
                "username": "cashflow_migrator",
                "password": v["CASHFLOW_MIGRATOR_PASSWORD"],
            },
            "kubernetes.io/basic-auth",
        ),
        secret(
            "cashflow-db-roles",
            DATA_NS,
            {
                "app-password": v["CASHFLOW_APP_PASSWORD"],
                "temporal-password": v["CASHFLOW_TEMPORAL_PASSWORD"],
            },
        ),
        secret(
            "rustfs-credentials",
            DATA_NS,
            {
                "RUSTFS_ACCESS_KEY": v["S3_ACCESS_KEY"],
                "RUSTFS_SECRET_KEY": v["S3_SECRET_KEY"],
            },
        ),
        # temporal: its two stores' password (the chart's existingSecret, key `password`).
        secret("temporal-db", TEMPORAL_NS, {"password": v["CASHFLOW_TEMPORAL_PASSWORD"]}),
    ]
    # 6.2b: the Kafka users' SCRAM passwords (kafka: the KafkaUser's source; cashflow: the
    # same value for the app's consumers and tools) and Debezium's database login (CNPG's
    # managed role in cashflow-data; Connect + the watchdog in kafka). Only when .env has them
    # (make env adds them), so a 6.2a-only .env still works for the core stack.
    if all(v.get(k) for k in [*KAFKA_USERS.values(), "CASHFLOW_DEBEZIUM_PASSWORD"]):
        for user, key in KAFKA_USERS.items():
            manifests.append(secret(f"cashflow-kafka-user-{user}", KAFKA_NS, {"password": v[key]}))
            if user != "cdc":
                manifests.append(secret(f"cashflow-kafka-{user}", APP_NS, {"password": v[key]}))
        dbz = v["CASHFLOW_DEBEZIUM_PASSWORD"]
        manifests.append(
            secret(
                "cashflow-pg-debezium",
                DATA_NS,
                {"username": "cashflow_debezium", "password": dbz},
                "kubernetes.io/basic-auth",
            )
        )
        manifests.append(secret("cashflow-debezium-db", KAFKA_NS, {"password": dbz}))
    else:
        print("note: .env has no Kafka user passwords (run `make env`): Kafka Secrets skipped")
    apply_manifest(manifests)
    names = [m["metadata"] for m in manifests]
    print("secrets applied: " + ", ".join(f"{n['namespace']}/{n['name']}" for n in names))  # type: ignore[index]


# ------------------------------------------------------------------ dependencies
def rollout_ready(namespace: str, selector: str) -> bool:
    return (
        kubectl(
            "-n",
            namespace,
            "wait",
            "--for=condition=Ready",
            "pod",
            "-l",
            selector,
            "--timeout=10s",
            capture=True,
            check=False,
        ).returncode
        == 0
    )


def policy_ready(kind: str, name: str) -> bool:
    """Kyverno's own verdict on a policy: compiled and its webhook configured."""
    r = kubectl("get", kind, name, "-o", "jsonpath={.status.conditionStatus.ready}",
                capture=True, check=False, timeout=60, echo=False)  # fmt: skip
    return r.returncode == 0 and r.stdout.strip() == "true"


def policy_status(kind: str, name: str) -> str:
    r = kubectl("get", kind, name, "-o", "jsonpath={.status.conditionStatus}",
                capture=True, check=False, timeout=60, echo=False)  # fmt: skip
    return (r.stdout or r.stderr).strip()[:800]


def kyverno_install(policy: str) -> None:
    """Kyverno (admission controller) + our two image policies, before any workload: from then
    on every pod in our namespaces is checked (6.4, ADR-040)."""
    # The signed path: Kyverno must trust the local registry's CA (it verifies over TLS; no
    # plain HTTP, no skipped verification). The chart mounts this bundle as the pod's CA file.
    trust: list[str] = []
    if policy == "registry":
        import supply_chain

        if not supply_chain.REGISTRY_CA.exists():
            sys.exit("POLICY=registry needs the local registry's CA: run `make supply-chain-registry` first")
        trust = ["--set-file", f"admissionController.caCertificates.data={supply_chain.REGISTRY_CA}"]
    helm(
        "upgrade", "--install", "kyverno", str(upstream_chart("kyverno")),
        "--namespace", KYVERNO_NS, "-f", str(KYVERNO_VALUES), *trust, WAIT, "--timeout", "5m",
        timeout=420,
    )  # fmt: skip
    for crd in ("imagevalidatingpolicies", "validatingpolicies"):
        wait_until(
            f"CRD {crd}.policies.kyverno.io established",
            lambda crd=crd: kubectl(
                "wait", "--for=condition=Established", f"crd/{crd}.policies.kyverno.io",
                "--timeout=10s", capture=True, check=False, echo=False,
            ).returncode == 0,
            120,
        )  # fmt: skip
    helm(
        "upgrade", "--install", "image-policy", str(POLICY_CHART), "--namespace", KYVERNO_NS,
        "-f", str(POLICY_VALUES[policy]), timeout=180,
    )  # fmt: skip
    for kind, name in (("imagevalidatingpolicy", "cashflow-signed-images"), ("validatingpolicy", "cashflow-image-sources")):
        deadline = time.monotonic() + 180
        while not policy_ready(kind, name):
            if time.monotonic() > deadline:
                sys.exit(f"timed out after 180 s waiting for {kind}/{name} to be ready: {policy_status(kind, name)}")
            time.sleep(5)
        print(f"ok: {kind}/{name} ready (Enforce)")
    kubectl("-n", KYVERNO_NS, "get", "pods")


def cmd_kyverno(args: argparse.Namespace) -> None:
    kyverno_install(args.policy)


def cmd_deps(args: argparse.Namespace) -> None:
    # 0. 6.4: the admission policies first, so every pod below is checked (ADR-040).
    kyverno_install(args.policy)
    # 1. The CloudNativePG operator (its CRDs come with its chart).
    helm(
        "upgrade",
        "--install",
        "cnpg",
        str(upstream_chart("cloudnative-pg")),
        "--namespace",
        CNPG_NS,
        "-f",
        str(CNPG_VALUES),
        WAIT,
        "--timeout",
        "5m",
        timeout=420,
    )
    wait_until(
        "the CNPG Cluster CRD is established",
        lambda: (
            kubectl(
                "wait",
                "--for=condition=Established",
                "crd/clusters.postgresql.cnpg.io",
                "--timeout=10s",
                capture=True,
                check=False,
            ).returncode
            == 0
        ),
        120,
    )
    # 2. platform-dev: the Postgres Cluster, Redis, RustFS; its post-install hook creates the
    #    roles, databases, grants and extensions once Postgres is up (bounded by the Job).
    helm(
        "upgrade",
        "--install",
        "platform-dev",
        str(PLATFORM_CHART),
        "--namespace",
        DATA_NS,
        *(["--set", "cdc.enabled=true"] if args.events else []),
        WAIT,
        "--timeout",
        "10m",
        timeout=720,
    )
    wait_until(
        "Postgres (CNPG cluster) Ready",
        lambda: (
            kubectl(
                "-n",
                DATA_NS,
                "wait",
                "--for=condition=Ready",
                "cluster.postgresql.cnpg.io/cashflow-pg",
                "--timeout=10s",
                capture=True,
                check=False,
            ).returncode
            == 0
        ),
        600,
    )
    if args.events:
        # CloudNativePG reconciles managed roles after the instance is up: the Debezium login
        # must exist before the app's migrations run (0028 grants to it only if it exists).
        wait_until("CNPG reconciled the cashflow_debezium role", debezium_role_ready, 300)
    wait_until("Redis Ready", lambda: rollout_ready(DATA_NS, "app.kubernetes.io/name=redis"), 300)
    wait_until("RustFS Ready", lambda: rollout_ready(DATA_NS, "app.kubernetes.io/name=rustfs"), 300)
    # 3. Temporal on that Postgres (its schema jobs are pre-install hooks; --wait covers them).
    helm(
        "upgrade",
        "--install",
        "temporal",
        str(upstream_chart("temporal")),
        "--namespace",
        TEMPORAL_NS,
        "-f",
        str(TEMPORAL_VALUES),
        WAIT,
        "--timeout",
        "12m",
        timeout=780,
    )
    wait_until(
        "Temporal frontend Ready",
        lambda: rollout_ready(TEMPORAL_NS, "app.kubernetes.io/component=frontend"),
        300,
    )
    print("dependencies ready: cnpg, platform-dev (postgres, redis, rustfs), temporal")


def debezium_role_ready() -> bool:
    r = kubectl(
        "-n", DATA_NS, "exec", "cashflow-pg-1", "-c", "postgres", "--",
        "psql", "-tAc", "SELECT rolreplication FROM pg_roles WHERE rolname = 'cashflow_debezium'",
        capture=True, check=False, timeout=60, echo=False,
    )  # fmt: skip
    return r.returncode == 0 and r.stdout.strip() == "t"


def cr_ready(kind: str, name: str, namespace: str = KAFKA_NS) -> bool:
    """A Strimzi resource's `Ready` condition is True (the operator's own verdict)."""
    r = kubectl(
        "-n", namespace, "get", kind, name, "-o",
        "jsonpath={.status.conditions[?(@.type=='Ready')].status}",
        capture=True, check=False, timeout=60, echo=False,
    )  # fmt: skip
    return r.returncode == 0 and r.stdout.strip() == "True"


def all_ready(kind: str, selector: str, namespace: str = KAFKA_NS) -> bool:
    r = kubectl("-n", namespace, "get", kind, "-l", selector, "-o", "json",
                capture=True, check=False, timeout=60, echo=False)  # fmt: skip
    if r.returncode != 0:
        return False
    items = json.loads(r.stdout or "{}").get("items", [])
    return bool(items) and all(
        any(c.get("type") == "Ready" and c.get("status") == "True"
            for c in (i.get("status") or {}).get("conditions") or [])
        for i in items
    )  # fmt: skip


def kafka_platform(cdc: bool) -> None:
    helm(
        "upgrade",
        "--install",
        "kafka-platform",
        str(KAFKA_CHART),
        "--namespace",
        KAFKA_NS,
        "-f",
        str(KAFKA_CHART / "values-k3d.yaml"),
        "--set",
        f"cdc.enabled={'true' if cdc else 'false'}",
        "--timeout",
        "10m",
        timeout=720,
    )


def cmd_kafka(_: argparse.Namespace) -> None:
    """The Strimzi operator, then the Kafka cluster with its topics and users (CDC off: Connect
    needs the app's migrations first), then the cluster CA and the dev corpus handed to the
    app's namespace."""
    helm(
        "upgrade", "--install", "strimzi", str(upstream_chart("strimzi")),
        "--namespace", KAFKA_NS, "-f", str(STRIMZI_VALUES), WAIT, "--timeout", "5m",
        timeout=420,
    )  # fmt: skip
    for crd in ("kafkas", "kafkanodepools", "kafkatopics", "kafkausers", "kafkaconnects", "kafkaconnectors"):
        wait_until(
            f"CRD {crd}.kafka.strimzi.io established",
            lambda crd=crd: kubectl(
                "wait", "--for=condition=Established", f"crd/{crd}.kafka.strimzi.io",
                "--timeout=10s", capture=True, check=False, echo=False,
            ).returncode == 0,
            120,
        )  # fmt: skip
    kafka_platform(cdc=False)
    wait_until(f"Kafka {KAFKA_CLUSTER} Ready", lambda: cr_ready("kafka", KAFKA_CLUSTER), 900, every=10)
    wait_until("every KafkaTopic Ready", lambda: all_ready("kafkatopics", f"strimzi.io/cluster={KAFKA_CLUSTER}"), 300)
    wait_until("every KafkaUser Ready", lambda: all_ready("kafkausers", f"strimzi.io/cluster={KAFKA_CLUSTER}"), 300)
    kafka_handoff()
    kubectl("-n", KAFKA_NS, "get", "kafka,kafkanodepools,kafkatopics,kafkausers,pods")


def kafka_handoff() -> None:
    """The cluster CA and the dev corpus handed to the app's namespace (also called by
    scripts/argocd.py when Argo CD deploys Kafka: a Secret can't cross namespaces, and 6.6's
    trust-manager / External Secrets replace this copy)."""
    # The cluster CA for the app's clients (6.6: trust-manager / External Secrets do this).
    r = kubectl(
        "-n", KAFKA_NS, "get", "secret", f"{KAFKA_CLUSTER}-cluster-ca-cert",
        "-o", "jsonpath={.data.ca\\.crt}", capture=True, echo=False,
    )  # fmt: skip
    ca = base64.b64decode(r.stdout.strip()).decode("ascii")
    if "BEGIN CERTIFICATE" not in ca:
        sys.exit("the Strimzi cluster CA certificate is not readable")
    apply_manifest(secret("cashflow-kafka-ca", APP_NS, {"ca.crt": ca}))
    # The demo corpus for the fake ERP (dev / CI only; the chart refuses it with app.env=prod).
    corpus = ROOT / "corpus"
    apply_manifest(
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "cashflow-dev-corpus", "namespace": APP_NS,
                         "labels": {"cashflow.io/source": "make-k3d-kafka"}},
            "data": {
                "master_data.json": (corpus / "master_data.json").read_text(encoding="utf-8"),
                "invoices.json": (corpus / "odoo_seeds" / "invoices.json").read_text(encoding="utf-8"),
            },
        }
    )  # fmt: skip


def connector_state() -> dict[str, object]:
    """The connector's status as Strimzi copies it into the KafkaConnector resource."""
    r = kubectl("-n", KAFKA_NS, "get", "kafkaconnector", CONNECTOR, "-o", "json",
                capture=True, check=False, timeout=60, echo=False)  # fmt: skip
    if r.returncode != 0:
        return {}
    status = json.loads(r.stdout or "{}").get("status") or {}
    return status.get("connectorStatus") or {}


def connector_running() -> bool:
    s = connector_state()
    tasks = s.get("tasks") or []
    return (s.get("connector") or {}).get("state") == "RUNNING" and bool(tasks) and all(  # type: ignore[union-attr]
        t.get("state") == "RUNNING" for t in tasks  # type: ignore[union-attr]
    )


def cmd_cdc(_: argparse.Namespace) -> None:
    """Kafka Connect, the outbox connector and the watchdog: after the app's migrations made
    the publication (0026) and granted Debezium its reads (0028)."""
    kafka_platform(cdc=True)
    wait_until(f"KafkaConnect {CONNECT} Ready", lambda: cr_ready("kafkaconnect", CONNECT), 900, every=10)
    wait_until(f"KafkaConnector {CONNECTOR} Ready", lambda: cr_ready("kafkaconnector", CONNECTOR), 300)
    wait_until("the connector and its task RUNNING", connector_running, 300)
    wait_until(
        "the Connect watchdog Ready (CDC healthy: connector RUNNING, slot active)",
        lambda: rollout_ready(KAFKA_NS, "app.kubernetes.io/name=connect-watchdog"),
        300,
    )
    kubectl("-n", KAFKA_NS, "get", "kafkaconnect,kafkaconnector,pods")


def cmd_install(args: argparse.Namespace) -> None:
    values = ["-f", str(CHART / "values-k3d.yaml")]
    if args.events:
        values += ["-f", str(EVENTS_VALUES)]
    for extra_file in args.values or []:
        values += ["-f", extra_file]
    for extra in args.set or []:
        values += ["--set", extra]
    helm(
        "upgrade",
        "--install",
        "cashflow",
        str(CHART),
        "--namespace",
        APP_NS,
        *values,
        WAIT,
        "--timeout",
        "10m",
        timeout=720,
    )
    kubectl("-n", APP_NS, "get", "pods", "-o", "wide")


def cmd_test(_: argparse.Namespace) -> None:
    try:
        helm("test", "cashflow", "--namespace", APP_NS, "--logs", "--timeout", "5m", timeout=420)
    finally:
        kubectl(
            "-n",
            APP_NS,
            "delete",
            "pods,serviceaccounts",
            "-l",
            "cashflow.io/helm-test=true",
            "--ignore-not-found",
            "--wait=true",
            "--timeout=60s",
            check=False,
            timeout=90,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "down", "tls", "secrets", "test", "kafka", "cdc"):
        sub.add_parser(name)
    up = sub.add_parser("up")
    up.add_argument("--registry", action="store_true", help="pull from the local registry (6.4)")
    policy_help = "k3d: local builds allowed by name; registry: only our signed images (6.4)"
    kyverno = sub.add_parser("kyverno")
    kyverno.add_argument("--policy", choices=sorted(POLICY_VALUES), default="k3d", help=policy_help)
    images = sub.add_parser("images")
    images.add_argument("--no-build", action="store_true", help="import already built images")
    images.add_argument("--events", action="store_true", help="also cashflow-connect (6.2b)")
    deps = sub.add_parser("deps")
    deps.add_argument("--events", action="store_true", help="Postgres with the Debezium login")
    deps.add_argument("--policy", choices=sorted(POLICY_VALUES), default="k3d", help=policy_help)
    install = sub.add_parser("install")
    install.add_argument("--set", action="append", help="an extra --set for the app chart")
    install.add_argument("--values", action="append", help="an extra values file (6.4: our images by digest)")
    install.add_argument("--events", action="store_true", help="Kafka mode (values-k3d-events)")
    args = parser.parse_args()
    {
        "check": cmd_check,
        "up": cmd_up,
        "down": cmd_down,
        "images": cmd_images,
        "tls": cmd_tls,
        "secrets": cmd_secrets,
        "deps": cmd_deps,
        "install": cmd_install,
        "test": cmd_test,
        "kafka": cmd_kafka,
        "cdc": cmd_cdc,
        "kyverno": cmd_kyverno,
    }[args.command](args)


if __name__ == "__main__":
    main()
