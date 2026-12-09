# ruff: noqa: T201, E501  (part of `make helm-check`: prints, runs the pinned tools)
"""6.4 (ADR-040) offline checks, called by `make helm-check` (scripts/k3d.py check).

1. Kyverno 1.20 as we install it (chart 3.10.0 + deploy/helm/values/kyverno-k3d.yaml): strict
   schemas, every pod PSA `restricted`, every image by digest; its CRDs become local JSON
   schemas, so our policies are validated against the exact API version we run.
2. The image-policy chart: lint, helm-unittest, schemas, for every environment file; the bare
   chart refuses to render (no registry, no key).
3. The release key: deploy/signing/cosign.pub and the chart's signing.publicKey are the same
   PEM public key (a mismatch would make the cluster reject every image CI signs).
4. The allowlist is complete and minimal: every image every chart renders in every k3d
   environment is either ours, a thirdParty digest or (import path only) a localDevImage;
   and every thirdParty entry is used by some chart (no stale digests).
"""

from __future__ import annotations

import sys
from typing import Any

import k3d

NAMESPACES_OF_OURS = {"cashflow", "cashflow-data", "cnpg-system", "temporal", "kafka"}


def _yaml() -> Any:
    import yaml

    return yaml


def pod_specs(doc: dict[str, Any]) -> list[dict[str, Any]]:
    kind = doc.get("kind")
    if kind in ("Deployment", "StatefulSet", "Job", "DaemonSet", "ReplicaSet"):
        return [doc["spec"]["template"]["spec"]]
    if kind == "CronJob":
        return [doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]]
    if kind == "Pod":
        return [doc["spec"]]
    return []


def images_of(rendered: str, kafka_version: str = "") -> set[str]:
    """Every image a set of manifests will run, including the images operators put into the
    pods they create: CNPG's Cluster.imageName (+ the operator image as an init container,
    already in the operator's Deployment), KafkaConnect.image, and Strimzi's Kafka image for
    the version our Kafka resource asks for (from the operator's STRIMZI_KAFKA_IMAGES)."""
    found: set[str] = set()
    for d in _yaml().safe_load_all(rendered):
        if not isinstance(d, dict):
            continue
        kind = d.get("kind")
        if kind == "Cluster" and d.get("apiVersion", "").startswith("postgresql.cnpg.io/"):
            found.add(d["spec"]["imageName"])
        if kind == "KafkaConnect":
            found.add(d["spec"]["image"])
        for spec in pod_specs(d):
            for c in (spec.get("initContainers") or []) + spec.get("containers", []):
                found.add(c["image"])
                for e in c.get("env") or []:
                    if e.get("name") == "STRIMZI_KAFKA_IMAGES" and kafka_version:
                        for line in str(e.get("value", "")).split():
                            version, _, image = line.partition("=")
                            if version == kafka_version:
                                found.add(image)
    return found


def check_kyverno() -> None:
    from argocd import restricted_violations

    rendered = k3d.template(
        k3d.upstream_chart("kyverno"), "kyverno", k3d.KYVERNO_NS, [k3d.KYVERNO_VALUES]
    )
    print(
        f"Kyverno CRD schemas written: {k3d.write_crd_schemas(rendered)} (kyverno 3.10.0, v1.20.0)"
    )
    k3d.kubeconform(rendered, "kyverno k3d", skip="CustomResourceDefinition")
    problems = restricted_violations(rendered)
    images = images_of(rendered)
    problems += [f"image not pinned by digest: {i}" for i in sorted(images) if "@sha256:" not in i]
    kinds = {d.get("kind") for d in _yaml().safe_load_all(rendered) if isinstance(d, dict)}
    deployments = [d["metadata"]["name"] for d in _yaml().safe_load_all(rendered)
                   if isinstance(d, dict) and d.get("kind") == "Deployment"]  # fmt: skip
    if deployments != ["kyverno-admission-controller"]:
        problems.append(f"k3d runs the admission controller only, got Deployments {deployments}")
    if problems:
        sys.exit("Kyverno install check failed:\n  " + "\n  ".join(problems))
    print(
        f"[kyverno k3d] admission controller only, every pod restricted, {len(images)} images by digest ({len(kinds)} kinds)"
    )


def policy_values(extra: str | None = None) -> dict[str, Any]:
    values: dict[str, Any] = _yaml().safe_load(
        (k3d.POLICY_CHART / "values.yaml").read_text(encoding="utf-8")
    )
    if extra:
        values |= _yaml().safe_load((k3d.POLICY_CHART / extra).read_text(encoding="utf-8")) or {}
    return values


def check_key() -> None:
    if not k3d.SIGNING_PUB.exists():
        sys.exit(
            "deploy/signing/cosign.pub is missing: run scripts/signing_keygen.py (runbook docs/runbooks/supply-chain.md)"
        )
    committed = k3d.SIGNING_PUB.read_text(encoding="utf-8").strip()
    in_chart = str(policy_values()["signing"].get("publicKey") or "").strip()
    if not committed.startswith("-----BEGIN PUBLIC KEY-----") or committed != in_chart:
        sys.exit("deploy/signing/cosign.pub and deploy/helm/image-policy/values.yaml signing.publicKey differ "
                 "(or are not a PEM public key): one release key, the same bytes in both (scripts/signing_keygen.py writes both)")  # fmt: skip
    print("[signing] deploy/signing/cosign.pub = the image policy's signing.publicKey")


def check_policy_chart() -> None:
    chart = str(k3d.POLICY_CHART)
    bare = k3d.run(
        [k3d.tool("helm"), "template", "p", chart],
        capture=True,
        check=False,
        timeout=60,
        echo=False,
    )
    if bare.returncode == 0 or "ours.registries is empty" not in bare.stderr:
        sys.exit("image-policy: the bare chart must refuse to render (no registry set)")
    for env, values in k3d.POLICY_VALUES.items():
        k3d.run([k3d.tool("helm"), "lint", "--strict", chart, "-f", str(values)], timeout=120)
        k3d.kubeconform(
            k3d.template(k3d.POLICY_CHART, "image-policy", k3d.KYVERNO_NS, [values]),
            f"image-policy {env}",
        )
    k3d.run([k3d.tool("helm"), "unittest", "--strict", chart], timeout=300)


def renders(env: str) -> list[tuple[str, str, str]]:
    """(label, rendered manifests, Kafka version) of every chart k3d deploys into our
    namespaces, for one policy environment. `registry`: our images by digest from the local
    registry (as `supply_chain.py values` writes them)."""
    app_values = [k3d.CHART / "values-k3d.yaml"]
    digest = "sha256:" + "0" * 64
    ours = [] if env == "k3d" else [
        f"image.backend.repository=k3d-cashflow-registry:5000/cashflow-backend,image.backend.digest={digest}",
        f"image.backendEmbed.repository=k3d-cashflow-registry:5000/cashflow-backend-embed,image.backendEmbed.digest={digest}",
        f"image.web.repository=k3d-cashflow-registry:5000/cashflow-web,image.web.digest={digest}",
    ]  # fmt: skip
    connect = [] if env == "k3d" else [
        f"cdc.image.repository=k3d-cashflow-registry:5000/cashflow-connect,cdc.image.digest={digest}",
        f"cdc.watchdog.image.repository=k3d-cashflow-registry:5000/cashflow-backend,cdc.watchdog.image.digest={digest}",
    ]  # fmt: skip
    kafka_values = _yaml().safe_load((k3d.KAFKA_CHART / "values.yaml").read_text(encoding="utf-8"))
    kafka_version = str(kafka_values["cluster"]["version"])
    return [
        ("cnpg", k3d.template(k3d.upstream_chart("cloudnative-pg"), "cnpg", k3d.CNPG_NS, [k3d.CNPG_VALUES]), ""),
        ("platform-dev cdc", k3d.template(k3d.PLATFORM_CHART, "platform-dev", k3d.DATA_NS, sets=["cdc.enabled=true"]), ""),
        ("temporal", k3d.template(k3d.upstream_chart("temporal"), "temporal", k3d.TEMPORAL_NS, [k3d.TEMPORAL_VALUES]), ""),
        ("strimzi", k3d.template(k3d.upstream_chart("strimzi"), "strimzi", k3d.KAFKA_NS, [k3d.STRIMZI_VALUES]), kafka_version),
        ("kafka-platform", k3d.template(k3d.KAFKA_CHART, "kafka-platform", k3d.KAFKA_NS,
                                        [k3d.KAFKA_CHART / "values-k3d.yaml"], ["cdc.enabled=true", *connect]), ""),
        ("cashflow", k3d.template(k3d.CHART, "cashflow", k3d.APP_NS, app_values, ["workerAgents.embed.enabled=true", *ours]), ""),
        ("cashflow kafka mode", k3d.template(k3d.CHART, "cashflow", k3d.APP_NS, [*app_values, k3d.EVENTS_VALUES], ours), ""),
    ]  # fmt: skip


def check_allowlist() -> None:
    problems: list[str] = []
    used: set[str] = set()
    for env, file in k3d.POLICY_VALUES.items():
        values = policy_values(file.name)
        prefixes = [f"{r.rstrip('/')}/cashflow-" for r in values["ours"]["registries"]]
        allowed = set(values["thirdParty"]) | set(values.get("localDevImages") or [])
        for label, rendered, kafka_version in renders(env):
            for image in sorted(images_of(rendered, kafka_version)):
                if image in allowed:
                    used.add(image)
                elif not any(image.startswith(p) for p in prefixes):
                    problems.append(
                        f"[{env}] {label}: {image} is neither ours nor allowlisted: the cluster would refuse it"
                    )
                elif "@sha256:" not in image:
                    problems.append(
                        f"[{env}] {label}: our image {image} has no digest: the cluster would refuse it"
                    )
    stale = sorted(set(policy_values()["thirdParty"]) - used)
    problems += [f"thirdParty entry used by no chart (remove it): {s}" for s in stale]
    if problems:
        sys.exit("image allowlist check failed:\n  " + "\n  ".join(problems))
    print(
        f"[image-policy] every rendered image of every k3d environment is admitted; {len(used)} allowlist entries, none stale"
    )


def check() -> None:
    check_kyverno()
    check_key()
    check_policy_chart()
    check_allowlist()
    print("image-policy check: Kyverno, the policies, the release key and the allowlist all pass")
