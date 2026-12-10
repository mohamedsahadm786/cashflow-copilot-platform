# ruff: noqa: T201, S603  (a command-line tool: it prints and runs terraform / the AWS CLI)
"""Terraform for AWS me-central-1 (6.5, ADR-041): checks, cost estimates, guarded sessions.

    make tf-check        offline: fmt, init (no backend) + validate, tflint, trivy, cloud-init
    make aws-cost        the expected costs (bootstrap / demo / judge), nothing called
    make aws-bootstrap CONFIRM=yes-i-accept-charges   once per account (local state -> S3)
    make aws-demo-up   CONFIRM=yes-i-accept-charges [HOURS=6]
    make aws-demo-down   destroy the session (asks; CONFIRM=yes-destroy skips the question)
    make aws-cost-check  read-only: anything still billable after a destroy?
    make aws-judge-up  CONFIRM=yes-i-accept-charges / aws-judge-down

Nothing here runs `apply` without the exact CONFIRM phrase, and every apply is of a saved plan
the script printed first. Every external call is bounded (timeout) and a failure prints its
cause. The AWS CLI (v2) uses whatever short-lived credentials the shell has (`aws login` or
IAM Identity Center); the script never reads or stores a credential.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra" / "aws"
ROOTS = {
    "bootstrap": INFRA / "bootstrap",
    "demo": INFRA / "envs" / "demo",
    "judge": INFRA / "envs" / "judge",
}
REGION = "me-central-1"
PROJECT = "cashflow"
CONFIRM_APPLY = "yes-i-accept-charges"
CONFIRM_DESTROY = "yes-destroy"
TF_TIMEOUT_S = 60 * 60  # EKS create / destroy take ~15-20 min each; RDS ~10
AWS_TIMEOUT_S = 90
JUDGE_END = date(2027, 5, 6)

# ------------------------------------------------------------------ prices
# me-central-1, USD, AWS Price List API on 10 Dec 2026 (EBS gp3 / snapshots: the EC2 offer
# file of 9 Dec 2026). Change them only with a new reading and its date.
PRICES: dict[str, float] = {
    "eks_cluster_h": 0.10,
    "t4g_medium_h": 0.0408,
    "t4g_large_h": 0.0816,
    "nat_h": 0.0528,
    "nat_gb": 0.0528,
    "public_ipv4_h": 0.005,
    "alb_h": 0.028224,
    "alb_lcu_h": 0.00896,
    "rds_t4g_micro_h": 0.019,
    "rds_t4g_small_h": 0.038,
    "rds_gp3_gb_month": 0.14,
    "cache_t3_micro_h": 0.01584,
    "ebs_gp3_gb_month": 0.0968,
    "ebs_snapshot_gb_month": 0.055,
    "s3_gb_month": 0.025,
    "kms_key_month": 1.00,
    "secret_month": 0.40,
    "ecr_gb_month": 0.10,
    "route53_zone_month": 0.50,
    "cw_logs_ingest_gb": 0.63,
}
HOURS_PER_MONTH = 730.0


@dataclass(frozen=True)
class Line:
    item: str
    usd_per_hour: float


def demo_hourly(nodes: int = 2, secrets: int = 8, db_gb: int = 20, node_gb: int = 30) -> list[Line]:
    """The demo env as built in 6.5 (fixed hourly part). 6.6 adds an ALB (see demo_extras)."""
    p = PRICES
    return [
        Line("EKS control plane", p["eks_cluster_h"]),
        Line(f"{nodes} x t4g.medium system nodes", nodes * p["t4g_medium_h"]),
        Line(
            f"{nodes} x {node_gb} GB gp3 node volumes",
            nodes * node_gb * p["ebs_gp3_gb_month"] / HOURS_PER_MONTH,
        ),
        Line("NAT gateway (one, both AZs)", p["nat_h"]),
        Line("public IPv4 (the NAT's Elastic IP)", p["public_ipv4_h"]),
        Line("RDS db.t4g.micro single-AZ", p["rds_t4g_micro_h"]),
        Line(f"RDS {db_gb} GB gp3", db_gb * p["rds_gp3_gb_month"] / HOURS_PER_MONTH),
        Line("ElastiCache cache.t3.micro (Valkey)", p["cache_t3_micro_h"]),
        Line(f"{secrets} Secrets Manager secrets", secrets * p["secret_month"] / HOURS_PER_MONTH),
    ]


def demo_extras() -> list[Line]:
    """Usage-based or added later: shown separately so the fixed rate stays honest."""
    p = PRICES
    return [
        Line(
            "6.6: ALB (1 LCU) + its 2 public IPv4",
            p["alb_h"] + p["alb_lcu_h"] + 2 * p["public_ipv4_h"],
        ),
        Line("Karpenter: one t4g.large while it runs", p["t4g_large_h"]),
    ]


def session_cost(
    hours: float, nat_gb: float = 2.0, log_gb: float = 0.2, with_66: bool = True
) -> float:
    fixed = sum(line.usd_per_hour for line in demo_hourly()) * hours
    extras = sum(line.usd_per_hour for line in demo_extras()[:1]) * hours if with_66 else 0.0
    usage = nat_gb * PRICES["nat_gb"] + log_gb * PRICES["cw_logs_ingest_gb"]
    return fixed + extras + usage


def bootstrap_monthly(ecr_gb: float = 4.0, with_zone: bool = True) -> list[Line]:
    """Per MONTH (the `usd_per_hour` field holds USD per month here)."""
    p = PRICES
    lines = [
        Line("2 KMS keys (data + signing)", 2 * p["kms_key_month"]),
        Line(f"ECR images (~{ecr_gb:g} GB kept)", ecr_gb * p["ecr_gb_month"]),
        Line("S3 state bucket (< 1 GB)", 1 * p["s3_gb_month"]),
        Line("AWS Budgets (monitoring)", 0.0),
    ]
    if with_zone:
        lines.append(Line("Route 53 hosted zone (optional)", p["route53_zone_month"]))
    return lines


def judge_hourly(volume_gb: int = 30) -> list[Line]:
    p = PRICES
    return [
        Line("t4g.medium", p["t4g_medium_h"]),
        Line("public IPv4 (Elastic IP)", p["public_ipv4_h"]),
        Line(
            f"{volume_gb} GB gp3 root volume", volume_gb * p["ebs_gp3_gb_month"] / HOURS_PER_MONTH
        ),
    ]


def judge_until(start: date, end: date = JUDGE_END) -> tuple[int, float]:
    """Hours from `start` 00:00 to the end of `end` (inclusive days) and their cost."""
    days = (end - start).days + 1
    hours = days * 24
    return hours, hours * sum(line.usd_per_hour for line in judge_hourly())


def print_estimate(hours: float) -> None:
    def table(title: str, lines: list[Line], unit: str) -> float:
        print(f"\n{title}")
        total = 0.0
        for line in lines:
            print(f"  {line.item:<44} ${line.usd_per_hour:>9.4f} {unit}")
            total += line.usd_per_hour
        print(f"  {'TOTAL':<44} ${total:>9.4f} {unit}")
        return total

    print("Prices: me-central-1, AWS Price List API, 10 Dec 2026 (scripts/aws_infra.py PRICES).")
    table("Bootstrap (kept between sessions)", bootstrap_monthly(), "/ month")
    rate = table("Demo env, fixed part (6.5 as built)", demo_hourly(), "/ hour")
    table("Demo env, added in 6.6 / by load", demo_extras(), "/ hour")
    print(
        f"\n  A {hours:g} h session: fixed ${rate * hours:.2f}; with 6.6's ALB, ~2 GB through NAT"
    )
    print(
        f"  and ~0.2 GB of logs: ${session_cost(hours):.2f} (partial hours may bill as full hours)."
    )
    jrate = table("Judge box (always on)", judge_hourly(), "/ hour")
    print(f"  = ${jrate * HOURS_PER_MONTH:.2f} / month")
    for start in (date(2026, 12, 15), date(2027, 1, 4)):
        h, cost = judge_until(start)
        print(f"  from {start} to {JUDGE_END} (inclusive): {h} h x ${jrate:.4f} = ${cost:.2f}")


# ------------------------------------------------------------------ tools
def os_dir() -> Path:
    return ROOT / "var" / "tools" / ("windows" if sys.platform == "win32" else "linux")


def tool(name: str) -> str:
    path = os_dir() / (f"{name}.exe" if sys.platform == "win32" else name)
    if not path.exists():
        sys.exit(f"{name} not found at {path}: run `make infra-tools` first")
    return str(path)


def tool_env() -> dict[str, str]:
    cache = ROOT / "var" / "tools" / "tf-plugin-cache"
    cache.mkdir(parents=True, exist_ok=True)
    return os.environ | {
        "TF_PLUGIN_CACHE_DIR": str(cache),
        "TF_IN_AUTOMATION": "1",
        "CHECKPOINT_DISABLE": "1",
        "TFLINT_PLUGIN_DIR": str(os_dir() / "tflint-plugins"),
    }


def run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 600,
    capture: bool = False,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    shown = " ".join(Path(cmd[0]).name if i == 0 else c for i, c in enumerate(cmd))
    print(
        f"$ {shown}"
        + (f"   (in {cwd.relative_to(ROOT)})" if cwd and cwd.is_relative_to(ROOT) else ""),
        flush=True,
    )
    try:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            env=tool_env(),
            timeout=timeout,
            text=True,
            capture_output=capture,
            input=stdin,
            check=False,
        )
    except subprocess.TimeoutExpired:
        sys.exit(f"TIMED OUT after {timeout} s: {shown}")
    if result.returncode != 0:
        if capture:
            print((result.stdout or "")[-4000:] + (result.stderr or "")[-4000:])
        sys.exit(f"FAILED (exit {result.returncode}): {shown}")
    return result


def terraform(
    root: str, *args: str, timeout: int = 600, capture: bool = False
) -> subprocess.CompletedProcess[str]:
    return run([tool("terraform"), *args], cwd=ROOTS[root], timeout=timeout, capture=capture)


# ------------------------------------------------------------------ offline check (CI, tf-check)
def find_bash() -> str | None:
    found = shutil.which("bash")
    if found and "System32" not in found:  # Windows' WSL launcher is not Git Bash
        return found
    for candidate in (
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def render_cloud_init() -> str:
    """The judge's cloud-init rendered by Terraform's own templatefile (no provider, no
    backend), with the judge's default pins."""
    import re

    variables = (ROOTS["judge"] / "variables.tf").read_text(encoding="utf-8")

    def default(name: str) -> str:
        match = re.search(rf'variable "{name}" \{{.*?default\s*=\s*"([^"]*)"', variables, re.S)
        if not match:
            sys.exit(f"render: no default for {name} in envs/judge/variables.tf")
        return match.group(1)

    k3s = default("k3s_version")
    values = {
        "k3s_version": k3s,
        "k3s_version_url": k3s.replace("+", "%2B"),
        "k3s_sha256": default("k3s_arm64_sha256"),
        "k3s_install_sha256": default("k3s_install_sha256"),
        "ecr_provider_ver": default("ecr_credential_provider_version"),
        "ecr_provider_sha256": default("ecr_credential_provider_sha256"),
        "ecr_registry": "000000000000.dkr.ecr.me-central-1.amazonaws.com",
        "tls_san": "judge.example.com",
    }
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(ROOTS["judge"] / "cloud-init.yaml.tftpl", tmp)
        Path(tmp, "main.tf").write_text("terraform {}\n", encoding="utf-8")
        hcl_object = "{" + ", ".join(f'{k} = "{v}"' for k, v in values.items()) + "}"
        expr = f'jsonencode(templatefile("cloud-init.yaml.tftpl", {hcl_object}))'
        run([tool("terraform"), "init", "-input=false", "-no-color"], cwd=Path(tmp), capture=True)
        out = run(
            [tool("terraform"), "console", "-no-color"],
            cwd=Path(tmp),
            capture=True,
            stdin=expr + "\n",
        )
    rendered: str = json.loads(json.loads(out.stdout.strip()))
    return rendered


def check_cloud_init() -> None:
    import yaml  # type: ignore[import-untyped]  # make tf-check runs with pyyaml==6.0.3

    rendered = render_cloud_init()
    if not rendered.startswith("#cloud-config\n"):
        sys.exit("cloud-init: the rendered file must start with #cloud-config")
    doc = yaml.safe_load(rendered)
    paths = {f["path"]: f["content"] for f in doc["write_files"]}
    script = paths.get("/usr/local/sbin/cashflow-install-k3s.sh")
    if not script or "sha256sum -c" not in script:
        sys.exit("cloud-init: the k3s install script (with its checksum checks) is missing")
    if "tls-san" not in paths["/etc/rancher/k3s/config.yaml"]:
        sys.exit("cloud-init: tls-san was not rendered into the k3s config")
    bash = find_bash()
    if bash:
        result = subprocess.run(
            [bash, "-n"], input=script, text=True, capture_output=True, timeout=30, check=False
        )
        if result.returncode != 0:
            sys.exit(f"cloud-init: bash -n failed: {result.stderr}")
        print("cloud-init: rendered, YAML parsed, install script passes bash -n")
    else:
        print("cloud-init: rendered and YAML parsed (no bash found for bash -n)")


def check() -> None:
    rel = str(INFRA.relative_to(ROOT))
    # 1. Trivy first, on the tree as committed (CI scans before any `terraform init`).
    run(
        [
            tool("trivy"),
            "config",
            "--quiet",
            "--exit-code",
            "1",
            "--severity",
            "MEDIUM,HIGH,CRITICAL",
            "--ignorefile",
            ".trivyignore.yaml",
            "--skip-dirs",
            "**/.terraform",
            rel,
        ],
        cwd=ROOT,
        timeout=900,
    )
    # 2. Formatting.
    run([tool("terraform"), "fmt", "-check", "-recursive", "-diff", "-no-color", rel], cwd=ROOT)
    # 3. Every root: init without a backend, from the committed lock file only, then validate.
    for name in ROOTS:
        terraform(
            name,
            "init",
            "-backend=false",
            "-input=false",
            "-lockfile=readonly",
            "-no-color",
            timeout=900,
            capture=True,
        )
        terraform(name, "validate", "-no-color")
    # 4. tflint (+ the AWS ruleset), every root and module.
    run(
        [
            tool("tflint"),
            "--recursive",
            "--config",
            str(INFRA / ".tflint.hcl"),
            "--format",
            "compact",
        ],
        cwd=INFRA,
        timeout=600,
    )
    # 5. The judge's cloud-init.
    check_cloud_init()
    print("tf-check: all green")


# ------------------------------------------------------------------ AWS CLI (read-only helpers)
def aws_cli() -> str:
    found = shutil.which("aws")
    if found:
        return found
    candidate = Path(r"C:\Program Files\Amazon\AWSCLIV2\aws.exe")
    if candidate.exists():
        return str(candidate)
    sys.exit(
        "The AWS CLI v2 is not installed (docs/runbooks/aws.md section 1: "
        "winget install --id Amazon.AWSCLI -e --version 2.42.4)"
    )


def aws(*args: str, region: str | None = REGION) -> Any:
    cmd = [aws_cli(), *args, "--output", "json"] + (["--region", region] if region else [])
    try:
        result = subprocess.run(
            cmd, text=True, capture_output=True, timeout=AWS_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        sys.exit(f"TIMED OUT after {AWS_TIMEOUT_S} s: aws {' '.join(args)}")
    if result.returncode != 0:
        sys.exit(f"aws {' '.join(args)} failed: {result.stderr.strip()[-1500:]}")
    return json.loads(result.stdout or "null")


def account_id() -> str:
    ident = aws("sts", "get-caller-identity")
    arn = str(ident["Arn"])
    if arn.endswith(":root"):
        sys.exit(
            "Refusing to run as the account ROOT user: sign in as your admin (runbook section 1)"
        )
    return str(ident["Account"])


def state_bucket(account: str) -> str:
    return f"{PROJECT}-tfstate-{account}-{REGION}"


def data_key_arn() -> str:
    """The data key's ARN (the S3 backend's kms_key_id takes a key ARN; the alias is
    resolved here so nothing account-specific is committed)."""
    meta = aws("kms", "describe-key", "--key-id", f"alias/{PROJECT}-data")["KeyMetadata"]
    return str(meta["Arn"])


def write_backend(root: str, account: str) -> Path:
    key = "bootstrap/terraform.tfstate" if root == "bootstrap" else f"envs/{root}/terraform.tfstate"
    path = ROOTS[root] / "backend.hcl"  # git-ignored
    path.write_text(
        f'bucket       = "{state_bucket(account)}"\n'
        f'key          = "{key}"\n'
        f'region       = "{REGION}"\n'
        "use_lockfile = true\n"
        "encrypt      = true\n"
        f'kms_key_id   = "{data_key_arn()}"\n',
        encoding="utf-8",
    )
    return path


def my_public_cidr() -> str:
    with urllib.request.urlopen("https://checkip.amazonaws.com", timeout=20) as r:
        ip = r.read().decode().strip()
    return f"{ip}/32"


def expires_at(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%MZ")


def require(confirm: str | None, phrase: str, what: str) -> None:
    if confirm != phrase:
        sys.exit(
            f"REFUSED: {what} needs CONFIRM={phrase} (you said {confirm or 'nothing'}). "
            "Nothing was changed."
        )


# ------------------------------------------------------------------ sessions
def env_vars(root: str, hours: float, cidr: str | None) -> list[str]:
    if root == "bootstrap":
        return []
    args = []
    if root == "demo":
        args += ["-var", f"expires_at={expires_at(hours)}"]
        if not (ROOTS["demo"] / "terraform.tfvars").exists() or "api_allowed_cidrs" not in (
            ROOTS["demo"] / "terraform.tfvars"
        ).read_text(encoding="utf-8"):
            cidr = cidr or my_public_cidr()
            print(
                f"EKS API reachable from {cidr} only "
                "(set api_allowed_cidrs in envs/demo/terraform.tfvars to change)"
            )
            args += ["-var", f'api_allowed_cidrs=["{cidr}"]']
    return args


def plan_and_apply(root: str, extra: list[str]) -> None:
    plan_file = ROOT / "var" / "aws" / f"{root}.tfplan"
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    terraform(
        root,
        "plan",
        "-input=false",
        "-no-color",
        "-lock-timeout=120s",
        f"-out={plan_file}",
        *extra,
        timeout=1800,
    )
    terraform(
        root,
        "apply",
        "-input=false",
        "-no-color",
        "-lock-timeout=120s",
        str(plan_file),
        timeout=TF_TIMEOUT_S,
    )
    plan_file.unlink(missing_ok=True)


def up(root: str, confirm: str | None, hours: float, cidr: str | None) -> None:
    if root == "demo":
        rate = sum(line.usd_per_hour for line in demo_hourly())
        print(
            f"Demo env: ${rate:.4f}/h fixed "
            f"(~${session_cost(hours):.2f} for {hours:g} h with 6.6's ALB and usage)."
        )
        print("Destroy it the same day: make aws-demo-down, then make aws-cost-check.")
    elif root == "judge":
        rate = sum(line.usd_per_hour for line in judge_hourly())
        h, cost = judge_until(datetime.now(UTC).date())
        print(
            f"Judge box: ${rate:.4f}/h = ${rate * HOURS_PER_MONTH:.2f}/month; "
            f"until {JUDGE_END}: {h} h = ${cost:.2f}."
        )
    else:
        print(
            f"Bootstrap: ~${sum(line.usd_per_hour for line in bootstrap_monthly()):.2f}/month, "
            "kept between sessions."
        )
    require(confirm, CONFIRM_APPLY, f"creating the {root} resources")
    account = account_id()
    if root == "bootstrap":
        bootstrap(account)
        return
    write_backend(root, account)
    terraform(
        root,
        "init",
        "-input=false",
        "-no-color",
        "-reconfigure",
        "-lockfile=readonly",
        "-backend-config=backend.hcl",
        timeout=900,
        capture=True,
    )
    plan_and_apply(root, env_vars(root, hours, cidr))
    terraform(root, "output", "-no-color")


def bootstrap(account: str) -> None:
    """First run: the state bucket doesn't exist yet, so apply on LOCAL state (a git-ignored
    override file), then migrate that state into the bucket it created. Later runs: the
    bucket exists, so the S3 backend is used directly."""
    exists = (
        subprocess.run(
            [
                aws_cli(),
                "s3api",
                "head-bucket",
                "--bucket",
                state_bucket(account),
                "--region",
                REGION,
            ],
            capture_output=True,
            timeout=AWS_TIMEOUT_S,
            check=False,
        ).returncode
        == 0
    )
    override = ROOTS["bootstrap"] / "bootstrap_override.tf"  # git-ignored (*_override.tf)
    if not exists:
        print("First bootstrap: local state until the bucket exists, then migrated into it.")
        override.write_text('terraform {\n  backend "local" {}\n}\n', encoding="utf-8")
        try:
            terraform(
                "bootstrap",
                "init",
                "-input=false",
                "-no-color",
                "-reconfigure",
                "-lockfile=readonly",
                timeout=900,
                capture=True,
            )
            plan_and_apply("bootstrap", [])
        finally:
            override.unlink(missing_ok=True)
        write_backend("bootstrap", account)
        terraform(
            "bootstrap",
            "init",
            "-input=false",
            "-no-color",
            "-migrate-state",
            "-force-copy",
            "-lockfile=readonly",
            "-backend-config=backend.hcl",
            timeout=900,
        )
        local_state = ROOTS["bootstrap"] / "terraform.tfstate"
        print(f"State migrated to s3://{state_bucket(account)}/bootstrap/terraform.tfstate.")
        if local_state.exists():
            print(
                "Delete the local copy once `terraform state list` works against S3: "
                f"{local_state.relative_to(ROOT)}"
            )
    else:
        write_backend("bootstrap", account)
        terraform(
            "bootstrap",
            "init",
            "-input=false",
            "-no-color",
            "-reconfigure",
            "-lockfile=readonly",
            "-backend-config=backend.hcl",
            timeout=900,
            capture=True,
        )
        plan_and_apply("bootstrap", [])
    terraform("bootstrap", "output", "-no-color")


def down(root: str, confirm: str | None) -> None:
    if root == "bootstrap":
        sys.exit(
            "REFUSED: the bootstrap is kept (prevent_destroy on the state bucket and keys). "
            "See the runbook to retire an account."
        )
    account = account_id()
    write_backend(root, account)
    terraform(
        root,
        "init",
        "-input=false",
        "-no-color",
        "-reconfigure",
        "-lockfile=readonly",
        "-backend-config=backend.hcl",
        timeout=900,
        capture=True,
    )
    # Destroy needs values for the required variables; they don't matter for deletion.
    extra = ["-var", f"expires_at={expires_at(0)}"]
    if root == "demo":
        extra += ["-var", 'api_allowed_cidrs=["192.0.2.1/32"]']
    args = ["destroy", "-input=true", "-no-color", "-lock-timeout=120s", *extra]
    if confirm == CONFIRM_DESTROY:
        args.insert(1, "-auto-approve")
    run([tool("terraform"), *args], cwd=ROOTS[root], timeout=TF_TIMEOUT_S)
    print("Destroyed. Now: make aws-cost-check")


# ------------------------------------------------------------------ cost check (read-only)
EXPECTED_BOOTSTRAP_KEYS = 2


def cost_check(judge_expected: bool) -> int:
    """Lists what is still billable in me-central-1 (+ S3, global) and returns the number
    of unexpected items. Read-only: Describe / List calls only."""
    problems: list[str] = []
    kept: list[str] = []
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ")

    def flag(kind: str, ident: str, note: str = "") -> None:
        problems.append(f"{kind:<26} {ident} {note}".rstrip())

    for name in aws("eks", "list-clusters")["clusters"]:
        flag("EKS cluster ($0.10/h)", name)
    for res in aws(
        "ec2",
        "describe-instances",
        "--filters",
        "Name=instance-state-name,Values=pending,running,stopping,stopped",
    )["Reservations"]:
        for inst in res["Instances"]:
            tags = {t["Key"]: t["Value"] for t in inst.get("Tags", [])}
            if judge_expected and tags.get("env") == "judge":
                kept.append(f"judge instance {inst['InstanceId']} ({inst['State']['Name']})")
            else:
                flag(
                    "EC2 instance",
                    inst["InstanceId"],
                    f"{inst['InstanceType']} {inst['State']['Name']} env={tags.get('env')}",
                )
    for nat in aws(
        "ec2", "describe-nat-gateways", "--filter", "Name=state,Values=pending,available"
    )["NatGateways"]:
        flag("NAT gateway ($0.0528/h)", nat["NatGatewayId"])
    for addr in aws("ec2", "describe-addresses")["Addresses"]:
        tags = {t["Key"]: t["Value"] for t in addr.get("Tags", [])}
        if judge_expected and tags.get("env") == "judge":
            kept.append(f"judge Elastic IP {addr.get('PublicIp')}")
        else:
            flag("Elastic IP ($0.005/h)", addr.get("AllocationId", "?"), str(addr.get("PublicIp")))
    for vol in aws("ec2", "describe-volumes")["Volumes"]:
        attached = bool(vol.get("Attachments"))
        if not attached:
            flag("EBS volume (unattached)", vol["VolumeId"], f"{vol['Size']} GB")
    for snap in aws("ec2", "describe-snapshots", "--owner-ids", "self")["Snapshots"]:
        flag("EBS snapshot", snap["SnapshotId"], f"{snap['VolumeSize']} GB")
    for ep in aws("ec2", "describe-vpc-endpoints")["VpcEndpoints"]:
        if ep["VpcEndpointType"] != "Gateway" and ep["State"] not in ("deleted", "deleting"):
            flag("VPC interface endpoint", ep["VpcEndpointId"], ep["ServiceName"])
    for lb in aws("elbv2", "describe-load-balancers")["LoadBalancers"]:
        flag("Load balancer", lb["LoadBalancerName"], lb["Type"])
    for db in aws("rds", "describe-db-instances")["DBInstances"]:
        flag("RDS instance", db["DBInstanceIdentifier"], db["DBInstanceClass"])
    for snap in aws("rds", "describe-db-snapshots", "--snapshot-type", "manual")["DBSnapshots"]:
        flag("RDS manual snapshot", snap["DBSnapshotIdentifier"], f"{snap['AllocatedStorage']} GB")
    for rg in aws("elasticache", "describe-replication-groups")["ReplicationGroups"]:
        flag("ElastiCache", rg["ReplicationGroupId"])
    for secret in aws("secretsmanager", "list-secrets")["SecretList"]:
        flag("Secrets Manager secret", secret["Name"], "($0.40/month)")
    for group in aws("logs", "describe-log-groups")["logGroups"]:
        if group.get("storedBytes", 0) > 0 and PROJECT in group["logGroupName"]:
            flag("CloudWatch log group", group["logGroupName"], f"{group['storedBytes']} bytes")
    customer_keys = 0
    for key in aws("kms", "list-keys")["Keys"]:
        meta = aws("kms", "describe-key", "--key-id", key["KeyId"])["KeyMetadata"]
        if meta["KeyManager"] == "CUSTOMER" and meta["KeyState"] == "Enabled":
            customer_keys += 1
    if customer_keys > EXPECTED_BOOTSTRAP_KEYS:
        flag(
            "KMS keys ($1/month each)",
            f"{customer_keys} enabled",
            f"(bootstrap keeps {EXPECTED_BOOTSTRAP_KEYS})",
        )
    else:
        kept.append(f"{customer_keys} KMS keys (bootstrap)")
    for bucket in aws("s3api", "list-buckets", region=None)["Buckets"]:
        if bucket["Name"].startswith(f"{PROJECT}-tfstate-"):
            kept.append(f"state bucket {bucket['Name']}")
        else:
            flag("S3 bucket", bucket["Name"])
    repos = aws("ecr", "describe-repositories")["repositories"]
    kept.append(f"{len(repos)} ECR repositories")
    zones = aws("route53", "list-hosted-zones", region=None)["HostedZones"]
    kept.extend(f"Route 53 zone {z['Name']}" for z in zones)
    # Anything of ours whose `expires` tag is in the past.
    tagged = aws(
        "resourcegroupstaggingapi",
        "get-resources",
        "--tag-filters",
        f"Key=project,Values={PROJECT}",
    )
    for res in tagged["ResourceTagMappingList"]:
        tags = {t["Key"]: t["Value"] for t in res.get("Tags", [])}
        if tags.get("expires") and tags["expires"] < now:
            flag("past its expires tag", res["ResourceARN"].split(":")[-1], tags["expires"])

    print(f"aws-cost-check ({REGION}, {now})")
    print("Kept on purpose:")
    for line in kept:
        print(f"  ok   {line}")
    if problems:
        print("STILL BILLABLE (not expected after a destroy):")
        for line in problems:
            print(f"  !!   {line}")
        print(
            "Destroy what Terraform owns (make aws-demo-down); anything else by hand, "
            "then run this again."
        )
    else:
        print("Nothing unexpected is running.")
    return len(problems)


# ------------------------------------------------------------------ CI plan (read-only role)
def ci_plan(root: str) -> None:
    """`terraform plan` for the PR with the ci-plan role: never applies, never locks for long."""
    account = account_id()
    write_backend(root, account)
    terraform(
        root,
        "init",
        "-input=false",
        "-no-color",
        "-reconfigure",
        "-lockfile=readonly",
        "-backend-config=backend.hcl",
        timeout=900,
        capture=True,
    )
    extra = ["-var", f"expires_at={expires_at(6)}"]
    if root == "demo":
        # A documentation address (TEST-NET-1): the plan's shape doesn't depend on it.
        extra += ["-var", 'api_allowed_cidrs=["192.0.2.1/32"]']
    plan_file = ROOT / "var" / "aws" / f"{root}-ci.tfplan"
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    terraform(
        root,
        "plan",
        "-input=false",
        "-no-color",
        "-lock-timeout=120s",
        f"-out={plan_file}",
        *extra,
        timeout=1800,
    )
    shown = terraform(root, "show", "-no-color", str(plan_file), capture=True).stdout
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        body = shown if len(shown) < 60_000 else shown[:60_000] + "\n... (truncated)"
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"## terraform plan: infra/aws/envs/{root}\n\n```\n{body}\n```\n")
    print(shown[-3000:])


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="offline checks (CI + make tf-check)")
    est = sub.add_parser("estimate", help="print the expected costs")
    est.add_argument("--hours", type=float, default=6)
    for name in ("up", "down"):
        p = sub.add_parser(name)
        p.add_argument("--env", choices=list(ROOTS), required=True)
        p.add_argument("--confirm", default=os.environ.get("CONFIRM"))
        if name == "up":
            p.add_argument("--hours", type=float, default=6)
            p.add_argument(
                "--cidr",
                default=None,
                help="EKS API allowlist (default: this machine's public IP /32)",
            )
    cc = sub.add_parser("cost-check", help="read-only: anything still billable?")
    cc.add_argument("--judge-expected", action="store_true")
    plan = sub.add_parser("ci-plan")
    plan.add_argument("--env", choices=["demo", "judge"], default="demo")
    args = parser.parse_args()

    if args.cmd == "check":
        check()
    elif args.cmd == "estimate":
        print_estimate(args.hours)
    elif args.cmd == "up":
        up(args.env, args.confirm, args.hours, args.cidr)
    elif args.cmd == "down":
        down(args.env, args.confirm)
    elif args.cmd == "cost-check":
        sys.exit(1 if cost_check(args.judge_expected) else 0)
    elif args.cmd == "ci-plan":
        ci_plan(args.env)


if __name__ == "__main__":
    main()
