# ruff: noqa: T201  (a check: it prints)
"""Is the single server really the big setup, only smaller? Compares, without any cloud:

1. the images (by digest) with the big setup's values files;
2. the app's settings with the Helm chart's rendered ConfigMap, key by key;
3. the start commands of every backend process with the chart's;
4. Odoo's config file with the one the big setup's setup.sh writes.

    uv run --no-project --with pyyaml==6.0.3 python judge-server/ci/check_same.py
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import yaml  # type: ignore[import-untyped]

JS = Path(__file__).resolve().parents[1]
ROOT = JS.parent
sys.path[:0] = [str(JS / "host"), str(ROOT / "scripts")]
import aws_infra  # noqa: E402
import render  # noqa: E402

URL, ODOO = "https://app.example", "https://odoo.example"
# Only addresses may differ: the same thing under this server's name for it.
ADDRESSES = {"TEMPORAL_ADDRESS": "temporal:7233", "FORWARDED_ALLOW_IPS": render.DATA_NET}
OURS = {"DATABASE_URL", "REDIS_URL"}  # secrets on the big setup, not in its ConfigMap
bad: list[str] = []


def same(what: str, ours: object, theirs: object) -> None:
    if ours != theirs:
        bad.append(f"{what}\n    here: {ours}\n    big:  {theirs}")


def chart() -> list[dict]:
    arn = "arn:aws:elasticloadbalancing:eu-north-1:123456789012:targetgroup"
    sets = {
        "app.publicUrl": URL, "app.kmsKeyId": "KMS", "app.gmailPushAudience": f"{URL}/webhooks/gmail",
        "app.forwardedAllowIps": "10.0.0.0/16", "app.s3.region": "eu-north-1", "app.s3.bucket": "BUCKET",
        "app.platformMailer": "gmail", "app.connectorPrivateHosts": "odoo.odoo.svc.cluster.local",
        "app.extraEnv.AWS_REGION": "eu-north-1", "mcp.allowedOrigins[0]": URL,
        "eks.targetGroupBindings.web": f"{arn}/w/1", "eks.targetGroupBindings.mcp": f"{arn}/m/1",
    }  # fmt: skip
    cmd = [str(aws_infra.os_dir() / ("helm.exe" if sys.platform == "win32" else "helm")), "template", "cashflow",
           "deploy/helm/cashflow", "-n", "cashflow", "-f", "deploy/helm/cashflow/values-eks-demo.yaml",
           "-f", "deploy/argocd/envs/eks-demo/cashflow.yaml"]  # fmt: skip
    for k, v in sets.items():
        cmd += ["--set", f"{k}={v}"]
    out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False, timeout=120)
    if out.returncode:
        sys.exit(out.stderr)
    return [d for d in yaml.safe_load_all(out.stdout) if d]


def main() -> None:
    images = dict(x.split("=", 1) for x in (JS / "images.env").read_text(encoding="utf-8").splitlines()
                  if x and not x.startswith("#"))  # fmt: skip
    big = yaml.safe_load((ROOT / "deploy/argocd/envs/eks-demo/cashflow.yaml").read_text(encoding="utf-8"))["image"]
    same("backend image", images["BACKEND_DIGEST"], big["backend"]["digest"])
    same("embedding image", images["BACKEND_EMBED_DIGEST"], big["backendEmbed"]["digest"])
    same("web image", images["WEB_DIGEST"], big["web"]["digest"])
    # One commit made all three, so prompts, models.toml and limits (they are inside the images)
    # are the big setup's too; the CI proof builds exactly that commit.
    ci = (ROOT / ".github/workflows/judge-server-ci.yml").read_text(encoding="utf-8")
    built = re.search(r"RUNNING_VERSION: (\w+)", ci)[1]  # type: ignore[index]
    for part in big.values():
        same("the version CI builds and tests", built, part["tag"])
    odoo = yaml.safe_load((ROOT / "deploy/helm/odoo/values.yaml").read_text(encoding="utf-8"))
    same("Odoo image", images["ODOO_IMAGE"], odoo["image"])
    temporal = yaml.safe_load((ROOT / "deploy/helm/values/temporal-k3d.yaml").read_text(encoding="utf-8"))
    for key, part in (("TEMPORAL_IMAGE", temporal["server"]), ("TEMPORAL_TOOLS_IMAGE", temporal["admintools"])):
        same(key, images[key], f"{part['image']['repository']}:{part['image']['tag']}")
    shards = temporal["server"]["config"]["persistence"]["numHistoryShards"]
    config = (JS / "config/temporal.yaml.tmpl").read_text(encoding="utf-8")
    same("Temporal history shards", int(re.search(r"numHistoryShards: (\d+)", config)[1]), shards)  # type: ignore[index]

    docs = chart()
    theirs = next(d["data"] for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "cashflow-config")
    site = {"APP_HOST": "app.example", "REGION": "eu-north-1", "DOCUMENTS_BUCKET": "BUCKET", "KMS_KEY_ARN": "KMS"}
    secret = {"APP_ENV_JSON": "{}", "GMAIL_JSON": "{}", "APP_DB_PASSWORD": "x", "REDIS_PASSWORD": "y"}
    ours = render.app_settings(site, secret)
    for key in sorted(set(theirs) | set(ours)):
        if key in OURS:
            continue
        want = ADDRESSES.get(key, theirs.get(key))
        same(f"setting {key}", ours.get(key), want)

    services = yaml.safe_load((JS / "compose.yaml").read_text(encoding="utf-8"))["services"]
    for d in docs:
        if d["kind"] != "Deployment":
            continue
        name = d["metadata"]["name"].removeprefix("cashflow-")
        c = d["spec"]["template"]["spec"]["containers"][0]
        if name == "web":
            continue
        # The api's command is the image's own CMD (backend/Dockerfile).
        cmd = services[name].get("command") or json.loads(
            re.findall(r"^CMD (\[.*\])$", (ROOT / "backend/Dockerfile").read_text(encoding="utf-8"), re.M)[-1])  # fmt: skip
        same(f"command of {name}", cmd, c["command"])
        env = {e["name"]: e.get("value") for e in c["env"] if e["name"] != "PGSSLROOTCERT"}
        mine = {k: str(v) for k, v in services[name]["environment"].items()}
        same(f"own settings of {name}", mine, env)

    script = (ROOT / "deploy/helm/odoo/files/setup.sh").read_text(encoding="utf-8")
    keys = set(re.findall(r'echo "([a-z_]+) = ', script)) - {"db_sslmode"}
    conf = render.odoo_conf(["rimalcrest", "company2"], "m")
    same("Odoo's settings", set(re.findall(r"^([a-z_]+) = ", conf, re.M)), keys)
    for key in ("db_maxconn", "max_cron_threads"):
        value = odoo["server"][{"db_maxconn": "dbMaxconn", "max_cron_threads": "cronThreads"}[key]]
        same(f"Odoo {key}", re.search(rf"^{key} = (.*)$", conf, re.M)[1], str(value))  # type: ignore[index]

    if bad:
        print("DIFFERENT from the big setup:")
        print("\n".join(f"- {b}" for b in bad))
        sys.exit(1)
    print(f"the same as the big setup: 7 images, {len(ours) - len(OURS)} settings, every command, Odoo's config")


if __name__ == "__main__":
    main()
