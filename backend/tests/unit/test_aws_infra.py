"""6.5 (ADR-041): the Terraform for AWS stays pinned, public-repo safe and within budget.

No cloud and no Terraform binary needed: these read the committed files and call the pure
functions of scripts/aws_infra.py. `make tf-check` (CI job `terraform`) runs the tools
themselves (fmt, validate, tflint, trivy).
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
INFRA = ROOT / "infra" / "aws"
ROOTS = [INFRA / "bootstrap", INFRA / "envs" / "demo", INFRA / "envs" / "judge"]
LBC_POLICY = INFRA / "envs" / "demo" / "policies" / "aws-load-balancer-controller-v3.7.0.json"
# sha256 of docs/install/iam_policy.json at kubernetes-sigs/aws-load-balancer-controller v3.7.0
LBC_POLICY_SHA256 = "0d028fc8a4e35db73618098b3f6b9bdd2941425fde8c0e054c4f89fc6d667bb8"


def load_script() -> Any:
    spec = importlib.util.spec_from_file_location("aws_infra", ROOT / "scripts" / "aws_infra.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["aws_infra"] = module  # dataclasses resolve annotations through it
    spec.loader.exec_module(module)
    return module


def committed_files() -> list[Path]:
    return [
        p
        for p in INFRA.rglob("*")
        if p.is_file() and ".terraform" not in p.parts and p.name != "backend.hcl"
    ]


def tf_files() -> list[Path]:
    return [p for p in committed_files() if p.suffix == ".tf"]


# ------------------------------------------------------------------ pins
def test_every_root_pins_terraform_and_the_aws_provider_exactly() -> None:
    for root in ROOTS:
        text = (root / "versions.tf").read_text(encoding="utf-8")
        assert 'required_version = "1.17.2"' in text, root
        assert re.search(r'source\s*=\s*"hashicorp/aws"\s*\n\s*version\s*=\s*"6\.74\.0"', text), (
            root
        )
        assert 'backend "s3" {}' in text, root


def test_no_version_ranges_in_our_terraform() -> None:
    for path in tf_files():
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.search(r'\bversion\s*=\s*"', line):
                assert not re.search(r'"\s*(~>|>=|>|<|!=)', line), f"{path}: {line.strip()}"


def test_modules_are_the_approved_versions() -> None:
    sources = {}
    for path in tf_files():
        text = path.read_text(encoding="utf-8")
        for src, ver in re.findall(
            r'source\s*=\s*"(terraform-aws-modules/[^"]+)"\s*\n\s*version\s*=\s*"([^"]+)"', text
        ):
            sources[src] = ver
    assert sources == {
        "terraform-aws-modules/vpc/aws": "6.9.0",
        "terraform-aws-modules/eks/aws": "21.30.2",
        "terraform-aws-modules/eks/aws//modules/karpenter": "21.30.2",
    }


def test_lock_files_carry_hashes_for_three_platforms() -> None:
    for root in ROOTS:
        lock = (root / ".terraform.lock.hcl").read_text(encoding="utf-8")
        blocks = re.findall(r'provider "([^"]+)" \{(.*?)\n\}', lock, re.S)
        assert blocks, root
        names = {name for name, _ in blocks}
        assert "registry.terraform.io/hashicorp/aws" in names
        for name, body in blocks:
            # one h1: per platform (linux_amd64, windows_amd64, darwin_arm64) + the zh: list
            assert body.count('"h1:') >= 3, f"{root.name}: {name}"
            assert body.count('"zh:') >= 3, f"{root.name}: {name}"
        assert 'version     = "6.74.0"' in lock


def test_lb_controller_policy_is_the_upstream_file_unchanged() -> None:
    assert hashlib.sha256(LBC_POLICY.read_bytes()).hexdigest() == LBC_POLICY_SHA256


# ------------------------------------------------------------------ public repository safety
def test_no_account_ids_emails_or_local_paths_are_committed() -> None:
    for path in committed_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for digits in re.findall(r"(?<![0-9A-Za-z])\d{12}(?![0-9A-Za-z])", text):
            assert digits == "000000000000", f"{path}: a 12-digit number (account id?) {digits}"
        for email in re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text):
            assert email.endswith("@example.com"), f"{path}: {email}"
        assert "C:\\Users" not in text and "/Users/" not in text, path


def test_per_account_values_are_git_ignored() -> None:
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (
        "terraform.tfvars",
        "*.auto.tfvars",
        "backend.hcl",
        "*_override.tf",
        "*.tfstate",
    ):
        assert pattern in ignore, pattern
    assert not any(p.name == "terraform.tfvars" for p in committed_files())


# ------------------------------------------------------------------ IAM shape
def test_every_env_role_has_the_project_prefix_and_the_boundary() -> None:
    """The CI apply role may only manage roles named cashflow-* that carry the workload
    boundary; a role without either would fail the first CI apply."""
    for env in ("demo", "judge"):
        text = "\n".join(p.read_text(encoding="utf-8") for p in (INFRA / "envs" / env).glob("*.tf"))
        for block in re.findall(r'resource "aws_iam_role" "[^"]+" \{(.*?)\n\}', text, re.S):
            assert re.search(r'name\s*=\s*"\$\{local\.name\}-', block), block
            assert "permissions_boundary" in block, block
        for name in re.findall(r'(?:iam_role_name|node_iam_role_name)\s*=\s*"([^"]+)"', text):
            assert name.startswith("${local.name}-"), name
        for flag in re.findall(
            r"(?:iam_role_permissions_boundary(?:_arn)?|node_iam_role_permissions_boundary)\s*=\s*(\S+)",
            text,
        ):
            assert flag == "local.boundary_arn", flag
    module = (INFRA / "modules" / "pod-identity-role" / "main.tf").read_text(encoding="utf-8")
    assert "permissions_boundary = var.permissions_boundary_arn" in module
    assert '"pods.eks.amazonaws.com"' in module


def test_ci_roles_trust_only_this_repository_and_the_right_refs() -> None:
    text = (INFRA / "bootstrap" / "iam_github.tf").read_text(encoding="utf-8")
    assert '"${local.repo_sub}:pull_request", "${local.repo_sub}:ref:refs/heads/main"' in text
    assert '"${local.repo_sub}:environment:${var.github_apply_environment}"' in text
    assert 'release = ["${local.repo_sub}:ref:refs/heads/main"]' in text
    assert '"${local.oidc_host}:aud"' in text and '"sts.amazonaws.com"' in text
    assert "StringLike" not in text  # exact subjects only, no wildcards


def test_no_secret_value_reaches_state_or_outputs() -> None:
    demo = "\n".join(p.read_text(encoding="utf-8") for p in (INFRA / "envs" / "demo").glob("*.tf"))
    assert "manage_master_user_password   = true" in demo
    assert "auth_token_wo " in demo and "secret_string_wo " in demo
    assert not re.search(r'\bresource "random_password"', demo)
    assert not re.search(r"\bauth_token\s*=", demo)
    for value in re.findall(r"\bpassword\s*=\s*(\S+)", demo):
        assert value.startswith("ephemeral."), value  # generated, write-only, never in state
    outputs = (INFRA / "envs" / "demo" / "outputs.tf").read_text(encoding="utf-8")
    assert "random_password" not in outputs and "secret_string" not in outputs


# ------------------------------------------------------------------ cost guards
def test_costs_meet_the_approved_targets() -> None:
    m = load_script()
    assert sum(line.usd_per_hour for line in m.bootstrap_monthly()) < 4.0
    assert m.session_cost(6) <= 2.50
    judge = sum(line.usd_per_hour for line in m.judge_hourly())
    assert judge == pytest.approx(0.0408 + 0.005 + 30 * 0.0968 / 730)
    hours, cost = m.judge_until(m.date(2027, 1, 4))
    assert hours == 123 * 24
    assert cost == pytest.approx(hours * judge)


def test_nothing_is_created_without_the_confirm_phrase(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    m = load_script()

    def no_cloud(*_: object, **__: object) -> None:
        raise AssertionError("the cloud was called before the CONFIRM check")

    monkeypatch.setattr(m, "account_id", no_cloud)
    monkeypatch.setattr(m, "terraform", no_cloud)
    for env in ("bootstrap", "demo", "judge"):
        for said in (None, "", "yes", "YES-I-ACCEPT-CHARGES"):
            with pytest.raises(SystemExit) as stop:
                m.up(env, said, 6, None)
            assert "REFUSED" in str(stop.value)
    assert "$" in capsys.readouterr().out  # the expected cost is printed before the refusal


def test_the_bootstrap_cannot_be_destroyed_by_the_script() -> None:
    m = load_script()
    with pytest.raises(SystemExit) as stop:
        m.down("bootstrap", "yes-destroy")
    assert "REFUSED" in str(stop.value)
    for name in ("main.tf", "kms.tf"):
        assert "prevent_destroy = true" in (INFRA / "bootstrap" / name).read_text(encoding="utf-8")
