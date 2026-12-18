# ruff: noqa: T201, E501  (part of `make helm-check`: prints, runs the pinned tools)
"""6.6 (ADR-042) offline checks of the EKS demo environment, called by `make helm-check`
(scripts/k3d.py check) after scripts/argocd.py check rendered every eks-demo child the way Argo
CD will (the apps chart with deploy/argocd/envs/eks-demo/tests/: Terraform's gitops_values
shape and a release's digests, documentation values only).

1. The add-on charts we pin (AWS Load Balancer Controller 3.7.0, External Secrets 2.15.0): their
   CRDs become local JSON schemas; their images are pinned by digest; External Secrets' pods are
   PSA `restricted`.
2. Every eks-demo child validates against Kubernetes 1.37.2 + those CRDs (strict).
3. The app as deployed on EKS: no static AWS key anywhere, our images from the ECR registry by
   digest, both TargetGroupBindings, no Ingress, no Kafka, TLS to RDS (PGSSLROOTCERT on every
   process that opens the database), the Pod Identity road on every backend pod, the seed Job.
4. The secrets the app and Temporal name are exactly the ones External Secrets builds; the
   connection strings verify TLS (ssl=verify-full, rediss://).
5. Temporal on RDS with TLS and host verification against the mounted RDS CA.
6. The image allowlist of eks-demo is complete and minimal (as image_policy_check for k3d).
7. Facts that must agree: AS_OF_DATE = corpus/CORPUS.json; the committed KMS public key (when
   present) = the eks-demo policy's key; the RDS CA bundle parses and is in date.
8. (6.6 amendment) Real systems, no fakes: the in-cluster Odoo 19 is the laptop's image by
   digest, bound to the ALB's odoo target group, restricted, its filestore on gp3, its company
   = corpus/master_data.json's; the app's seed connects the REAL Odoo (no fake:// anywhere),
   the ERP road reaches only the odoo namespace; the Gmail push audience is this session's
   webhook URL; Terraform outputs Odoo's own CloudFront URL into gitops_values.
"""

from __future__ import annotations

import datetime as dt
import json
import ssl
import sys
import tempfile
from pathlib import Path
from typing import Any

import argocd
import image_policy_check
import k3d

ROOT = Path(__file__).resolve().parents[1]
ENV = "eks-demo"
ENV_DIR = ROOT / "deploy/argocd/envs" / ENV
PLATFORM_CHART = ROOT / "deploy/helm/eks-platform"
POLICY_EKS = k3d.POLICY_CHART / "values-eks-demo.yaml"
KMS_PUB = ROOT / "deploy/signing/cosign-kms.pub"
CORPUS_META = ROOT / "corpus/CORPUS.json"
MASTER = ROOT / "corpus/master_data.json"
COMPOSE = ROOT / "deploy/compose/docker-compose.yml"
ODOO_CHART = ROOT / "deploy/helm/odoo"
DEMO_TF = ROOT / "infra/aws/envs/demo"
# Our backend processes that open the database (they must verify RDS's certificate).
DB_USERS = {
    "cashflow-api", "cashflow-mcp", "cashflow-worker-workflows", "cashflow-worker-agents",
    "cashflow-events", "cashflow-migrations", "cashflow-seed",
}  # fmt: skip
# The Secrets the app and Temporal charts reference on EKS -> who builds them.
EXPECTED_SECRETS = {
    ("cashflow", "cashflow-app-env"), ("cashflow", "cashflow-app-conn"),
    ("cashflow", "cashflow-migrator"), ("cashflow", "cashflow-jwt"), ("cashflow", "cashflow-demo"),
    ("cashflow", "cashflow-db-bootstrap"), ("temporal", "temporal-db"),
    # 6.6 amendment: the seed Job's Odoo keys and Salesforce login; Odoo's own two.
    ("cashflow", "cashflow-odoo"), ("cashflow", "cashflow-salesforce"),
    ("odoo", "odoo-db"), ("odoo", "odoo-admin"),
}  # fmt: skip
STATIC_KEY_MARKERS = ("S3_ACCESS_KEY", "S3_SECRET_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "LOCAL_MASTER_KEY")


def _yaml() -> Any:
    import yaml

    return yaml


def docs(rendered: str) -> list[dict[str, Any]]:
    return [d for d in _yaml().safe_load_all(rendered) if isinstance(d, dict) and "kind" in d]


def infra() -> dict[str, Any]:
    data: dict[str, Any] = _yaml().safe_load((ENV_DIR / "tests/infra.yaml").read_text(encoding="utf-8"))
    return dict(data["infra"])


def with_crds(chart: Path, release: str, namespace: str, values: list[Path], sets: list[str]) -> str:
    cmd = [k3d.tool("helm"), "template", release, str(chart), "--namespace", namespace,
           "--kube-version", "1.37.2", "--include-crds"]  # fmt: skip
    for v in values:
        cmd += ["-f", str(v)]
    for s in sets:
        cmd += ["--set", s]
    return k3d.run(cmd, capture=True, timeout=180, echo=False).stdout


# ------------------------------------------------------------------ 1. add-on charts
def check_addons() -> None:
    problems: list[str] = []
    inf = infra()
    for key, release, ns, values, sets in (
        ("aws-load-balancer-controller", "aws-load-balancer-controller", "kube-system",
         ROOT / "deploy/helm/values/aws-load-balancer-controller-eks.yaml",
         [f"clusterName={inf['clusterName']}", f"region={inf['region']}", f"vpcId={inf['vpcId']}"]),
        ("external-secrets", "external-secrets", "external-secrets",
         ROOT / "deploy/helm/values/external-secrets-eks.yaml", []),
    ):  # fmt: skip
        rendered = with_crds(k3d.upstream_chart(key), release, ns, [values], sets)
        count = k3d.write_crd_schemas(rendered)
        images = image_policy_check.images_of(rendered)
        problems += [f"{key}: image not pinned by digest: {i}" for i in sorted(images) if "@sha256:" not in i]
        if key == "external-secrets":
            problems += [f"{key}: {v}" for v in argocd.restricted_violations(rendered)]
            sa = [d["metadata"]["name"] for d in docs(rendered) if d["kind"] == "ServiceAccount"]
            if "external-secrets" not in sa:
                problems.append(f"{key}: no ServiceAccount external-secrets (the Pod Identity association's name), got {sa}")
        else:
            kinds = {d["kind"] for d in docs(rendered)}
            if "IngressClass" in kinds or "IngressClassParams" in kinds:
                problems.append(f"{key}: renders an IngressClass: this cluster's entrance is Terraform's ALB")
            sa = [d["metadata"]["name"] for d in docs(rendered) if d["kind"] == "ServiceAccount"]
            if sa != ["aws-load-balancer-controller"]:
                problems.append(f"{key}: ServiceAccounts {sa}, want [aws-load-balancer-controller] (the Pod Identity association)")
        print(f"[{key}] {count} CRD schemas written, {len(images)} images by digest")
    if problems:
        sys.exit("EKS add-on check failed:\n  " + "\n  ".join(problems))


# ------------------------------------------------------------------ 3. the app
def env_of(container: dict[str, Any]) -> dict[str, Any]:
    return {e["name"]: e for e in container.get("env") or []}


def check_app(rendered: str, inf: dict[str, Any]) -> None:
    problems: list[str] = []
    ds = docs(rendered)
    text = rendered
    problems += [f"a static credential setting appears: {m}" for m in STATIC_KEY_MARKERS if m in text]
    prefix = f"{inf['ecrRegistry']}/cashflow-"
    for image in sorted(image_policy_check.images_of(rendered)):
        if not image.startswith(prefix) or "@sha256:" not in image:
            problems.append(f"image {image}: not ours from ECR by digest")
    tgbs = {d["spec"]["targetGroupARN"]: d["spec"]["serviceRef"]["name"] for d in ds if d["kind"] == "TargetGroupBinding"}
    if tgbs != {inf["targetGroups"]["web"]: "cashflow-web", inf["targetGroups"]["mcp"]: "cashflow-mcp"}:
        problems.append(f"TargetGroupBindings {tgbs}: want web -> cashflow-web, mcp -> cashflow-mcp")
    kinds = {d["kind"] for d in ds}
    if "Ingress" in kinds or "HTTPRoute" in kinds:
        problems.append("an Ingress / HTTPRoute is rendered: on EKS the entrance is the ALB")
    config = next(d for d in ds if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "cashflow-config")["data"]
    if config.get("EVENTS_BACKEND") != "postgres" or any(k.startswith("KAFKA") for k in config):
        problems.append("Kafka settings on EKS: EVENTS_BACKEND must be postgres, no KAFKA_* (ADR-042)")
    if any(d["kind"] == "Deployment" and d["metadata"]["name"].startswith("cashflow-events-") for d in ds):
        problems.append("Kafka consumer Deployments rendered on EKS")
    if config.get("APP_ENV") != "prod" or config.get("PUBLIC_WEB_URL") != inf["appUrl"] or config.get("KMS_KEY_ID") != inf["kmsKeyArn"]:
        problems.append("APP_ENV / PUBLIC_WEB_URL / KMS_KEY_ID are not prod / the CloudFront URL / the data key")
    if config.get("MCP_AUTH_ISSUER") != inf["appUrl"] or not str(config.get("MCP_RESOURCE_URL", "")).startswith(inf["appUrl"]):
        problems.append("the MCP issuer / resource are not on the public URL")
    for d in ds:
        if d["kind"] not in ("Deployment", "Job"):
            continue
        name = d["metadata"]["name"]
        spec = d["spec"]["template"]["spec"]
        labels = d["spec"]["template"]["metadata"].get("labels") or {}
        containers = (spec.get("initContainers") or []) + spec["containers"]
        if name in DB_USERS:
            main = spec["containers"][0]
            if "PGSSLROOTCERT" not in env_of(main):
                problems.append(f"{name}: no PGSSLROOTCERT (TLS verify-full to RDS)")
            if name not in ("cashflow-migrations",) and labels.get("cashflow.io/egress-aws") != "true":
                problems.append(f"{name}: no Pod Identity road (cashflow.io/egress-aws)")
        for c in containers:
            for ef in c.get("envFrom") or []:
                ref = (ef.get("secretRef") or {}).get("name")
                if ref and ("cashflow", ref) not in EXPECTED_SECRETS:
                    problems.append(f"{name}/{c['name']}: envFrom Secret {ref} is not built by External Secrets")
    seed = next((d for d in ds if d["kind"] == "Job" and d["metadata"]["name"] == "cashflow-seed"), None)
    if seed is None or seed["metadata"]["annotations"].get("helm.sh/hook") != "post-install,post-upgrade":
        problems.append("the seed Job is missing or not a post-install/post-upgrade hook (Argo CD PostSync)")
    else:
        e = env_of(seed["spec"]["template"]["spec"]["containers"][0])
        if e.get("APP_ENV", {}).get("value") != "test" or e.get("LLM_MODE", {}).get("value") != "replay":
            problems.append("the seed Job must run APP_ENV=test + LLM_MODE=replay (no model call)")
        if "secretKeyRef" not in (e.get("DEMO_PASSWORD") or {}).get("valueFrom", {}):
            problems.append("the seed Job's DEMO_PASSWORD must come from a Secret")
        main = seed["spec"]["template"]["spec"]["containers"][0]
        if main["command"] != ["python", "-m", "cashflow.demo.cloud_seed"]:
            problems.append("the seed Job must run cashflow.demo.cloud_seed (real systems on EKS, no fakes)")
        if not str(e.get("ODOO_URL", {}).get("value", "")).startswith("http://odoo.odoo.svc"):
            problems.append("the seed Job's ODOO_URL must be the in-cluster Odoo (odoo.odoo.svc)")
    pvc = [d for d in ds if d["kind"] == "PersistentVolumeClaim"]
    if not pvc or pvc[0]["spec"].get("storageClassName") != "gp3":
        problems.append("the embedding model's PVC must use the gp3 StorageClass (eks-platform)")
    if "fake://" in text:
        problems.append("a fake:// connector appears in the EKS app (prod refuses fakes; ADR-042 amendment)")
    if config.get("GMAIL_PUSH_AUDIENCE") != f"{inf['appUrl']}/webhooks/gmail":
        problems.append("GMAIL_PUSH_AUDIENCE must be this session's <appUrl>/webhooks/gmail")
    # 6.6d: platform e-mails through the connected Gmail sender, unless an SES sender is set.
    want_mailer = "ses" if inf.get("sesSender") else "gmail"
    if config.get("PLATFORM_MAILER") != want_mailer:
        problems.append(f"PLATFORM_MAILER must be {want_mailer} on EKS (sesSender {'set' if inf.get('sesSender') else 'empty'})")
    policies = {d["metadata"]["name"]: d for d in ds if d["kind"] == "NetworkPolicy"}
    erp = policies.get("cashflow-egress-erp")
    erp_to = (erp or {}).get("spec", {}).get("egress", [{}])[0].get("to") or []
    if not erp_to or any(
        (peer.get("namespaceSelector") or {}).get("matchLabels") != {"kubernetes.io/metadata.name": "odoo"}
        for peer in erp_to
    ):
        problems.append("the ERP road (cashflow.io/egress-erp) must reach the odoo namespace only")
    aws = policies.get("cashflow-egress-aws")
    if not aws or aws["spec"]["egress"][0]["to"][0]["ipBlock"]["cidr"] != "169.254.170.23/32":
        problems.append("no egress road to the EKS Pod Identity agent (169.254.170.23/32:80)")
    problems += [f"restricted: {v}" for v in argocd.restricted_violations(rendered)]
    if problems:
        sys.exit("EKS app check failed:\n  " + "\n  ".join(problems))
    print(f"[cashflow eks-demo] no static keys, {len(image_policy_check.images_of(rendered))} ECR images by digest, "
          "2 TargetGroupBindings, no Ingress, no Kafka, TLS to RDS, Pod Identity road, the real-systems seed Job")  # fmt: skip


# ------------------------------------------------------------------ 8. Odoo (6.6 amendment)
def check_odoo(rendered: str, inf: dict[str, Any]) -> None:
    problems: list[str] = []
    ds = docs(rendered)
    deploy = next((d for d in ds if d["kind"] == "Deployment" and d["metadata"]["name"] == "odoo"), None)
    if deploy is None:
        sys.exit("Odoo check failed: no Deployment odoo in the eks-demo odoo app")
    spec = deploy["spec"]["template"]["spec"]
    images = {c["image"] for c in spec["containers"] + spec.get("initContainers", [])}
    compose_tag = next(
        line.split("image:", 1)[1].strip() for line in COMPOSE.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("image: odoo:")
    )  # fmt: skip
    if len(images) != 1 or not next(iter(images)).startswith(f"{compose_tag}@sha256:"):
        problems.append(f"Odoo images {sorted(images)}: want the compose erp profile's {compose_tag} by digest")
    allowed = set(_yaml().safe_load(POLICY_EKS.read_text(encoding="utf-8"))["thirdParty"])
    problems += [f"Odoo image {i} is not on the eks-demo allowlist" for i in sorted(images - allowed)]
    tgb = [d for d in ds if d["kind"] == "TargetGroupBinding"]
    if [d["spec"]["targetGroupARN"] for d in tgb] != [inf["targetGroups"]["odoo"]]:
        problems.append("Odoo's TargetGroupBinding must name the ALB's odoo target group")
    pvc = [d for d in ds if d["kind"] == "PersistentVolumeClaim"]
    if not pvc or pvc[0]["spec"].get("storageClassName") != "gp3":
        problems.append("Odoo's filestore must be a gp3 PVC (deleted by `down`)")
    setup = next(c for c in spec["initContainers"] if c["name"] == "setup")
    env = {e["name"]: e for e in setup.get("env") or []}
    tenant = json.loads(MASTER.read_text(encoding="utf-8"))["tenant"]
    if env.get("TENANT_NAME", {}).get("value") != tenant["name"] or env.get("TENANT_TRN", {}).get("value") != tenant["trn"]:
        problems.append("Odoo's company (chart values tenant) != corpus/master_data.json's tenant")
    if env.get("ODOO_BASE_URL", {}).get("value") != inf["odooUrl"]:
        problems.append("Odoo's web.base.url must be this session's Odoo CloudFront URL")
    for name in ("ODOO_ADMIN_PASSWORD", "ODOO_MASTER_PASSWORD", "ODOO_CONNECTOR_KEY", "ODOO_SEED_KEY"):
        if (env.get(name) or {}).get("valueFrom", {}).get("secretKeyRef", {}).get("name") != "odoo-admin":
            problems.append(f"Odoo's {name} must come from the Secret odoo-admin (External Secrets)")
    for c in spec["containers"] + spec["initContainers"]:
        for ef in c.get("envFrom") or []:
            ref = (ef.get("secretRef") or {}).get("name")
            if ref and ("odoo", ref) not in EXPECTED_SECRETS:
                problems.append(f"odoo/{c['name']}: envFrom Secret {ref} is not built by External Secrets")
        if {"name": "PGSSLMODE", "value": "verify-full"} not in (c.get("env") or []):
            problems.append(f"odoo/{c['name']}: no PGSSLMODE=verify-full (TLS to RDS)")
    setup_sh = next(d for d in ds if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "odoo-setup")["data"]["setup.sh"]
    for needle in ("list_db = False", "db_sslmode = verify-full", "proxy_mode = True", "ODOO_KEYS_MODE=preset"):
        if needle not in setup_sh:
            problems.append(f"Odoo's set-up lacks {needle!r}")
    problems += [f"restricted: {v}" for v in argocd.restricted_violations(rendered)]
    outputs = (DEMO_TF / "outputs.tf").read_text(encoding="utf-8")
    ingress = (DEMO_TF / "ingress.tf").read_text(encoding="utf-8")
    for needle, where in (('output "odoo_url"', outputs), ("odooUrl ", outputs),
                          ('resource "aws_cloudfront_distribution" "odoo"', ingress),
                          ('resource "aws_lb_listener_rule" "odoo"', ingress)):  # fmt: skip
        if needle not in where:
            problems.append(f"Terraform lacks {needle!r} (Odoo's own CloudFront distribution and its output)")
    if problems:
        sys.exit("EKS Odoo check failed:\n  " + "\n  ".join(problems))
    print("[odoo eks-demo] the laptop's Odoo 19 by digest, ALB odoo target group, gp3 filestore, restricted, "
          "TLS to RDS, keys from External Secrets, its own CloudFront URL")  # fmt: skip


# ------------------------------------------------------------------ 4. secrets
def check_platform(rendered: str) -> None:
    problems: list[str] = []
    ds = docs(rendered)
    built = {(d["metadata"]["namespace"], d["spec"]["target"]["name"]) for d in ds if d["kind"] == "ExternalSecret"}
    if built != EXPECTED_SECRETS:
        problems.append(f"ExternalSecrets build {sorted(built)}, the charts need {sorted(EXPECTED_SECRETS)}")
    conn = next(d for d in ds if d["kind"] == "ExternalSecret" and d["metadata"]["name"] == "cashflow-app-conn")
    tpl = conn["spec"]["target"]["template"]["data"]
    if not tpl["DATABASE_URL"].endswith("?ssl=verify-full") or not tpl["REDIS_URL"].startswith("rediss://"):
        problems.append("cashflow-app-conn: DATABASE_URL must verify TLS (ssl=verify-full), REDIS_URL must be rediss://")
    if "{{ .password }}" not in tpl["DATABASE_URL"]:
        problems.append("cashflow-app-conn: the ESO template was rendered by Helm (escape it)")
    store = next(d for d in ds if d["kind"] == "ClusterSecretStore")
    if "auth" in store["spec"]["provider"]["aws"]:
        problems.append("the ClusterSecretStore must not carry an auth block (EKS Pod Identity, no keys)")
    job = next(d for d in ds if d["kind"] == "Job" and d["metadata"]["name"] == "cashflow-db-bootstrap")
    if job["metadata"]["annotations"].get("argocd.argoproj.io/hook") != "PostSync":
        problems.append("the DB bootstrap Job must be an Argo CD PostSync hook")
    problems += [f"restricted: {v}" for v in argocd.restricted_violations(rendered)]
    sql = next(d for d in ds if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "cashflow-db-bootstrap")["data"]
    for needle in ("NOBYPASSRLS", "CREATE EXTENSION IF NOT EXISTS vector", "PGSSLMODE=verify-full"):
        if needle not in "\n".join(sql.values()):
            problems.append(f"the DB bootstrap lacks {needle!r}")
    if problems:
        sys.exit("eks-platform check failed:\n  " + "\n  ".join(problems))
    print(f"[eks-platform] {len(built)} Secrets built by External Secrets (Pod Identity store), TLS-verified URLs, "
          "restricted DB bootstrap (PostSync)")  # fmt: skip


# ------------------------------------------------------------------ 5. Temporal on RDS
def check_temporal(rendered: str, inf: dict[str, Any]) -> None:
    ds = docs(rendered)
    cm = next(d for d in ds if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-config"))
    conf = cm["data"]["config_template.yaml"]
    problems = []
    for needle in (f"{inf['dbHost']}:5432", "caFile: /etc/rds-ca/ca.pem", "enableHostVerification: true"):
        if needle not in conf:
            problems.append(f"Temporal's config lacks {needle!r}")
    for d in ds:
        if d["kind"] in ("Deployment", "Job"):
            vols = [v.get("configMap", {}).get("name") for v in d["spec"]["template"]["spec"].get("volumes") or []]
            if "rds-ca" not in vols:
                problems.append(f"{d['kind']}/{d['metadata']['name']}: the RDS CA is not mounted")
    if problems:
        sys.exit("Temporal on RDS check failed:\n  " + "\n  ".join(problems))
    print("[temporal eks-demo] RDS with TLS + host verification, the RDS CA mounted in every pod and job")


# ------------------------------------------------------------------ 6. allowlist
def check_allowlist(children: dict[str, str], inf: dict[str, Any]) -> None:
    values = _yaml().safe_load(POLICY_EKS.read_text(encoding="utf-8"))
    allowed = set(values["thirdParty"])
    prefix = f"{inf['ecrRegistry']}/cashflow-"
    namespaces = set(values["namespaces"])
    used: set[str] = set()
    problems = []
    for name, rendered in children.items():
        for d in docs(rendered):
            ns = d.get("metadata", {}).get("namespace") or ("temporal" if name == "temporal" else "cashflow" if name in ("cashflow", "eks-platform") else name)
            if ns not in namespaces:
                continue
            for image in image_policy_check.images_of(_yaml().safe_dump(d)):
                if image in allowed:
                    used.add(image)
                elif not image.startswith(prefix):
                    problems.append(f"{name}: {image} is neither ours nor allowlisted for eks-demo")
    problems += [f"thirdParty entry of values-eks-demo.yaml used by nothing: {s}" for s in sorted(allowed - used)]
    if problems:
        sys.exit("eks-demo image allowlist check failed:\n  " + "\n  ".join(problems))
    print(f"[image-policy eks-demo] every image in cashflow / temporal is ours or one of {len(used)} allowlisted digests, none stale")


# ------------------------------------------------------------------ 7. facts
def check_facts(app_values: dict[str, Any]) -> None:
    problems = []
    as_of = json.loads(CORPUS_META.read_text(encoding="utf-8"))["as_of_date"]
    if str(app_values["app"]["extraEnv"].get("AS_OF_DATE")) != as_of:
        problems.append(f"values-eks-demo.yaml AS_OF_DATE != corpus/CORPUS.json as_of_date ({as_of})")
    key = str(_yaml().safe_load(POLICY_EKS.read_text(encoding="utf-8"))["signing"].get("publicKey") or "").strip()
    if KMS_PUB.exists():
        if KMS_PUB.read_text(encoding="utf-8").strip() != key:
            problems.append("deploy/signing/cosign-kms.pub != image-policy values-eks-demo.yaml signing.publicKey")
    elif key:
        problems.append("values-eks-demo.yaml has a signing key but deploy/signing/cosign-kms.pub is missing")
    for pem in sorted((PLATFORM_CHART / "files").glob("rds-ca-*.pem")):
        blocks = pem.read_text(encoding="ascii").split("-----END CERTIFICATE-----")
        certs = [b + "-----END CERTIFICATE-----\n" for b in blocks if "BEGIN CERTIFICATE" in b]
        if not certs:
            problems.append(f"{pem.name}: no certificate")
        for i, cert in enumerate(certs):
            with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False, encoding="ascii") as fh:
                fh.write(cert.strip() + "\n")
            try:
                decoded = ssl._ssl._test_decode_cert(fh.name)  # type: ignore[attr-defined]  # stdlib, no extra package
            finally:
                Path(fh.name).unlink()
            not_after = dt.datetime.strptime(decoded["notAfter"], "%b %d %H:%M:%S %Y %Z")
            if not_after < dt.datetime(2027, 6, 1):
                problems.append(f"{pem.name} certificate {i}: expires {not_after:%Y-%m-%d}")
    if problems:
        sys.exit("EKS facts check failed:\n  " + "\n  ".join(problems))
    print("[eks-demo facts] AS_OF_DATE = the corpus, the KMS public key consistent, the RDS CA bundle parses and is in date")


def check() -> None:
    check_addons()
    children = argocd.LAST_RENDERS.get((ENV, False))
    if not children:
        sys.exit("eks check: scripts/argocd.py check must run first (it renders the eks-demo children)")
    for name, rendered in sorted(children.items()):
        k3d.kubeconform(rendered, f"eks-demo {name}", skip="CustomResourceDefinition")
    inf = infra()
    check_app(children["cashflow"], inf)
    check_platform(children["eks-platform"])
    check_temporal(children["temporal"], inf)
    check_odoo(children["odoo"], inf)
    check_allowlist(children, inf)
    check_facts(_yaml().safe_load((k3d.CHART / "values-eks-demo.yaml").read_text(encoding="utf-8")))
    if set(argocd.LAST_RENDERS.get((ENV, True), {})) != set(children):
        sys.exit("eks-demo with kafka.enabled=true deploys other children: Kafka must never run on EKS (ADR-042)")
    print("eks check: add-ons, the app, secrets, Temporal, the allowlist and the facts all pass")
