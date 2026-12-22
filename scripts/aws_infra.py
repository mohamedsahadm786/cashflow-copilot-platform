# ruff: noqa: T201, S603  (a command-line tool: it prints and runs terraform / the AWS CLI)
"""Terraform for AWS (6.5, ADR-041): checks, cost estimates, guarded sessions.

    make tf-check        offline: fmt, init (no backend) + validate, tflint, trivy, cloud-init
    make aws-cost        the expected costs + the credit scenarios, nothing called
    make aws-cost-check  read-only: what is billable in the account now (ours AND other projects)

Where it runs (no access keys anywhere, ADR-041 amendment):
    AWS CloudShell   the bootstrap, once (scripts/cloudshell_bootstrap.sh), and cost checks
    GitHub Actions   demo / judge up and down through OIDC (.github/workflows/aws-apply.yml,
                     environment `aws-apply` with a required reviewer) and the PR plan

Nothing here applies without the exact CONFIRM phrase, and every apply is of a plan saved and
printed first. Every external call is bounded (timeout) and a failure prints its cause. The
script never reads or stores a credential: the AWS CLI and Terraform use the environment's
short-lived ones (CloudShell's session, the OIDC role). Python >= 3.9 (CloudShell's python3).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra" / "aws"
ROOTS = {
    "bootstrap": INFRA / "bootstrap",
    "demo": INFRA / "envs" / "demo",
    "judge": INFRA / "envs" / "judge",
}
# The project's own account: a projects-based Free plan account whose home Region is fixed to
# eu-north-1 (Stockholm). A UAE / BYOC customer account sets CASHFLOW_AWS_REGION=me-central-1.
REGION = os.environ.get("CASHFLOW_AWS_REGION", "eu-north-1")
PROJECT = "cashflow"
CONFIRM_APPLY = "yes-i-accept-charges"
CONFIRM_DESTROY = "yes-destroy"
TF_TIMEOUT_S = 60 * 60  # EKS create / destroy take ~15-20 min each; RDS ~10
AWS_TIMEOUT_S = 90
JUDGE_END = date(2027, 5, 6)
CREDIT_USD = 91.0  # left on the account on 15 Dec 2026 (expires in 164 days, ~28 May 2027)
CREDIT_AS_OF = date(2026, 12, 15)
HOURS_PER_MONTH = 730.0


def utcnow() -> datetime:
    return datetime.now(timezone.utc)  # noqa: UP017 (CloudShell python3 is 3.9: no datetime.UTC)


# ------------------------------------------------------------------ prices
# USD, AWS Price List API (offer files of 10-14 Dec 2026 for eu-north-1; the 10 Dec reading
# for me-central-1). Change them only with a new reading and its date.
PRICES: dict[str, dict[str, float]] = {
    "eu-north-1": {
        "eks_cluster_h": 0.10,
        "c7i_flex_large_h": 0.09077,
        "m7i_flex_large_h": 0.10175,
        "t3_small_h": 0.0216,
        "nat_h": 0.046,
        "nat_gb": 0.046,
        "public_ipv4_h": 0.005,
        "alb_h": 0.02394,
        "alb_lcu_h": 0.0076,
        "rds_micro_h": 0.016,  # db.t4g.micro (db.t3.micro: 0.019)
        "rds_gp3_gb_month": 0.12,
        "cache_micro_h": 0.016,  # cache.t4g.micro Valkey (cache.t3.micro: 0.0168)
        "ebs_gp3_gb_month": 0.0836,
        "ebs_snapshot_gb_month": 0.0475,
        "s3_gb_month": 0.023,
        "kms_key_month": 1.00,
        "secret_month": 0.40,
        "ecr_gb_month": 0.10,
        "route53_zone_month": 0.50,
        "cw_logs_ingest_gb": 0.54,
    },
    "me-central-1": {
        "eks_cluster_h": 0.10,
        "c7i_flex_large_h": 0.0408,  # no Free plan limits there: t4g.medium stands in
        "m7i_flex_large_h": 0.0816,  # t4g.large
        "t3_small_h": 0.0408,
        "nat_h": 0.0528,
        "nat_gb": 0.0528,
        "public_ipv4_h": 0.005,
        "alb_h": 0.028224,
        "alb_lcu_h": 0.00896,
        "rds_micro_h": 0.019,
        "rds_gp3_gb_month": 0.14,
        "cache_micro_h": 0.01584,  # cache.t3.micro (no t4g cache nodes there)
        "ebs_gp3_gb_month": 0.0968,
        "ebs_snapshot_gb_month": 0.055,
        "s3_gb_month": 0.025,
        "kms_key_month": 1.00,
        "secret_month": 0.40,
        "ecr_gb_month": 0.10,
        "route53_zone_month": 0.50,
        "cw_logs_ingest_gb": 0.63,
    },
}
JUDGE_TYPES = ("m7i-flex.large", "c7i-flex.large")


def price(key: str, region: str = REGION) -> float:
    if region not in PRICES:
        sys.exit(f"No price table for {region} (scripts/aws_infra.py PRICES): add one first")
    return PRICES[region][key]


def type_price(instance_type: str, region: str = REGION) -> float:
    key = instance_type.replace("-", "_").replace(".", "_") + "_h"
    if key not in PRICES.get(region, {}):
        sys.exit(f"No price for {instance_type} in {region}")
    return price(key, region)


@dataclass(frozen=True)
class Line:
    item: str
    usd: float  # per hour, or per month where the table says so


def demo_hourly(region: str = REGION, nodes: int = 2, secrets: int = 9) -> list[Line]:
    """The demo env as built (fixed hourly part): 6.6 runs the add-ons AND the app on two
    m7i-flex.large nodes (8 GiB each; the embedding worker requests 3 GiB)."""
    p = PRICES[region]
    return [
        Line("EKS control plane", p["eks_cluster_h"]),
        Line(f"{nodes} x m7i-flex.large nodes", nodes * p["m7i_flex_large_h"]),
        Line(
            f"{nodes} x 30 GB gp3 node volumes",
            nodes * 30 * p["ebs_gp3_gb_month"] / HOURS_PER_MONTH,
        ),
        Line("NAT gateway (one, both AZs)", p["nat_h"]),
        Line("public IPv4 (the NAT's address)", p["public_ipv4_h"]),
        Line("RDS db.t4g.micro single-AZ", p["rds_micro_h"]),
        Line("RDS 20 GB gp3", 20 * p["rds_gp3_gb_month"] / HOURS_PER_MONTH),
        Line("ElastiCache Valkey micro node", p["cache_micro_h"]),
        Line(f"{secrets} Secrets Manager secrets", secrets * p["secret_month"] / HOURS_PER_MONTH),
        # 6.6 (ADR-042): an INTERNAL ALB (no public IPv4) behind CloudFront's VPC origin.
        # CloudFront itself: the always-free tier (1 TB out + 10 M requests / month) covers a
        # demo; VPC origins have no charge of their own.
        Line("internal ALB (1 LCU)", p["alb_h"] + p["alb_lcu_h"]),
        Line("CloudFront + VPC origin (free tier)", 0.0),
        Line("5 GB gp3 PVC (embedding model)", 5 * p["ebs_gp3_gb_month"] / HOURS_PER_MONTH),
    ]


def demo_extras(region: str = REGION) -> list[Line]:
    p = PRICES[region]
    return [
        Line("Karpenter: one m7i-flex.large while it runs (not installed in 6.6)", p["m7i_flex_large_h"]),
    ]


def session_cost(
    hours: float,
    region: str = REGION,
    karpenter_node: bool = False,
    nat_gb: float = 5.0,
    log_gb: float = 0.2,
) -> float:
    """nat_gb 5: the embedding model download (~2.3 GB from Hugging Face), chart and image
    pulls from public registries (ECR's layers go through the free S3 gateway endpoint)."""
    p = PRICES[region]
    rate = sum(x.usd for x in demo_hourly(region))
    if karpenter_node:
        rate += demo_extras(region)[0].usd
    return rate * hours + nat_gb * p["nat_gb"] + log_gb * p["cw_logs_ingest_gb"]


def bootstrap_monthly(
    region: str = REGION, ecr_gb: float = 4.0, with_zone: bool = True
) -> list[Line]:
    """Per MONTH."""
    p = PRICES[region]
    lines = [
        Line("2 KMS keys (data + signing)", 2 * p["kms_key_month"]),
        Line(f"ECR images (~{ecr_gb:g} GB kept)", ecr_gb * p["ecr_gb_month"]),
        Line("S3 state bucket (< 1 GB)", p["s3_gb_month"]),
        Line("AWS Budgets (monitoring)", 0.0),
    ]
    if with_zone:
        lines.append(Line("Route 53 hosted zone (optional)", p["route53_zone_month"]))
    return lines


def judge_hourly(instance_type: str = "m7i-flex.large", region: str = REGION) -> list[Line]:
    p = PRICES[region]
    return [
        Line(instance_type, type_price(instance_type, region)),
        Line("public IPv4 (Elastic IP)", p["public_ipv4_h"]),
        Line("30 GB gp3 root volume", 30 * p["ebs_gp3_gb_month"] / HOURS_PER_MONTH),
    ]


def judge_until(
    start: date, instance_type: str = "m7i-flex.large", end: date = JUDGE_END, region: str = REGION
) -> tuple[int, float]:
    """Hours from `start` 00:00 to the end of `end` (inclusive days) and their cost."""
    hours = ((end - start).days + 1) * 24
    return hours, hours * sum(x.usd for x in judge_hourly(instance_type, region))


def credit_scenarios(
    sessions: int = 4, region: str = "eu-north-1", start: date = CREDIT_AS_OF
) -> list[tuple[str, float]]:
    """What the $91 credit buys until 6 May: bootstrap + N demo sessions first; the rest is
    judge-box hours. Returns (scenario, USD left after it) rows; negative = over the credit."""
    months = ((JUDGE_END - start).days + 1) / (365 / 12)
    boot = sum(x.usd for x in bootstrap_monthly(region)) * months
    demos = sessions * session_cost(6, region, karpenter_node=True)
    rows = [
        (f"bootstrap to {JUDGE_END} ({months:.1f} months)", boot),
        (f"{sessions} demo sessions of 6 h", demos),
    ]
    left = CREDIT_USD - boot - demos
    rows.append(("left for the judge box", left))
    for itype in JUDGE_TYPES:
        rate = sum(x.usd for x in judge_hourly(itype, region))
        _, full = judge_until(start, itype, region=region)
        rows.append((f"judge {itype} always on to {JUDGE_END}", left - full))
        rows.append((f"  = judge {itype} hours the credit covers", left / rate))
    return rows


def print_estimate(hours: float, sessions: int = 4) -> None:
    def table(title: str, lines: list[Line], unit: str) -> float:
        print(f"\n{title}")
        total = 0.0
        for line in lines:
            print(f"  {line.item:<46} ${line.usd:>9.4f} {unit}")
            total += line.usd
        print(f"  {'TOTAL':<46} ${total:>9.4f} {unit}")
        return total

    print(f"Prices: {REGION}, AWS Price List API, Dec 2026 (scripts/aws_infra.py PRICES).")
    table("Bootstrap (kept between sessions)", bootstrap_monthly(), "/ month")
    rate = table("Demo env (6.6: nodes, data services, ALB, CloudFront)", demo_hourly(), "/ hour")
    table("Demo env, by load", demo_extras(), "/ hour")
    print(f"\n  A {hours:g} h session: fixed ${rate * hours:.2f}; with ~5 GB NAT, ~0.2 GB logs:")
    print(
        f"  ${session_cost(hours):.2f}, or ${session_cost(hours, karpenter_node=True):.2f} with one Karpenter node"
    )
    print("  (partial hours may bill as full hours).")
    for itype in JUDGE_TYPES:
        jrate = table(f"Judge box, {itype} (always on)", judge_hourly(itype), "/ hour")
        print(f"  = ${jrate * HOURS_PER_MONTH:.2f} / month")
        for start in (date(2026, 12, 15), date(2027, 1, 4)):
            h, cost = judge_until(start, itype)
            print(f"  from {start} to {JUDGE_END}: {h} h x ${jrate:.4f} = ${cost:.2f}")
    if REGION == "eu-north-1":
        print(f"\nCredit ${CREDIT_USD:.0f} (as of {CREDIT_AS_OF}):")
        for label, usd in credit_scenarios(sessions):
            unit = "h" if label.strip().startswith("=") else "USD"
            print(f"  {label:<52} {usd:>9.2f} {unit}")


# ------------------------------------------------------------------ tools
def os_dir() -> Path:
    return ROOT / "var" / "tools" / ("windows" if sys.platform == "win32" else "linux")


def tool(name: str) -> str:
    override = os.environ.get(f"{name.upper()}_BIN")  # CloudShell: TERRAFORM_BIN
    if override:
        return override
    path = os_dir() / (f"{name}.exe" if sys.platform == "win32" else name)
    if not path.exists():
        sys.exit(f"{name} not found at {path}: run `make infra-tools` first")
    return str(path)


def tool_env() -> dict[str, str]:
    env = dict(os.environ)
    if "TF_PLUGIN_CACHE_DIR" not in env:
        cache = ROOT / "var" / "tools" / "tf-plugin-cache"
        cache.mkdir(parents=True, exist_ok=True)
        env["TF_PLUGIN_CACHE_DIR"] = str(cache)
    env.update(
        {
            "TF_IN_AUTOMATION": "1",
            "CHECKPOINT_DISABLE": "1",
            "TFLINT_PLUGIN_DIR": str(os_dir() / "tflint-plugins"),
            "AWS_REGION": REGION,  # CloudShell sets its own AWS_REGION: ours wins
            "AWS_DEFAULT_REGION": REGION,
        }
    )
    return env


def run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 600,
    capture: bool = False,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    shown = " ".join(Path(cmd[0]).name if i == 0 else c for i, c in enumerate(cmd))
    where = ""
    if cwd is not None:
        try:
            where = f"   (in {cwd.relative_to(ROOT)})"
        except ValueError:
            where = ""
    print(f"$ {shown}{where}", flush=True)
    try:
        result = subprocess.run(
            cmd, cwd=cwd, env=tool_env(), timeout=timeout, text=True,
            capture_output=capture, input=stdin, check=False,
        )  # fmt: skip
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
        "k3s_sha256": default("k3s_amd64_sha256"),
        "k3s_install_sha256": default("k3s_install_sha256"),
        "ecr_provider_ver": default("ecr_credential_provider_version"),
        "ecr_provider_sha256": default("ecr_credential_provider_sha256"),
        "ecr_registry": f"000000000000.dkr.ecr.{default('region')}.amazonaws.com",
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
    if "arm64" in script or "/linux/amd64/" not in script:
        sys.exit("cloud-init: the downloads must be the amd64 builds (our images are linux/amd64)")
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
        [tool("trivy"), "config", "--quiet", "--exit-code", "1", "--severity", "MEDIUM,HIGH,CRITICAL",
         "--ignorefile", ".trivyignore.yaml", "--skip-dirs", "**/.terraform", rel],
        cwd=ROOT, timeout=900,
    )  # fmt: skip
    # 2. Formatting.
    run([tool("terraform"), "fmt", "-check", "-recursive", "-diff", "-no-color", rel], cwd=ROOT)
    # 3. Every root: init without a backend, from the committed lock file only, then validate.
    for name in ROOTS:
        terraform(name, "init", "-backend=false", "-input=false", "-lockfile=readonly", "-no-color",
                  timeout=900, capture=True)  # fmt: skip
        terraform(name, "validate", "-no-color")
    # 4. tflint (+ the AWS ruleset), every root and module.
    run([tool("tflint"), "--recursive", "--config", str(INFRA / ".tflint.hcl"), "--format", "compact"],
        cwd=INFRA, timeout=600)  # fmt: skip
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
        "The AWS CLI v2 is not here: run this in AWS CloudShell or GitHub Actions (docs/runbooks/aws.md)"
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
    if str(ident["Arn"]).endswith(":root"):
        sys.exit(
            "Refusing to run as the account ROOT user: sign in as the IAM admin user (runbook section 1)"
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


def in_ci() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


def my_public_cidr() -> str:
    with urllib.request.urlopen("https://checkip.amazonaws.com", timeout=20) as r:
        ip = r.read().decode().strip()
    return f"{ip}/32"


def expires_at(hours: float) -> str:
    return (utcnow() + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%MZ")


def require(confirm: str | None, phrase: str, what: str) -> None:
    if confirm != phrase:
        sys.exit(
            f"REFUSED: {what} needs CONFIRM={phrase} (you said {confirm or 'nothing'}). "
            "Nothing was changed."
        )


# ------------------------------------------------------------------ sessions
def env_vars(root: str, hours: float, cidr: str | None) -> list[str]:
    args = ["-var", f"region={REGION}"]
    if root == "bootstrap":
        return args
    args += ["-var", f"expires_at={expires_at(hours) if root == 'demo' else '2027-05-06T23:59Z'}"]
    if root == "demo":
        tfvars = ROOTS["demo"] / "terraform.tfvars"
        if not (tfvars.exists() and "api_allowed_cidrs" in tfvars.read_text(encoding="utf-8")):
            if not cidr:
                if in_ci():
                    sys.exit(
                        "REFUSED: in CI the EKS API allowlist must be given (workflow input api_cidr = your IP /32)"
                    )
                cidr = my_public_cidr()
            cidrs = [cidr]
            # 6.6: the CI runner's own /32 for this job only (it installs Argo CD); the job
            # removes it again at the end, always (`eks-access --set <your /32>`).
            runner = os.environ.get("CASHFLOW_RUNNER_CIDR", "").strip()
            if runner and runner not in cidrs:
                cidrs.append(runner)
            print(f"EKS API reachable from {', '.join(cidrs)} only")
            args += ["-var", "api_allowed_cidrs=" + json.dumps(cidrs)]
        admins = os.environ.get("EKS_ADMIN_ARNS", "").strip()  # JSON list, a GitHub variable
        if admins:
            args += ["-var", f"cluster_admin_arns={admins}"]
        # 6.6c: the invitation sender (a GitHub variable; unset = SES off, links shown in the app).
        sender = os.environ.get("SES_SENDER_EMAIL", "").strip()
        if sender:
            args += ["-var", f"ses_sender_email={sender}"]
    return args


def plan_and_apply(root: str, extra: list[str]) -> None:
    plan_file = ROOT / "var" / "aws" / f"{root}.tfplan"
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    terraform(root, "plan", "-input=false", "-no-color", "-lock-timeout=120s", f"-out={plan_file}", *extra,
              timeout=1800)  # fmt: skip
    terraform(
        root,
        "apply",
        "-input=false",
        "-no-color",
        "-lock-timeout=120s",
        str(plan_file),
        timeout=TF_TIMEOUT_S,
    )
    plan_file.unlink()


def init_backend(root: str, account: str) -> None:
    write_backend(root, account)
    terraform(root, "init", "-input=false", "-no-color", "-reconfigure", "-lockfile=readonly",
              "-backend-config=backend.hcl", timeout=900, capture=True)  # fmt: skip


def up(root: str, confirm: str | None, hours: float, cidr: str | None) -> None:
    if root == "demo":
        rate = sum(x.usd for x in demo_hourly())
        print(f"Demo env ({REGION}): ${rate:.4f}/h fixed; ~${session_cost(hours):.2f} for {hours:g} h "
              f"(${session_cost(hours, karpenter_node=True):.2f} with one Karpenter node).")  # fmt: skip
        print("Destroy it the same day (aws-apply workflow, action down), then run the cost check.")
    elif root == "judge":
        for itype in JUDGE_TYPES:
            rate = sum(x.usd for x in judge_hourly(itype))
            h, cost = judge_until(utcnow().date(), itype)
            print(f"Judge box {itype}: ${rate:.4f}/h = ${rate * HOURS_PER_MONTH:.2f}/month; "
                  f"until {JUDGE_END}: {h} h = ${cost:.2f}.")  # fmt: skip
    else:
        print(
            f"Bootstrap ({REGION}): ~${sum(x.usd for x in bootstrap_monthly()):.2f}/month, kept between sessions."
        )
    require(confirm, CONFIRM_APPLY, f"creating the {root} resources")
    account = account_id()
    if root == "bootstrap":
        bootstrap(account)
        return
    init_backend(root, account)
    plan_and_apply(root, env_vars(root, hours, cidr))
    terraform(root, "output", "-no-color")


def bootstrap(account: str) -> None:
    """First run: the state bucket doesn't exist yet, so apply on LOCAL state (a git-ignored
    override file), then migrate that state into the bucket it created. Later runs: the
    bucket exists, so the S3 backend is used directly."""
    head = subprocess.run(
        [aws_cli(), "s3api", "head-bucket", "--bucket", state_bucket(account), "--region", REGION],
        capture_output=True, timeout=AWS_TIMEOUT_S, check=False,
    )  # fmt: skip
    extra = env_vars("bootstrap", 0, None)
    override = ROOTS["bootstrap"] / "bootstrap_override.tf"  # git-ignored (*_override.tf)
    if head.returncode != 0:
        print("First bootstrap: local state until the bucket exists, then migrated into it.")
        override.write_text('terraform {\n  backend "local" {}\n}\n', encoding="utf-8")
        try:
            terraform("bootstrap", "init", "-input=false", "-no-color", "-reconfigure", "-lockfile=readonly",
                      timeout=900, capture=True)  # fmt: skip
            plan_and_apply("bootstrap", extra)
        finally:
            if override.exists():
                override.unlink()
        write_backend("bootstrap", account)
        terraform("bootstrap", "init", "-input=false", "-no-color", "-migrate-state", "-force-copy",
                  "-lockfile=readonly", "-backend-config=backend.hcl", timeout=900)  # fmt: skip
        print(f"State migrated to s3://{state_bucket(account)}/bootstrap/terraform.tfstate.")
        local_state = ROOTS["bootstrap"] / "terraform.tfstate"
        if local_state.exists():
            print(f"Delete the local copy once `terraform state list` reads from S3: {local_state}")
    else:
        init_backend("bootstrap", account)
        plan_and_apply("bootstrap", extra)
    terraform("bootstrap", "output", "-no-color")


def down(root: str, confirm: str | None) -> None:
    if root == "bootstrap":
        sys.exit(
            "REFUSED: the bootstrap is kept (prevent_destroy on the state bucket and keys). "
            "See the runbook to retire an account."
        )
    if in_ci() and confirm != CONFIRM_DESTROY:
        sys.exit(
            f"REFUSED: in CI a destroy needs CONFIRM={CONFIRM_DESTROY} (there is no one to answer yes/no)"
        )
    init_backend(root, account_id())
    # Destroy needs values for the required variables; they don't matter for deletion.
    extra = ["-var", f"region={REGION}", "-var", f"expires_at={expires_at(0)}"]
    if root == "demo":
        extra += ["-var", 'api_allowed_cidrs=["192.0.2.1/32"]']
    args = ["destroy", "-input=true", "-no-color", "-lock-timeout=120s", *extra]
    if confirm == CONFIRM_DESTROY:
        args.insert(1, "-auto-approve")
    run([tool("terraform"), *args], cwd=ROOTS[root], timeout=TF_TIMEOUT_S)
    if root == "demo":
        # 6.6: volumes the EBS CSI driver made (PVCs) are not Terraform's; the `down` job
        # deletes the PVCs first, and this catches any that were left (tagged by the gp3
        # StorageClass, `available` once the nodes are gone).
        sweep_volumes()
    print("Destroyed. Now run the cost check (aws-apply workflow `cost-check`, or CloudShell).")


# ------------------------------------------------------------------ 6.6: the app on EKS (ADR-042)
# Run by the aws-apply workflow with the apply role (GitHub OIDC, environment `aws-apply`).
# Nothing here prints a secret value: generated values go from a 0700 temp folder straight
# into Secrets Manager (`--secret-string file://`), and the folder is deleted.
SEED_PREFIX = "seed/"
# What `cashflow.demo.seed` reads (CASHFLOW_HOME=/seed in the Job): the synthetic corpus and
# the recorded section summaries (replay: no model call). Paths relative to the repo root.
SEED_INPUTS = [
    "corpus/master_data.json",
    "corpus/CORPUS.json",
    "corpus/odoo_seeds",
    "corpus/bank_statements",
    "corpus/disputes",
    "corpus/msas",
    "corpus/policies",
    "corpus/emails",
    "corpus/crm",
    "backend/tests/fixtures/llm/summarize_section",
]


def tf_output(root: str, name: str) -> Any:
    out = terraform(root, "output", "-json", "-no-color", name, capture=True).stdout
    return json.loads(out)


def mask(value: str) -> None:
    """GitHub Actions: never show this value in the log, even by accident."""
    if in_ci() and value and "\n" not in value:
        print(f"::add-mask::{value}", flush=True)


def gitops_values(out: Path) -> dict[str, Any]:
    """Terraform's gitops_values output -> `infra: {...}` (JSON is YAML) for the eks-demo
    root Application (scripts/argocd.py deploy --infra)."""
    init_backend("demo", account_id())
    infra = tf_output("demo", "gitops_values")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"infra": infra}, indent=2) + "\n", encoding="utf-8")
    print(f"gitops values -> {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}: app {infra['appUrl']}")
    return dict(infra)


def secret_has_value(name: str) -> bool:
    """Whether the secret holds a current value (describe only: the value is never read)."""
    meta = aws("secretsmanager", "describe-secret", "--secret-id", name)
    return any("AWSCURRENT" in stages for stages in (meta.get("VersionIdsToStages") or {}).values())


def put_secret(name: str, payload: dict[str, str], folder: Path) -> None:
    path = folder / "secret.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    os.chmod(path, 0o600)
    try:
        aws("secretsmanager", "put-secret-value", "--secret-id", name,
            "--secret-string", f"file://{path.as_posix()}")  # fmt: skip
    finally:
        path.unlink(missing_ok=True)
    print(f"secret {name}: new version written ({', '.join(sorted(payload))})")


def jwt_pair(folder: Path) -> dict[str, str]:
    """An ES256 key pair (P-256, PKCS#8 + SubjectPublicKeyInfo PEM), as `make keys` makes it."""
    openssl = shutil.which("openssl")
    if not openssl:
        sys.exit("openssl is not on PATH (the GitHub runner and CloudShell have it)")
    key, pub = folder / "jwt.pem", folder / "jwt.pub"
    for cmd in (
        [openssl, "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(key)],
        [openssl, "pkey", "-in", str(key), "-pubout", "-out", str(pub)],
    ):
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        if r.returncode != 0:
            sys.exit(f"openssl failed: {r.stderr.strip()[-300:]}")
    pair = {"jwt.pem": key.read_text(encoding="ascii"), "jwt.pub": pub.read_text(encoding="ascii")}
    key.unlink()
    pub.unlink()
    return pair


# 6.6 amendment (real systems on EKS): the GitHub environment secrets -> Secrets Manager.
# Salesforce: the sync app's login and its org's My Domain host (the contract tests' domain is
# the same org: SF_CONTRACT_DOMAIN). Gmail: our "Web application" OAuth client (the cloud's
# consent redirects to the app's own callback; the laptop's Desktop client can't), the Pub/Sub
# push service account and (optional) topic. The push AUDIENCE is not a secret any more: it is
# this session's <app URL>/webhooks/gmail (the app's ConfigMap, from Terraform's output).
SALESFORCE_SECRET = {"SF_CLIENT_ID": "SF_CLIENT_ID", "SF_CLIENT_SECRET": "SF_CLIENT_SECRET",
                     "SF_DOMAIN": "SF_CONTRACT_DOMAIN"}  # fmt: skip
GMAIL_SECRET = {
    "GMAIL_OAUTH_CLIENT_ID": "GMAIL_WEB_OAUTH_CLIENT_ID",
    "GMAIL_OAUTH_CLIENT_SECRET": "GMAIL_WEB_OAUTH_CLIENT_SECRET",
    "GMAIL_PUSH_SERVICE_ACCOUNT": "GMAIL_PUSH_SERVICE_ACCOUNT",
    "GMAIL_PUBSUB_TOPIC": "GMAIL_PUBSUB_TOPIC",
}


def from_environment(mapping: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """{secret key: value} for the environment variables that are set, + the names missing."""
    values, missing = {}, []
    for key, env in mapping.items():
        value = os.environ.get(env, "").strip()
        if value:
            values[key] = value
            mask(value)
        else:
            missing.append(env)
    return values, missing


def app_secrets(rotate: bool) -> None:
    """Fill <project>/demo/{app-env, jwt, demo, salesforce, gmail} (Terraform's containers):
      app-env  OPENROUTER_API_KEY (the GitHub environment secret, required), SSO_FLOW_KEY
               (32 random bytes; sealing the 10-minute SSO login cookie) - rewritten each run,
               the SSO key kept unless rotate; PLATFORM_BOOTSTRAP_TOKEN (6.6c: 32 random
               bytes, new each run; it creates the FIRST platform admin once and is refused
               after that, so a new one each run costs nothing; read it in CloudShell);
      jwt      a new ES256 key pair only when empty or rotate (a new pair signs everyone out);
      demo     DEMO_PASSWORD (the seed's users), only when empty or rotate;
      salesforce / gmail (6.6 amendment) what the GitHub environment has, rewritten each run;
               `{}` when it has none (External Secrets then builds empty Secrets: the seed
               says "CRM off", the app "no Google client": both visible, neither fatal).
    The public URL, KMS key, bucket and Region are NOT secrets: they reach the app's ConfigMap
    from Terraform's gitops_values through the root Application (ADR-042)."""
    import base64
    import secrets as pysecrets

    openrouter = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not openrouter:
        sys.exit(
            "OPENROUTER_API_KEY is empty: set it as a secret of the GitHub environment `aws-apply` "
            "(runbook docs/runbooks/aws.md section 10); the app runs LLM_MODE=live on OpenRouter"
        )
    prefix = f"{PROJECT}/demo"
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        os.chmod(folder, 0o700)
        sso = base64.b64encode(pysecrets.token_bytes(32)).decode()
        mask(sso)
        setup = pysecrets.token_urlsafe(32)  # 43 characters (the app needs 32+)
        mask(setup)
        put_secret(
            f"{prefix}/app-env",
            {"OPENROUTER_API_KEY": openrouter, "SSO_FLOW_KEY": sso, "PLATFORM_BOOTSTRAP_TOKEN": setup},
            folder,
        )
        if rotate or not secret_has_value(f"{prefix}/jwt"):
            put_secret(f"{prefix}/jwt", jwt_pair(folder), folder)
        else:
            print(f"secret {prefix}/jwt: kept (rotate=yes makes a new pair)")
        if rotate or not secret_has_value(f"{prefix}/demo"):
            password = pysecrets.token_urlsafe(18)  # 24 characters (policy: 15+)
            mask(password)
            put_secret(f"{prefix}/demo", {"DEMO_PASSWORD": password}, folder)
            print("the demo users' password: read it in CloudShell (runbook section 11), never in a log")
        else:
            print(f"secret {prefix}/demo: kept")
        for name, mapping in (("salesforce", SALESFORCE_SECRET), ("gmail", GMAIL_SECRET)):
            values, missing = from_environment(mapping)
            put_secret(f"{prefix}/{name}", values, folder)
            if missing:
                print(f"secret {prefix}/{name}: not set in the GitHub environment: {', '.join(missing)}")


def upload_seed(bucket: str) -> None:
    """The demo seed's inputs -> s3://<documents bucket>/seed/ (the seed Job fetches them).
    Synthetic data only (the corpus); SSE-KMS by the bucket default."""
    for rel in SEED_INPUTS:
        src = ROOT / rel
        if not src.exists():
            sys.exit(f"seed input missing: {rel}")
        dest = f"s3://{bucket}/{SEED_PREFIX}{rel}"
        if src.is_dir():
            run([aws_cli(), "s3", "sync", str(src), dest, "--delete", "--only-show-errors",
                 "--exclude", "*.py", "--region", REGION], timeout=600)  # fmt: skip
        else:
            run([aws_cli(), "s3", "cp", str(src), dest, "--only-show-errors", "--region", REGION], timeout=300)
    print(f"seed inputs uploaded to s3://{bucket}/{SEED_PREFIX}")


def cluster_exists(cluster: str) -> bool:
    r = subprocess.run([aws_cli(), "eks", "describe-cluster", "--name", cluster, "--region", REGION,
                        "--output", "json"], capture_output=True, text=True, timeout=AWS_TIMEOUT_S, check=False)  # fmt: skip
    return r.returncode == 0


def eks_access(cluster: str, cidrs: list[str]) -> None:
    """Set the EKS public endpoint's allowlist to exactly `cidrs` and wait until it applies."""
    cidrs = [c.strip() for c in cidrs if c.strip()]
    if not cidrs or any(c in ("0.0.0.0/0", "::/0") for c in cidrs):
        sys.exit("eks-access: one or more /32 (or narrower than /16) CIDRs, never 0.0.0.0/0")
    current = aws("eks", "describe-cluster", "--name", cluster)["cluster"]["resourcesVpcConfig"]
    if sorted(current.get("publicAccessCidrs") or []) == sorted(cidrs):
        print(f"EKS API allowlist already {cidrs}")
        return
    update = aws("eks", "update-cluster-config", "--name", cluster, "--resources-vpc-config",
                 f"endpointPublicAccess=true,endpointPrivateAccess=true,publicAccessCidrs={','.join(cidrs)}")["update"]  # fmt: skip
    deadline = utcnow() + timedelta(minutes=20)
    while True:
        status = aws("eks", "describe-update", "--name", cluster, "--update-id", update["id"])["update"]
        print(f"{utcnow():%H:%M:%S} endpoint update {status['status']}", flush=True)
        if status["status"] == "Successful":
            print(f"EKS API allowlist now {cidrs}")
            return
        if status["status"] in ("Failed", "Cancelled"):
            sys.exit(f"EKS endpoint update {status['status']}: {status.get('errors')}")
        if utcnow() > deadline:
            sys.exit("EKS endpoint update did not finish within 20 minutes")
        subprocess.run([sys.executable, "-c", "import time; time.sleep(20)"], check=False, timeout=30)


def sweep_volumes() -> int:
    """After `terraform destroy`: EBS volumes the EBS CSI driver made for this env (tagged by
    the gp3 StorageClass: project=cashflow, env=demo) and left `available` are deleted."""
    vols = aws("ec2", "describe-volumes", "--filters", f"Name=tag:project,Values={PROJECT}",
               "Name=tag:env,Values=demo", "Name=status,Values=available")["Volumes"]  # fmt: skip
    for v in vols:
        aws("ec2", "delete-volume", "--volume-id", v["VolumeId"])
        print(f"deleted leftover volume {v['VolumeId']} ({v['Size']} GB)")
    print(f"volume sweep: {len(vols)} leftover volume(s) deleted")
    return len(vols)


# ------------------------------------------------------------------ cost check (read-only)
EXPECTED_BOOTSTRAP_KEYS = 2


@dataclass
class Billable:
    kind: str
    ident: str
    note: str
    usd_month: float
    ours: bool
    env: str = ""


def tags_of(obj: dict[str, Any]) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in obj.get("Tags", []) or []}


def collect_billable() -> tuple[list[Billable], list[str]]:
    """Everything billable in the Region, ours (project=cashflow or a cashflow- name) and other
    projects', with a monthly estimate. Read-only: Describe / List calls only."""
    p = PRICES.get(REGION, PRICES["eu-north-1"])
    ipv4_month = p["public_ipv4_h"] * HOURS_PER_MONTH
    items: list[Billable] = []
    kept: list[str] = []

    for name in aws("eks", "list-clusters")["clusters"]:
        items.append(
            Billable(
                "EKS cluster",
                name,
                "",
                p["eks_cluster_h"] * HOURS_PER_MONTH,
                name.startswith(PROJECT),
            )
        )
    instance_state: dict[str, str] = {}
    for res in aws("ec2", "describe-instances", "--filters",
                   "Name=instance-state-name,Values=pending,running,stopping,stopped")["Reservations"]:  # fmt: skip
        for inst in res["Instances"]:
            tags = tags_of(inst)
            state = inst["State"]["Name"]
            instance_state[inst["InstanceId"]] = state
            ours = tags.get("project") == PROJECT
            key = inst["InstanceType"].replace("-", "_").replace(".", "_") + "_h"
            rate = p.get(key, 0.0) if state == "running" else 0.0
            note = f"{inst['InstanceType']} {state} {tags.get('Name', '')}".strip()
            env = tags.get("env", "")
            items.append(
                Billable(
                    "EC2 instance", inst["InstanceId"], note, rate * HOURS_PER_MONTH, ours, env
                )
            )
            # An auto-assigned public IPv4 (owner "amazon"); an Elastic IP is counted below.
            assoc = (inst.get("NetworkInterfaces") or [{}])[0].get("Association") or {}
            if state == "running" and assoc.get("IpOwnerId") == "amazon":
                items.append(
                    Billable(
                        "public IPv4 (instance)", inst["InstanceId"], "", ipv4_month, ours, env
                    )
                )
    for nat in aws(
        "ec2", "describe-nat-gateways", "--filter", "Name=state,Values=pending,available"
    )["NatGateways"]:
        ours = tags_of(nat).get("project") == PROJECT
        items.append(
            Billable("NAT gateway", nat["NatGatewayId"], "", p["nat_h"] * HOURS_PER_MONTH, ours)
        )
    for addr in aws("ec2", "describe-addresses")["Addresses"]:
        ours = tags_of(addr).get("project") == PROJECT
        env = tags_of(addr).get("env", "")
        bound = addr.get("InstanceId") or addr.get("NetworkInterfaceId")
        idle = not bound or instance_state.get(addr.get("InstanceId", ""), "running") != "running"
        note = f"{addr.get('PublicIp')} {'IDLE (unattached or on a stopped instance)' if idle else 'in use'}"
        items.append(
            Billable("Elastic IP", addr.get("AllocationId", "?"), note, ipv4_month, ours, env)
        )
    for vol in aws("ec2", "describe-volumes")["Volumes"]:
        ours = tags_of(vol).get("project") == PROJECT
        env = tags_of(vol).get("env", "")
        att = vol.get("Attachments") or []
        on = att[0]["InstanceId"] if att else ""
        state = "unattached" if not att else f"on {on} ({instance_state.get(on, '?')})"
        note = f"{vol['Size']} GB {vol['VolumeType']} {state}"
        items.append(
            Billable(
                "EBS volume", vol["VolumeId"], note, vol["Size"] * p["ebs_gp3_gb_month"], ours, env
            )
        )
    for snap in aws("ec2", "describe-snapshots", "--owner-ids", "self")["Snapshots"]:
        ours = tags_of(snap).get("project") == PROJECT
        note = f"{snap['VolumeSize']} GB (upper bound: snapshots are incremental)"
        items.append(Billable("EBS snapshot", snap["SnapshotId"], note,
                              snap["VolumeSize"] * p["ebs_snapshot_gb_month"], ours))  # fmt: skip
    for ep in aws("ec2", "describe-vpc-endpoints")["VpcEndpoints"]:
        if ep["VpcEndpointType"] != "Gateway" and ep["State"] not in ("deleted", "deleting"):
            items.append(Billable("VPC interface endpoint", ep["VpcEndpointId"], ep["ServiceName"], 0.0,
                                  tags_of(ep).get("project") == PROJECT))  # fmt: skip
    for lb in aws("elbv2", "describe-load-balancers")["LoadBalancers"]:
        items.append(Billable("Load balancer", lb["LoadBalancerName"], lb["Type"],
                              (p["alb_h"] + 2 * p["public_ipv4_h"]) * HOURS_PER_MONTH,
                              lb["LoadBalancerName"].startswith(PROJECT) or lb["LoadBalancerName"].startswith("k8s-")))  # fmt: skip
    for db in aws("rds", "describe-db-instances")["DBInstances"]:
        name = db["DBInstanceIdentifier"]
        note = f"{db['DBInstanceClass']} {db['DBInstanceStatus']} {db['AllocatedStorage']} GB"
        items.append(Billable("RDS instance", name, note, (p["rds_micro_h"] * HOURS_PER_MONTH
                              + db["AllocatedStorage"] * p["rds_gp3_gb_month"]), name.startswith(PROJECT)))  # fmt: skip
    for snap in aws("rds", "describe-db-snapshots", "--snapshot-type", "manual")["DBSnapshots"]:
        items.append(Billable("RDS manual snapshot", snap["DBSnapshotIdentifier"], f"{snap['AllocatedStorage']} GB",
                              0.0, snap["DBSnapshotIdentifier"].startswith(PROJECT)))  # fmt: skip
    for rg in aws("elasticache", "describe-replication-groups")["ReplicationGroups"]:
        items.append(Billable("ElastiCache", rg["ReplicationGroupId"], "", p["cache_micro_h"] * HOURS_PER_MONTH,
                              rg["ReplicationGroupId"].startswith(PROJECT)))  # fmt: skip
    for secret in aws("secretsmanager", "list-secrets")["SecretList"]:
        ours = secret["Name"].startswith(f"{PROJECT}/") or secret["Name"].startswith("rds!db-")
        items.append(
            Billable("Secrets Manager secret", secret["Name"], "", p["secret_month"], ours)
        )
    for group in aws("logs", "describe-log-groups")["logGroups"]:
        if group.get("storedBytes", 0) > 0 and PROJECT in group["logGroupName"]:
            items.append(
                Billable(
                    "CloudWatch log group",
                    group["logGroupName"],
                    f"{group['storedBytes']} bytes",
                    0.0,
                    True,
                )
            )
    customer_keys = 0
    for key in aws("kms", "list-keys")["Keys"]:
        meta = aws("kms", "describe-key", "--key-id", key["KeyId"])["KeyMetadata"]
        if meta["KeyManager"] == "CUSTOMER" and meta["KeyState"] == "Enabled":
            customer_keys += 1
    if customer_keys > EXPECTED_BOOTSTRAP_KEYS:
        items.append(Billable("KMS keys", f"{customer_keys} enabled", f"(bootstrap keeps {EXPECTED_BOOTSTRAP_KEYS})",
                              (customer_keys - EXPECTED_BOOTSTRAP_KEYS) * p["kms_key_month"], True))  # fmt: skip
    kept.append(
        f"{min(customer_keys, EXPECTED_BOOTSTRAP_KEYS)} KMS keys (bootstrap, $1/month each)"
    )
    for bucket in aws("s3api", "list-buckets", region=None)["Buckets"]:
        if bucket["Name"].startswith(f"{PROJECT}-tfstate-"):
            kept.append(f"state bucket {bucket['Name']}")
        else:
            items.append(
                Billable(
                    "S3 bucket",
                    bucket["Name"],
                    "(per GB stored)",
                    0.0,
                    bucket["Name"].startswith(PROJECT),
                )
            )
    kept.append(f"{len(aws('ecr', 'describe-repositories')['repositories'])} ECR repositories")
    kept.extend(
        f"Route 53 zone {z['Name']}"
        for z in aws("route53", "list-hosted-zones", region=None)["HostedZones"]
    )
    now = utcnow().strftime("%Y-%m-%dT%H:%MZ")
    tagged = aws(
        "resourcegroupstaggingapi",
        "get-resources",
        "--tag-filters",
        f"Key=project,Values={PROJECT}",
    )
    expired = [
        (res["ResourceARN"], tags["expires"])
        for res in tagged["ResourceTagMappingList"]
        for tags in [{t["Key"]: t["Value"] for t in res.get("Tags", [])}]
        if tags.get("expires") and tags["expires"] < now
    ]
    live = still_exists([arn for arn, _ in expired], aws)
    stale = 0
    for arn, expires in expired:
        if live[arn] is False:
            stale += 1  # deleted: only AWS's tag index still lists it (P3-17)
            continue
        note = expires if live[arn] else f"{expires} (existence not checked for this type)"
        items.append(Billable("past its expires tag", arn.split(":")[-1], note, 0.0, True))
    if stale:
        kept.append(
            f"{stale} stale tag records: deleted, checked one by one (AWS's tag index keeps"
            " deleted resources for a while)"
        )
    return items, kept


def _arn_parts(arn: str) -> tuple[str, str]:
    """`arn:aws:<service>:<region>:<account>:<resource>` -> (service, resource)."""
    parts = arn.split(":", 5)
    return (parts[2], parts[5]) if len(parts) == 6 else ("", arn)


# EC2 types checked by their own state (P3-17b): ARN kind -> (describe command, filter name,
# result key, states that mean "gone"). A row with no state field (a security-group rule)
# exists while it is listed.
_EC2_OWN_STATE: dict[str, tuple[str, str, str, frozenset[str]]] = {
    "natgateway": ("describe-nat-gateways", "nat-gateway-id", "NatGateways", frozenset({"deleted"})),
    "vpc-endpoint": (
        "describe-vpc-endpoints", "vpc-endpoint-id", "VpcEndpoints", frozenset({"deleted"})
    ),
    "security-group-rule": (
        "describe-security-group-rules",
        "security-group-rule-id",
        "SecurityGroupRules",
        frozenset(),
    ),
    "instance": ("describe-instances", "instance-id", "Reservations", frozenset({"terminated"})),
}  # fmt: skip


def _ec2_state(row: dict[str, Any]) -> str:
    """The lower-case state of one Describe row ('' when the type has none)."""
    if "Instances" in row:  # describe-instances returns reservations
        return " ".join(sorted({str(i["State"]["Name"]).lower() for i in row["Instances"]}))
    return str(row.get("State") or row.get("state") or "").lower()


def still_exists(arns: list[str], call: Any) -> dict[str, bool | None]:
    """For each tagged ARN: True = it exists, False = it is gone (only the Resource Groups
    Tagging API's index still lists it: AWS documents that deleted resources can stay in
    `get-resources` results for a while), None = a type we don't check (reported, to be safe).
    Read-only: Describe / List calls only, a few per run (`call` is `aws`, a fake in tests)."""
    found: dict[str, bool | None] = {}
    by_service: dict[str, list[tuple[str, str]]] = {}
    for arn in arns:
        service, resource = _arn_parts(arn)
        by_service.setdefault(service, []).append((arn, resource))
    for arn, resource in by_service.pop("ec2", []):
        kind, _, rid = resource.partition("/")
        rid = rid.split("/")[-1]
        own = _EC2_OWN_STATE.get(kind)
        if own is not None:
            # P3-17b (22 Dec 2026): `describe-tags` still answers for a NAT gateway, a VPC
            # endpoint or a security-group rule up to ~1 h after it was deleted, so right
            # after `down` they looked billable. Their own Describe call (a filter, so a
            # deleted one is an empty list, not an error) says what state they are in.
            command, flt, key, gone = own
            rows = call("ec2", command, "--filters", f"Name={flt},Values={rid}")[key]
            states = {_ec2_state(r) for r in rows}
            found[arn] = bool(rows) and not states <= gone
            continue
        # Other EC2 types: `describe-tags` answers only while the resource exists.
        tags = call("ec2", "describe-tags", "--filters", f"Name=resource-id,Values={rid}")["Tags"]
        found[arn] = bool(tags)
    eks = by_service.pop("eks", [])
    if eks:
        clusters = set(call("eks", "list-clusters")["clusters"])
        for arn, resource in eks:
            kind, _, rest = resource.partition("/")
            cluster = rest.split("/")[0]
            if kind == "cluster" or cluster not in clusters:
                found[arn] = cluster in clusters
            elif kind == "nodegroup":
                groups = call("eks", "list-nodegroups", "--cluster-name", cluster)["nodegroups"]
                found[arn] = rest.split("/")[1] in groups
            elif kind == "addon":
                addons = call("eks", "list-addons", "--cluster-name", cluster)["addons"]
                found[arn] = rest.split("/")[1] in addons
            else:
                found[arn] = None
    rds = by_service.pop("rds", [])
    if rds:
        names = {d["DBInstanceIdentifier"] for d in call("rds", "describe-db-instances")["DBInstances"]}
        for arn, resource in rds:
            kind, _, name = resource.partition(":")
            found[arn] = (name in names) if kind == "db" else None
    cache = by_service.pop("elasticache", [])
    if cache:
        groups = {
            g["ReplicationGroupId"]
            for g in call("elasticache", "describe-replication-groups")["ReplicationGroups"]
        }
        for arn, resource in cache:
            kind, _, name = resource.partition(":")
            found[arn] = (name in groups) if kind == "replicationgroup" else None
    secrets = by_service.pop("secretsmanager", [])
    if secrets:
        live = {x["ARN"] for x in call("secretsmanager", "list-secrets")["SecretList"]}
        for arn, _ in secrets:
            found[arn] = arn in live
    kms = by_service.pop("kms", [])
    if kms:  # list first: describe-key on a key past its deletion window is an error
        keys = {k["KeyArn"] for k in call("kms", "list-keys")["Keys"]}
        for arn, _ in kms:
            if arn not in keys:
                found[arn] = False
                continue
            meta = call("kms", "describe-key", "--key-id", arn)["KeyMetadata"]
            found[arn] = meta["KeyState"] not in ("PendingDeletion", "PendingReplicaDeletion")
    logs = by_service.pop("logs", [])
    if logs:
        groups = {g["logGroupName"] for g in call("logs", "describe-log-groups")["logGroups"]}
        for arn, resource in logs:
            found[arn] = resource.removeprefix("log-group:").removesuffix(":*") in groups
    elb = by_service.pop("elasticloadbalancing", [])
    if elb:
        lbs = {x["LoadBalancerArn"] for x in call("elbv2", "describe-load-balancers")["LoadBalancers"]}
        tgs = {x["TargetGroupArn"] for x in call("elbv2", "describe-target-groups")["TargetGroups"]}
        for arn, _ in elb:
            found[arn] = arn in lbs or arn in tgs
    for rest in by_service.values():
        for arn, _ in rest:
            found[arn] = None
    return found


def is_expected(item: Billable, judge_expected: bool) -> bool:
    """Ours and meant to exist between sessions (the judge box when it should be up)."""
    return item.ours and judge_expected and item.env == "judge"


def report(items: list[Billable], kept: list[str], judge_expected: bool) -> int:
    print(f"aws-cost-check ({REGION}, {utcnow():%Y-%m-%d %H:%M} UTC), read-only")
    print("Kept on purpose (bootstrap):")
    for line in kept:
        print(f"  ok   {line}")
    ours_bad = [i for i in items if i.ours and not is_expected(i, judge_expected)]
    ours_ok = [i for i in items if i.ours and is_expected(i, judge_expected)]
    others = [i for i in items if not i.ours]
    for title, group in (("Ours, expected (judge box)", ours_ok),
                         ("OURS, STILL BILLABLE (not expected after a destroy)", ours_bad),
                         ("Other projects in this account (the credit pays these too)", others)):  # fmt: skip
        if group:
            print(title + ":")
            for i in group:
                print(
                    f"  {'!!' if group is ours_bad else '--'}   {i.kind:<24} {i.ident:<26} ~${i.usd_month:7.2f}/mo  {i.note}"
                )
    burn = sum(i.usd_month for i in items) + sum(x.usd for x in bootstrap_monthly(with_zone=False))
    print(f"Burn rate now: ~${burn:.2f}/month (estimate; Billing -> Bills has the truth).")
    if others:
        idle = sum(i.usd_month for i in others)
        print(
            f"  of which other projects: ~${idle:.2f}/month. Release idle Elastic IPs and delete unused"
        )
        print("  volumes / snapshots of stopped projects if the credit should go to this one.")
    if not ours_bad:
        print("Nothing of ours is billable that shouldn't be.")
    return len(ours_bad)


def cost_check(judge_expected: bool) -> int:
    items, kept = collect_billable()
    return report(items, kept, judge_expected)


# ------------------------------------------------------------------ CI plan (read-only role)
def ci_plan(root: str) -> None:
    """`terraform plan` for the PR with the ci-plan role: never applies, never locks for long."""
    init_backend(root, account_id())
    extra = ["-var", f"region={REGION}", "-var", f"expires_at={expires_at(6)}"]
    if root == "demo":
        # A documentation address (TEST-NET-1): the plan's shape doesn't depend on it.
        extra += ["-var", 'api_allowed_cidrs=["192.0.2.1/32"]']
    plan_file = ROOT / "var" / "aws" / f"{root}-ci.tfplan"
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    terraform(root, "plan", "-input=false", "-no-color", "-lock-timeout=120s", f"-out={plan_file}", *extra,
              timeout=1800)  # fmt: skip
    shown = terraform(root, "show", "-no-color", str(plan_file), capture=True).stdout
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        body = shown if len(shown) < 60_000 else shown[:60_000] + "\n... (truncated)"
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"## terraform plan: infra/aws/envs/{root} ({REGION})\n\n```\n{body}\n```\n")
    print(shown[-3000:])


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="offline checks (CI + make tf-check)")
    est = sub.add_parser("estimate", help="print the expected costs")
    est.add_argument("--hours", type=float, default=6)
    est.add_argument("--sessions", type=int, default=4)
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
    cc = sub.add_parser("cost-check", help="read-only: what is billable now?")
    cc.add_argument("--judge-expected", action="store_true")
    plan = sub.add_parser("ci-plan")
    plan.add_argument("--env", choices=["demo", "judge"], default="demo")
    # 6.6 (ADR-042): the app on EKS (aws-apply workflow, apply role).
    gv = sub.add_parser("gitops-values", help="Terraform gitops_values -> infra values file")
    gv.add_argument("--out", default=str(ROOT / "var" / "aws" / "infra.json"))
    sec = sub.add_parser("app-secrets", help="fill <project>/demo/app-env, jwt, demo")
    sec.add_argument("--rotate", action="store_true", help="also a new JWT pair + demo password")
    sd = sub.add_parser("upload-seed", help="the demo seed's inputs -> s3://<documents>/seed/")
    sd.add_argument("--infra", default=str(ROOT / "var" / "aws" / "infra.json"))
    ea = sub.add_parser("eks-access", help="set the EKS public endpoint allowlist exactly")
    ea.add_argument("--cluster", default=f"{PROJECT}-demo")
    how = ea.add_mutually_exclusive_group(required=True)
    how.add_argument("--set", help="comma-separated CIDRs: exactly these")
    how.add_argument("--add", help="one CIDR added to the current list (the CI runner's /32)")
    how.add_argument("--remove", help="one CIDR removed from the current list")
    sub.add_parser("sweep-volumes", help="after destroy: delete leftover CSI volumes of the demo")
    args = parser.parse_args()

    if args.cmd == "check":
        check()
    elif args.cmd == "estimate":
        print_estimate(args.hours, args.sessions)
    elif args.cmd == "up":
        up(args.env, args.confirm, args.hours, args.cidr)
    elif args.cmd == "down":
        down(args.env, args.confirm)
    elif args.cmd == "cost-check":
        sys.exit(1 if cost_check(args.judge_expected) else 0)
    elif args.cmd == "ci-plan":
        ci_plan(args.env)
    elif args.cmd == "gitops-values":
        gitops_values(Path(args.out))
    elif args.cmd == "app-secrets":
        app_secrets(args.rotate)
    elif args.cmd == "upload-seed":
        upload_seed(json.loads(Path(args.infra).read_text(encoding="utf-8"))["infra"]["documentsBucket"])
    elif args.cmd == "eks-access":
        if not cluster_exists(args.cluster):
            print(f"no EKS cluster {args.cluster}: nothing to change")
            return
        now = aws("eks", "describe-cluster", "--name", args.cluster)["cluster"]["resourcesVpcConfig"]
        current = list(now.get("publicAccessCidrs") or [])
        if args.set:
            wanted = args.set.split(",")
        elif args.add:
            wanted = current + ([args.add] if args.add not in current else [])
        else:
            wanted = [c for c in current if c != args.remove]
        eks_access(args.cluster, wanted)
    elif args.cmd == "sweep-volumes":
        sweep_volumes()


if __name__ == "__main__":
    main()
