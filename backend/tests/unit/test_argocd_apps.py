"""6.3 (ADR-039): the app-of-apps' children stay inside the AppProject `cashflow`.

`deploy/argocd/apps/values.yaml` declares the project (namespaces, Helm repositories,
cluster-wide objects) and every child Application (namespace, source, wave). A child aimed
at a namespace or a repository the project doesn't allow would be refused by Argo CD at
sync time in the cluster; this test fails first, here, without a cluster. The rendered
check (every object each child would create, against the project's whitelist) runs in
`make helm-check` (scripts/argocd.py check), which needs Helm.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]  # PyYAML (dev env), no stubs installed

ROOT = Path(__file__).resolve().parents[3]
APPS = ROOT / "deploy" / "argocd" / "apps" / "values.yaml"
ENV_K3D = ROOT / "deploy" / "argocd" / "envs" / "k3d"
NAMESPACES = ROOT / "deploy" / "argocd" / "namespaces"
K3D_SCRIPT = ROOT / "scripts" / "k3d.py"
APP_CHART = ROOT / "deploy" / "helm" / "cashflow"


def load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def apps() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = load(APPS)["apps"]
    return result


def test_every_child_namespace_is_a_project_destination() -> None:
    allowed = set(load(APPS)["project"]["namespaces"])
    for name, app in apps().items():
        assert app["namespace"] in allowed, name


def test_every_child_source_is_allowed_by_the_project() -> None:
    """Git sources are this repository (the project's first sourceRepo, set at bootstrap);
    Helm sources must name one of the project's Helm repositories."""
    helm_repos = load(APPS)["helmRepos"]
    for name, app in apps().items():
        source = app["source"]
        assert source["type"] in {"git", "helm", "directory"}, name
        if source["type"] == "helm":
            assert source["repo"] in helm_repos, name
            assert helm_repos[source["repo"]].startswith("https://"), name
        else:
            assert (ROOT / source["path"]).is_dir(), name


def test_upstream_chart_versions_are_the_pinned_ones() -> None:
    """The version Argo CD pulls from each Helm repository is the .tgz pinned (with its
    SHA-256) in scripts/k3d.py for the Helm path; helm-check compares the repository's digest."""
    pinned = K3D_SCRIPT.read_text(encoding="utf-8")
    for name, app in apps().items():
        source = app["source"]
        if source["type"] == "helm":
            chart, version = re.escape(source["chart"]), re.escape(source["version"])
            pattern = rf"/{chart}-(?:helm-3-chart-)?{version}\.tgz"
            assert re.search(pattern, pinned), name


def test_value_files_exist() -> None:
    env = load(ENV_K3D / "apps.yaml")
    for name, app in apps().items():
        files = app.get("valueFiles", []) + app.get("kafkaValueFiles", [])
        files += env.get("apps", {}).get(name, {}).get("valueFiles", [])
        for f in files:
            assert (ROOT / f).is_file(), f"{name}: {f}"


def test_waves_order_operators_data_temporal_kafka_app_cdc() -> None:
    w = {name: app["wave"] for name, app in apps().items()}
    assert w["namespaces"] < w["cnpg-operator"] == w["strimzi-operator"] < w["platform-dev"]
    assert w["platform-dev"] < w["temporal"] < w["kafka-platform"] < w["cashflow"] < w["kafka-cdc"]


def test_image_admission_comes_before_any_workload() -> None:
    """6.4 (ADR-040): Kyverno, then the image policies, then everything that runs a pod: no
    pod in our namespaces is ever admitted before the policies exist."""
    w = {name: app["wave"] for name, app in apps().items()}
    assert w["namespaces"] < w["kyverno"] < w["image-policy"]
    workloads = set(w) - {"namespaces", "kyverno", "image-policy"}
    assert all(w["image-policy"] < w[n] for n in workloads)
    assert apps()["image-policy"]["valueFiles"] == ["deploy/helm/image-policy/values-k3d.yaml"]


def test_release_names_match_the_helm_path() -> None:
    """Same release names as `make k3d-deps` / `k3d-install` (object names and in-cluster
    addresses such as temporal-frontend.temporal depend on them)."""
    names = {n: a.get("releaseName") for n, a in apps().items()}
    assert names["cnpg-operator"] == "cnpg"
    assert names["temporal"] == "temporal"
    assert names["platform-dev"] == "platform-dev"
    assert names["cashflow"] == "cashflow"
    assert names["strimzi-operator"] == "strimzi"
    assert names["kafka-platform"] == names["kafka-cdc"] == "kafka-platform"
    assert names["kyverno"] == "kyverno"
    assert names["image-policy"] == "image-policy"


def test_kafka_children_are_optional_and_split() -> None:
    a = apps()
    assert {n for n, app in a.items() if app.get("kafka")} == {
        "strimzi-operator",
        "kafka-platform",
        "kafka-cdc",
    }
    assert a["kafka-platform"]["values"]["cdc"]["enabled"] is False
    cdc = a["kafka-cdc"]["values"]
    assert cdc["cluster"]["enabled"] is False
    assert cdc["networkPolicy"]["enabled"] is False
    assert cdc["cdc"]["enabled"] is True
    assert load(ENV_K3D / "apps.yaml")["kafka"]["enabled"] is False  # RAM on k3d


def test_helm_test_pods_are_not_deployed_by_argo() -> None:
    assert apps()["cashflow"]["values"]["tests"]["enabled"] is False
    assert load(APP_CHART / "values.yaml")["tests"]["enabled"] is True  # `helm test` keeps them


def test_sync_policy_prunes_self_heals_and_retries() -> None:
    policy = load(APPS)["syncPolicy"]
    assert policy["automated"] == {"prune": True, "selfHeal": True}
    assert policy["retry"]["limit"] > 0
    assert "CreateNamespace=false" in policy["syncOptions"]
    assert "ServerSideApply=true" in policy["syncOptions"]


def test_only_stateless_apps_cascade_on_delete() -> None:
    """Deleting an Application must never delete a database or an operator's CRDs."""
    assert {n for n, a in apps().items() if a.get("finalizer")} == {"cashflow"}


def test_namespaces_from_git_match_the_project_and_are_never_pruned() -> None:
    project = set(load(APPS)["project"]["namespaces"])
    docs = [load(p) for p in sorted(NAMESPACES.glob("*.yaml"))]
    assert {d["metadata"]["name"] for d in docs} == project
    for d in docs:
        labels = d["metadata"]["labels"]
        assert labels["pod-security.kubernetes.io/enforce"] in {"restricted", "baseline"}
        assert "Prune=false" in d["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
    whitelist = load(APPS)["project"]["clusterResourceWhitelist"]
    named = {w["name"] for w in whitelist if w["kind"] == "Namespace"}
    assert named == project


def test_cluster_whitelist_is_named_never_a_bare_kind() -> None:
    for entry in load(APPS)["project"]["clusterResourceWhitelist"]:
        assert entry.get("name") not in (None, "", "*"), entry
