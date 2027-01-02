# ruff: noqa: T201, S603, S607  (a command-line tool: it prints, and runs pinned tools)
"""The judge server, seen from GitHub Actions (.github/workflows/judge-server.yml).

Runs where short-lived AWS credentials exist (the reviewed environment `aws-apply`, main only).
It reuses scripts/aws_infra.py's helpers and changes nothing of the big setup, except in two
separately confirmed actions: `cutover` stops the big setup's background jobs, `rollback`
starts them again.

    python judge-server/js.py plan | up | down          Terraform (judge-server/infra)
    python judge-server/js.py deploy                    secrets + this folder -> the server
    python judge-server/js.py export rehearsal|live     read-only copy of the big setup's data
    python judge-server/js.py load rehearsal|live       the last export -> the server
    python judge-server/js.py stop-big | start-big      the big setup's background jobs
    python judge-server/js.py verb status|measure|...   any verb of the server's agent

Standard library only. Secrets go from Secrets Manager to Secrets Manager through private
temporary files; no value is ever printed.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "scripts"))

import aws_infra as infra  # noqa: E402

TF_DIR = HERE / "infra"
WORK = ROOT / "var" / "judge-server"
REGION = infra.REGION
CONTEXT = "cashflow-demo"
CLUSTER = "cashflow-demo"
NS = "cashflow"
BIG_JOBS = ("worker-workflows", "worker-agents", "events")
ODOO_DATABASES = "rimalcrest company2"
COPY_POD = "judge-server-copy"
CONFIRM = {
    "up": "yes-i-accept-charges",
    "down": "yes-destroy-the-judge-server",
    "stop-big": "yes-move-the-jobs",
    "start-big": "yes-move-the-jobs-back",
}
VERB_TIMEOUT_S = 80 * 60
AGENT_ANSWERS_S = 8 * 60


def now_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S")


def need(phrase_for: str, given: str | None) -> None:
    want = CONFIRM[phrase_for]
    if given != want:
        sys.exit(f"REFUSED: {phrase_for} needs confirm={want}")


# ------------------------------------------------------------------ Terraform
def tf(*args: str, timeout: int = 3600, capture: bool = False) -> str:
    done = infra.run([infra.tool("terraform"), *args], cwd=TF_DIR, timeout=timeout, capture=capture)
    return done.stdout or ""


def tf_init() -> None:
    account = infra.account_id()
    (TF_DIR / "backend.hcl").write_text(
        f'bucket       = "{infra.state_bucket(account)}"\n'
        'key          = "judge-server/terraform.tfstate"\n'
        f'region       = "{REGION}"\n'
        "use_lockfile = true\n"
        "encrypt      = true\n"
        f'kms_key_id   = "{infra.data_key_arn()}"\n',
        encoding="utf-8",
    )
    tf("init", "-input=false", "-no-color", "-reconfigure", "-lockfile=readonly",
       "-backend-config=backend.hcl", timeout=900, capture=True)  # fmt: skip


def tf_vars() -> list[str]:
    return ["-var", f"region={REGION}", "-var", f"origin_mode={os.environ.get('ORIGIN_MODE') or 'vpc'}"]


def hourly() -> list[tuple[str, float]]:
    """The server's fixed price per hour (the repository's price list, read 10-15 Dec 2026)."""
    gb_month = infra.price("ebs_gp3_gb_month")
    return [
        ("m7i-flex.large (2 vCPU, 8 GB)", infra.type_price("m7i-flex.large")),
        ("public IPv4", infra.price("public_ipv4_h")),
        ("40 GB disk", 40 * gb_month / infra.HOURS_PER_MONTH),
        ("1 secret", infra.price("secret_month") / infra.HOURS_PER_MONTH),
    ]


def print_cost() -> None:
    total = 0.0
    for name, usd in hourly():
        print(f"  {name:32} ${usd:.5f}/h")
        total += usd
    print(f"  {'together':32} ${total:.5f}/h = ${total * 24:.2f} a day")
    print("  + S3 and CloudFront: cents (CloudFront's first TB a month is free)")


def plan() -> None:
    print_cost()
    tf_init()
    tf("plan", "-input=false", "-no-color", "-lock-timeout=120s", *tf_vars(), timeout=1800)


def up(confirm: str | None) -> None:
    print_cost()
    need("up", confirm)
    tf_init()
    WORK.mkdir(parents=True, exist_ok=True)
    file = WORK / "judge-server.tfplan"
    tf("plan", "-input=false", "-no-color", "-lock-timeout=120s", f"-out={file}", *tf_vars(), timeout=1800)
    tf("apply", "-input=false", "-no-color", "-lock-timeout=120s", str(file))
    file.unlink()
    print(f"app:  {output('app_url')}\nodoo: {output('odoo_url')}")


def down(confirm: str | None) -> None:
    need("down", confirm)
    tf_init()
    tf("destroy", "-input=false", "-no-color", "-auto-approve", "-lock-timeout=120s", *tf_vars())


def output(name: str) -> Any:
    return json.loads(tf("output", "-json", "-no-color", name, capture=True))


# ------------------------------------------------------------------ S3 and the agent
def s3_put(bucket: str, key: str, data: bytes) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "x"
        path.touch(mode=0o600)
        path.write_bytes(data)
        infra.run([infra.aws_cli(), "s3", "cp", str(path), f"s3://{bucket}/{key}", "--only-show-errors",
                   "--region", REGION], timeout=900)  # fmt: skip


def s3_text(bucket: str, key: str) -> str | None:
    done = subprocess.run(
        [infra.aws_cli(), "s3", "cp", f"s3://{bucket}/{key}", "-", "--region", REGION],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    return done.stdout if done.returncode == 0 else None


def agent(bucket: str, verb: str, *args: str, **extra: str) -> tuple[int, str]:
    """One verb: write the job, show the log as it grows, return (exit code, log)."""
    job_id = f"{now_id()}-{verb}"
    s3_put(bucket, f"jobs/{job_id}.json", json.dumps({"id": job_id, "verb": verb, "args": list(args), **extra}).encode())
    print(f"--- {verb} {' '.join(args)} (job {job_id})", flush=True)
    shown, started = 0, time.monotonic()
    while True:
        result = s3_text(bucket, f"results/{job_id}.json")
        log = s3_text(bucket, f"logs/{job_id}.log") or ""
        print(log[shown:], end="", flush=True)
        shown = len(log)
        if result is not None:
            return int(json.loads(result)["exit"]), log
        waited = time.monotonic() - started
        if not shown and waited > AGENT_ANSWERS_S:
            return 124, "the agent did not answer"
        if waited > VERB_TIMEOUT_S:
            return 124, log
        time.sleep(8)


def verb(bucket: str, name: str, *args: str, **extra: str) -> str:
    code, log = agent(bucket, name, *args, **extra)
    if code != 0:
        sys.exit(f"{name} FAILED on the server (exit {code}); see its log above, or run `diagnose`")
    return log


def server_state(bucket: str) -> tuple[str, str]:
    """(what the server's databases hold: none | rehearsal | live | broken, what runs: all |
    no-jobs | none)."""
    lines = [x.split() for x in verb(bucket, "status").splitlines() if x.startswith("data: ")]
    return (lines[0][1], lines[0][3]) if lines else ("none", "none")


# ------------------------------------------------------------------ secrets + deploy
def read_secret(name: str) -> dict[str, str]:
    """A secret's keys; the values are masked in the workflow's log before anything else."""
    done = subprocess.run(
        [infra.aws_cli(), "secretsmanager", "get-secret-value", "--secret-id", name, "--region", REGION,
         "--query", "SecretString", "--output", "text"],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        return {}
    try:
        values = json.loads(done.stdout)
    except json.JSONDecodeError:
        return {}
    for value in values.values():
        for line in str(value).splitlines():
            if len(line) > 5:
                infra.mask(line)
    return dict(values)


def write_server_secret(name: str) -> None:
    """Everything the server needs in ONE secret: the big setup's app settings copied as they
    are, and database passwords of its own (kept on a second run)."""
    have = read_secret(name)
    source = {
        "APP_ENV_JSON": "app-env",
        "GMAIL_JSON": "gmail",
        "JWT_JSON": "jwt",
        "ODOO_ADMIN_JSON": "odoo-admin",
    }
    new: dict[str, str] = {}
    for key, short in source.items():
        values = read_secret(f"{infra.PROJECT}/demo/{short}")
        if values:
            new[key] = json.dumps(values)
        elif key in have:
            new[key] = have[key]  # the big setup is gone: keep what was copied
        else:
            sys.exit(f"secret {infra.PROJECT}/demo/{short} is missing and was never copied")
    for key in ("POSTGRES_PASSWORD", "APP_DB_PASSWORD", "MIGRATOR_DB_PASSWORD", "TEMPORAL_DB_PASSWORD",
                "ODOO_DB_PASSWORD", "REDIS_PASSWORD"):  # fmt: skip
        new[key] = have.get(key) or secrets.token_hex(24)
        infra.mask(new[key])
    new["ORIGIN_SECRET"] = str(output("origin_secret"))
    infra.mask(new["ORIGIN_SECRET"])
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "secret.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(new), encoding="utf-8")
        infra.run([infra.aws_cli(), "secretsmanager", "put-secret-value", "--secret-id", name,
                   "--secret-string", f"file://{path}", "--region", REGION, "--query", "Name"], timeout=60)  # fmt: skip
    print(f"secret {name}: {len(new)} values written (none shown)")


def bundle(site: dict[str, str]) -> bytes:
    """This folder as the server needs it, + site.env (addresses and names, no secret)."""
    lines = {
        "REGION": site["region"],
        "ECR_REGISTRY": site["ecr_registry"],
        "KMS_KEY_ARN": site["kms_key_arn"],
        "DOCUMENTS_BUCKET": site["documents_bucket"],
        "OPS_BUCKET": site["ops_bucket"],
        "SECRET_NAME": site["secret_name"],
        "APP_HOST": site["app_host"],
        "ODOO_HOST": site["odoo_host"],
        "ODOO_DATABASES": f'"{ODOO_DATABASES}"',
        "AWS_DEFAULT_REGION": site["region"],
    }
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:

        def add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))

        for name in ("compose.yaml", "images.env"):
            add(name, (HERE / name).read_bytes())
        for folder in ("config", "host", "copy"):
            for path in sorted((HERE / folder).iterdir()):
                if path.is_file():
                    add(f"{folder}/{path.name}", path.read_bytes())
        add("site.env", "".join(f"{k}={v}\n" for k, v in lines.items()).encode())
    return out.getvalue()


def deploy() -> None:
    site = output("site")
    write_server_secret(site["secret_name"])
    data = bundle(site)
    sha = hashlib.sha256(data).hexdigest()
    s3_put(site["ops_bucket"], f"bundles/{sha}.tgz", data)
    verb(site["ops_bucket"], "deploy", bundle=f"bundles/{sha}.tgz", sha256=sha)


# ------------------------------------------------------------------ the big setup (EKS)
def kubectl(*args: str, stdin: bytes | None = None, timeout: int = 300, check: bool = True) -> bytes:
    cmd = [str(infra.os_dir() / "kubectl"), "--context", CONTEXT, *args]
    done = subprocess.run(cmd, input=stdin, capture_output=True, timeout=timeout, check=False)
    if check and done.returncode != 0:
        sys.exit(f"kubectl {' '.join(args[:6])} failed: {done.stderr.decode(errors='replace')[-800:]}")
    return done.stdout


def big_exists() -> bool:
    return infra.cluster_exists(CLUSTER)


def big_jobs_running() -> int:
    pods = json.loads(kubectl("-n", NS, "get", "pods", "-o", "json"))["items"]
    names = {f"{NS}-{j}" for j in BIG_JOBS} | set(BIG_JOBS)
    return sum((p["metadata"].get("labels") or {}).get("app.kubernetes.io/component") in BIG_JOBS
               or p["metadata"]["name"].rsplit("-", 2)[0] in names for p in pods)  # fmt: skip


def stop_big(confirm: str | None) -> None:
    """The big setup's background jobs off. Its pages keep working. Argo CD's controller is
    paused first: it would start them again within seconds (self-heal)."""
    need("stop-big", confirm)
    kubectl("-n", "argocd", "scale", "statefulset/argocd-application-controller", "--replicas=0")
    kubectl("-n", "argocd", "rollout", "status", "statefulset/argocd-application-controller", "--timeout=180s")
    for job in BIG_JOBS:
        kubectl("-n", NS, "scale", f"deployment/cashflow-{job}", "--replicas=0")
    wait_big_jobs_gone()
    print("the big setup's background jobs are stopped (Argo CD is paused); its pages still work")


def wait_big_jobs_gone() -> None:
    deadline = time.monotonic() + 300
    while left := big_jobs_running():
        if time.monotonic() > deadline:
            sys.exit(f"STOP: {left} background pod(s) of the big setup still run")
        time.sleep(5)


def start_big(confirm: str | None) -> None:
    """Rollback: the small server's jobs off FIRST (proved), then the big setup's on again."""
    need("start-big", confirm)
    code, _ = agent(output("site")["ops_bucket"], "stop", "jobs")
    if code != 0:
        instance = output("instance_id")
        print("the small server did not confirm: stopping the whole machine, so nothing runs twice")
        infra.run([infra.aws_cli(), "ec2", "stop-instances", "--instance-ids", instance, "--region", REGION],
                  timeout=60, capture=True)  # fmt: skip
        infra.run([infra.aws_cli(), "ec2", "wait", "instance-stopped", "--instance-ids", instance,
                   "--region", REGION], timeout=900)  # fmt: skip
    for job in BIG_JOBS:
        kubectl("-n", NS, "scale", f"deployment/cashflow-{job}", "--replicas=1")
    kubectl("-n", "argocd", "scale", "statefulset/argocd-application-controller", "--replicas=1")
    for job in BIG_JOBS:
        kubectl("-n", NS, "rollout", "status", f"deployment/cashflow-{job}", "--timeout=600s", timeout=660)
    print("the big setup's background jobs run again; Argo CD is on again")


def rds_host() -> str:
    db = infra.aws("rds", "describe-db-instances", "--db-instance-identifier", "cashflow-demo-pg")
    return str(db["DBInstances"][0]["Endpoint"]["Address"])


def big_odoo_url() -> str:
    """The big setup's Odoo address (its distribution's comment: envs/demo/ingress.tf)."""
    items = infra.aws("cloudfront", "list-distributions")["DistributionList"].get("Items", [])
    for item in items:
        if item["Comment"].startswith("cashflow-demo: the demo ERP"):
            return f"https://{item['DomainName']}"
    sys.exit("the big setup's Odoo address was not found")


def copy_pod(host: str) -> dict[str, Any]:
    """The pod that reads RDS: the same image, user, rules and network label as the setup's own
    db-bootstrap Job (deploy/helm/eks-platform), so no policy needs to change for it."""
    values = (ROOT / "deploy/helm/eks-platform/values.yaml").read_text(encoding="utf-8")
    image = next(x.split("image:", 1)[1].strip() for x in values.splitlines() if "cloudnative-pg/postgresql" in x)
    passwords = {
        "MIGRATOR_PASSWORD": "MIGRATOR_PASSWORD",
        "TEMPORAL_PASSWORD": "TEMPORAL_PASSWORD",
        "ODOO_PASSWORD": "ODOO_PASSWORD",
    }
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": COPY_POD,
            "namespace": NS,
            "labels": {"app.kubernetes.io/name": COPY_POD, "cashflow.io/egress-postgres": "true"},
        },
        "spec": {
            "restartPolicy": "Never",
            "activeDeadlineSeconds": 3600,
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "securityContext": {
                "runAsNonRoot": True, "runAsUser": 26, "runAsGroup": 26, "fsGroup": 26,
                "seccompProfile": {"type": "RuntimeDefault"},
            },  # fmt: skip
            "containers": [
                {
                    "name": "copy",
                    "image": image,
                    "command": ["sleep", "3600"],
                    "env": [
                        {"name": "HOME", "value": "/tmp"},
                        {"name": "PGHOST", "value": host},
                        {"name": "PGSSLMODE", "value": "verify-full"},
                        {"name": "PGSSLROOTCERT", "value": "/etc/rds-ca/ca.pem"},
                        *[
                            {"name": k, "valueFrom": {"secretKeyRef": {"name": "cashflow-db-bootstrap", "key": v}}}
                            for k, v in passwords.items()
                        ],
                    ],
                    "resources": {
                        "requests": {"cpu": "50m", "memory": "64Mi"},
                        "limits": {"cpu": "500m", "memory": "256Mi"},
                    },
                    "securityContext": {
                        "allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "runAsNonRoot": True,
                        "privileged": False, "capabilities": {"drop": ["ALL"]},
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },  # fmt: skip
                    "volumeMounts": [
                        {"name": "tmp", "mountPath": "/tmp"},
                        {"name": "rds-ca", "mountPath": "/etc/rds-ca", "readOnly": True},
                    ],
                }
            ],
            "volumes": [
                {"name": "tmp", "emptyDir": {"sizeLimit": "2Gi"}},
                {"name": "rds-ca", "configMap": {"name": "rds-ca"}},
            ],
        },
    }


def export(mode: str) -> None:
    """Read-only. rehearsal: while the big setup runs as always. live: only with its
    background jobs stopped, so nothing changes behind the copy's back."""
    site = output("site")
    if mode == "live" and big_jobs_running():
        sys.exit("REFUSED: a live copy needs the big setup's background jobs stopped first")
    copy_id = now_id()
    WORK.mkdir(parents=True, exist_ok=True)
    folder = WORK / copy_id
    folder.mkdir(mode=0o700)
    kubectl("-n", NS, "delete", "pod", COPY_POD, "--ignore-not-found", "--wait=true")
    try:
        kubectl("apply", "-f", "-", stdin=json.dumps(copy_pod(rds_host())).encode())
        kubectl("-n", NS, "wait", "--for=condition=Ready", f"pod/{COPY_POD}", "--timeout=240s")
        for path in sorted((HERE / "copy").iterdir()):
            kubectl("-n", NS, "exec", "-i", COPY_POD, "--", "sh", "-c",
                    f"mkdir -p /tmp/copy && cat > /tmp/copy/{path.name}", stdin=path.read_bytes())  # fmt: skip
        temporal = "yes" if mode == "live" else "no"
        print(kubectl("-n", NS, "exec", COPY_POD, "--", "env", "OUT=/tmp/out", f"WITH_TEMPORAL={temporal}",
                      f"ODOO_DATABASES={ODOO_DATABASES}", "bash", "/tmp/copy/export.sh",
                      timeout=1800).decode(), end="")  # fmt: skip
        names = kubectl("-n", NS, "exec", COPY_POD, "--", "ls", "/tmp/out").decode().split()
        for name in names:
            (folder / name).write_bytes(
                kubectl("-n", NS, "exec", COPY_POD, "--", "cat", f"/tmp/out/{name}", timeout=900)
            )
    finally:
        kubectl("-n", NS, "delete", "pod", COPY_POD, "--ignore-not-found", "--wait=false", check=False)
    check_sums(folder)
    big_filestore(folder)
    (folder / "source.env").write_text(f"ODOO_URL={big_odoo_url()}\n", encoding="utf-8")
    infra.run([infra.aws_cli(), "s3", "cp", str(folder), f"s3://{site['ops_bucket']}/copies/{copy_id}/",
               "--recursive", "--only-show-errors", "--region", REGION], timeout=1800)  # fmt: skip
    # The uploaded documents, bank files and contracts: bucket to bucket.
    source = f"s3://cashflow-demo-documents-{infra.account_id()}/tenants/"
    target = f"s3://{site['documents_bucket']}/tenants/"
    copy_objects(source, target)
    (WORK / "last-copy").write_text(f"{mode} copies/{copy_id}", encoding="utf-8")


def check_sums(folder: Path) -> None:
    for line in (folder / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        want, name = line.split(maxsplit=1)
        got = hashlib.sha256((folder / name.lstrip("*")).read_bytes()).hexdigest()
        if got != want:
            sys.exit(f"STOP: {name} was damaged on the way out of the cluster")


def big_filestore(folder: Path) -> None:
    """Odoo's files and the SHA-256 of each, from the running Odoo. Hashed before and after
    the archive is made: if a file came or went in between, it is made again."""
    odoo = ("-n", "odoo", "exec", "deploy/odoo", "-c", "odoo", "--")
    hashes = (*odoo, "bash", "-c", (HERE / "copy/lib.sh").read_text(encoding="utf-8") + "\nhash_files /var/lib/odoo")
    for _ in range(3):
        before = kubectl(*hashes, timeout=600)
        data = kubectl(*odoo, "tar", "czf", "-", "-C", "/var/lib/odoo", "filestore", timeout=900)
        if before == kubectl(*hashes, timeout=600):
            (folder / "filestore.tgz").write_bytes(data)
            (folder / "filestore.sha256").write_bytes(before)
            print(f"Odoo's files: {len(before.splitlines())}")
            return
    sys.exit("STOP: Odoo's files kept changing during the copy; try again")


def copy_objects(source: str, target: str) -> None:
    """Every object from bucket to bucket, then both sides read back and compared by SHA-256."""
    infra.run([infra.aws_cli(), "s3", "sync", source, target, "--delete", "--exact-timestamps",
               "--only-show-errors", "--region", REGION], timeout=1800)  # fmt: skip
    a, b = object_hashes(source), object_hashes(target)
    if a != b:
        wrong = len({k for k in a.keys() | b.keys() if a.get(k) != b.get(k)})
        sys.exit(f"STOP: {wrong} document(s) differ between the two buckets")
    print(f"documents: PASS, {len(b)} files, every one the same by SHA-256")


def object_hashes(url: str) -> dict[str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        infra.run([infra.aws_cli(), "s3", "cp", url, tmp, "--recursive", "--only-show-errors",
                   "--region", REGION], timeout=1800)  # fmt: skip
        root = Path(tmp)
        return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.rglob("*") if p.is_file()}  # fmt: skip


def load(mode: str) -> None:
    made_for, where = (WORK / "last-copy").read_text(encoding="utf-8").split()
    if made_for != mode:
        sys.exit(f"REFUSED: the last copy was made for {made_for}, not {mode}")
    bucket = output("site")["ops_bucket"]
    verb(bucket, "restore", where, mode)
    verb(bucket, "start")
    verb(bucket, "measure")


def start_guarded(bucket: str) -> None:
    """`start` by hand: never against a big setup whose jobs run, when the data is live."""
    if server_state(bucket)[0] == "live" and big_exists() and big_jobs_running():
        sys.exit("REFUSED: the big setup's background jobs run; two servers would answer one mailbox")
    verb(bucket, "start")


def main() -> None:
    p = argparse.ArgumentParser(description="the judge server")
    p.add_argument("action", choices=["plan", "up", "down", "deploy", "export", "load", "stop-big",
                                      "start-big", "verb", "cost"])  # fmt: skip
    p.add_argument("args", nargs="*")
    p.add_argument("--confirm", default=os.environ.get("CONFIRM"))
    a = p.parse_args()
    if a.action == "cost":
        print_cost()
        return
    if a.action in ("plan", "up", "down"):
        {"plan": lambda _: plan(), "up": up, "down": down}[a.action](a.confirm)
        return
    tf_init()
    if a.action == "deploy":
        deploy()
    elif a.action in ("export", "load"):
        if a.args not in (["rehearsal"], ["live"]):
            sys.exit("rehearsal or live")
        (export if a.action == "export" else load)(a.args[0])
    elif a.action == "stop-big":
        data, running = server_state(output("site")["ops_bucket"])
        if data not in ("rehearsal", "live") or (data, running) == ("live", "all"):
            sys.exit(f"REFUSED: first a tested rehearsal copy (data: {data}, running: {running})")
        stop_big(a.confirm)
    elif a.action == "start-big":
        start_big(a.confirm)
    else:
        bucket = output("site")["ops_bucket"]
        if a.args[:1] == ["start"]:
            start_guarded(bucket)
        else:
            verb(bucket, *a.args)


if __name__ == "__main__":
    main()
