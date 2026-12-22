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
    """eu-north-1 (the project's Free plan account, 15 Dec 2026 prices). The session target
    moved from $2.50 (me-central-1, t4g) to $3.50 because the Free plan allows only x86
    *-flex types for nodes (ADR-041 amendment), not because a measurement failed.
    6.6 (ADR-042): the session runs the app too: two m7i-flex.large nodes (instead of
    c7i-flex.large + a Karpenter node), an internal ALB, CloudFront (free tier), more NAT
    traffic (the embedding model). The 6.6 shape keeps the $3.50 target; a Karpenter node on
    top (not installed in 6.6) is bounded separately."""
    m = load_script()
    assert m.REGION == "eu-north-1"
    assert sum(x.usd for x in m.bootstrap_monthly()) < 4.0
    assert m.session_cost(6) <= 3.50
    assert m.session_cost(6, karpenter_node=True) <= 4.00
    hourly = {x.item: x.usd for x in m.demo_hourly()}
    assert hourly["internal ALB (1 LCU)"] == pytest.approx(0.02394 + 0.0076)  # no public IPv4
    assert hourly["2 x m7i-flex.large nodes"] == pytest.approx(2 * 0.10175)
    judge = sum(x.usd for x in m.judge_hourly("m7i-flex.large"))
    assert judge == pytest.approx(0.10175 + 0.005 + 30 * 0.0836 / 730)
    hours, cost = m.judge_until(m.date(2027, 1, 4), "m7i-flex.large")
    assert hours == 123 * 24
    assert cost == pytest.approx(hours * judge)
    # The me-central-1 reading is kept for UAE customer accounts.
    assert m.price("eks_cluster_h", "me-central-1") == 0.10
    assert m.price("nat_h", "me-central-1") == 0.0528


def test_the_credit_covers_the_bootstrap_and_sessions_but_not_an_always_on_judge() -> None:
    """The number the owner decides on: $91 pays the bootstrap to 6 May and 4 sessions,
    but an always-on judge box (either Free-plan type) is several times over it."""
    m = load_script()
    rows = dict(m.credit_scenarios(4))
    left = rows["left for the judge box"]
    assert 50 < left < m.CREDIT_USD
    for itype in m.JUDGE_TYPES:
        assert rows[f"judge {itype} always on to {m.JUDGE_END}"] < -200


def test_instance_types_stay_within_the_free_plan() -> None:
    demo = (INFRA / "envs" / "demo" / "variables.tf").read_text(encoding="utf-8")
    judge = (INFRA / "envs" / "judge" / "variables.tf").read_text(encoding="utf-8")
    free = '["t3.micro", "t3.small", "t4g.micro", "t4g.small", "c7i-flex.large", "m7i-flex.large"]'
    assert demo.count(free) == 1 and judge.count(free) == 1
    assert 'default     = ["m7i-flex.large"]' in demo  # system nodes (6.6: + the app)
    assert 'default     = ["m7i-flex.large", "c7i-flex.large"]' in demo  # Karpenter
    assert re.search(r'variable "instance_type" \{.*?default\s*=\s*"m7i-flex.large"', judge, re.S)
    eks = (INFRA / "envs" / "demo" / "eks.tf").read_text(encoding="utf-8")
    assert 'ami_type        = "AL2023_x86_64_STANDARD"' in eks
    assert '"OnlyApprovedInstanceTypes"' in eks and "var.karpenter_instance_types" in eks
    envs = [p for p in (INFRA / "envs").rglob("*.t*") if ".terraform" not in p.parts]
    everything = "\n".join(p.read_text(encoding="utf-8") for p in envs)
    assert (
        "arm64" not in everything and "ARM_64" not in everything and "t4g.medium" not in everything
    )


def test_region_defaults_to_the_accounts_home_region() -> None:
    for root in ROOTS:
        text = (root / "variables.tf").read_text(encoding="utf-8")
        assert re.search(r'variable "region" \{.*?default\s*=\s*"eu-north-1"', text, re.S), root
        assert "me-central-1a" not in text  # AZs follow the Region
    boot = (INFRA / "bootstrap" / "variables.tf").read_text(encoding="utf-8")
    assert "default     = 91" in boot and "default     = [10, 40, 80]" in boot


def test_cloudshell_script_pins_the_same_terraform() -> None:
    script = (ROOT / "scripts" / "cloudshell_bootstrap.sh").read_text(encoding="utf-8")
    tools = (ROOT / "scripts" / "infra_tools.py").read_text(encoding="utf-8")
    assert 'TF_VERSION="1.17.2"' in script
    amd64 = re.search(r'TF_SHA256_AMD64="([0-9a-f]{64})"', script)
    assert amd64 and amd64.group(1) in tools  # the linux_amd64 sum of infra_tools.py
    assert (
        "sha256sum -c" in script
        and 'export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"' in script
    )
    assert "--confirm" in script and "aws_access_key" not in script.lower()


def test_apply_workflow_is_reviewed_main_only_and_phrase_gated() -> None:
    wf = (ROOT / ".github" / "workflows" / "aws-apply.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in wf and "push:" not in wf and "pull_request" not in wf
    assert "environment: aws-apply" in wf
    assert 'test "$GITHUB_REF" = "refs/heads/main"' in wf
    assert "yes-i-accept-charges" in wf and "yes-destroy" in wf
    assert "cancel-in-progress: false" in wf
    for line in wf.splitlines():
        if "uses:" in line:
            assert re.search(r"@[0-9a-f]{40}\b", line), line


def test_cost_check_separates_ours_from_other_projects(capsys: pytest.CaptureFixture[str]) -> None:
    m = load_script()
    items = [
        m.Billable("Elastic IP", "eipalloc-1", "203.0.113.9 in use", 3.65, True, "judge"),
        m.Billable("EC2 instance", "i-judge", "m7i-flex.large running", 74.28, True, "judge"),
        m.Billable("NAT gateway", "nat-1", "", 33.58, True, "demo"),
        m.Billable("Elastic IP", "eipalloc-2", "198.51.100.7 IDLE", 3.65, False, ""),
        m.Billable("EBS volume", "vol-9", "8 GB gp3 unattached", 0.67, False, ""),
    ]
    assert m.report(items, ["2 KMS keys"], judge_expected=True) == 1  # only the NAT is wrong
    out = capsys.readouterr().out
    assert "nat-1" in out.split("OURS, STILL BILLABLE")[1].split("Other projects")[0]
    assert "eipalloc-2" in out.split("Other projects")[1]
    assert "of which other projects: ~$4.32/month" in out
    assert m.report(items, [], judge_expected=False) == 3  # without the judge, its parts too


def test_expired_tag_records_are_checked_one_by_one() -> None:
    """P3-17: the tag index keeps deleted resources for a while; each one is looked up."""
    m = load_script()
    acct = "arn:aws:{}:eu-north-1:111122223333:{}"
    arns = {
        "vol_gone": acct.format("ec2", "volume/vol-0gone"),
        "sg_live": acct.format("ec2", "security-group/sg-0live"),
        "cluster_gone": acct.format("eks", "cluster/cashflow-demo"),
        "ng_gone": acct.format("eks", "nodegroup/cashflow-demo/system/abc"),
        "db_live": acct.format("rds", "db:cashflow-demo"),
        "key_gone": acct.format("kms", "key/1234"),
        "key_pending": acct.format("kms", "key/5678"),
        "log_gone": acct.format("logs", "log-group:/aws/eks/cashflow-demo/cluster"),
        "tg_gone": acct.format("elasticloadbalancing", "targetgroup/k8s-x/1"),
        "queue": acct.format("sqs", "cashflow-demo-interrupts"),
    }
    calls: list[tuple[str, ...]] = []

    def fake(*args: str, **_: object) -> Any:
        calls.append(args)
        if args[:2] == ("ec2", "describe-tags"):
            return {"Tags": [{"Key": "project"}] if "sg-0live" in args[-1] else []}
        answers: dict[tuple[str, str], Any] = {
            ("eks", "list-clusters"): {"clusters": []},
            ("rds", "describe-db-instances"): {
                "DBInstances": [{"DBInstanceIdentifier": "cashflow-demo"}]
            },
            ("kms", "list-keys"): {"Keys": [{"KeyArn": arns["key_pending"]}]},
            ("kms", "describe-key"): {"KeyMetadata": {"KeyState": "PendingDeletion"}},
            ("logs", "describe-log-groups"): {"logGroups": []},
            ("elbv2", "describe-load-balancers"): {"LoadBalancers": []},
            ("elbv2", "describe-target-groups"): {"TargetGroups": []},
        }
        return answers[args[0], args[1]]

    found = m.still_exists(list(arns.values()), fake)
    assert {name: found[arn] for name, arn in arns.items()} == {
        "vol_gone": False,
        "sg_live": True,
        "cluster_gone": False,
        "ng_gone": False,  # its cluster is gone: no list-nodegroups call (it would fail)
        "db_live": True,
        "key_gone": False,  # not even listed: no describe-key call (it would fail)
        "key_pending": False,
        "log_gone": False,
        "tg_gone": False,
        "queue": None,  # a type we don't check: still reported
    }
    assert not any(c[:2] == ("eks", "list-nodegroups") for c in calls)
    assert sum(c[:2] == ("kms", "describe-key") for c in calls) == 1


def test_just_deleted_ec2_items_are_checked_by_their_own_state() -> None:
    """P3-17b (cost-check 22 Dec, right after `down`): EC2 `describe-tags` still answered for
    a deleted NAT gateway, VPC endpoint and security-group rules, so they were listed as
    "past its expires tag". Those types are now looked up by their own state."""
    m = load_script()
    acct = "arn:aws:ec2:eu-north-1:111122223333:{}"
    arns = {
        "nat_deleted": acct.format("natgateway/nat-0gone"),
        "nat_live": acct.format("natgateway/nat-0live"),
        "vpce_deleted": acct.format("vpc-endpoint/vpce-0gone"),
        "sgr_gone": acct.format("security-group-rule/sgr-0gone"),
        "sgr_live": acct.format("security-group-rule/sgr-0live"),
        "i_terminated": acct.format("instance/i-0gone"),
        "i_running": acct.format("instance/i-0live"),
        "vol_live": acct.format("volume/vol-0live"),
    }
    calls: list[tuple[str, ...]] = []

    def fake(*args: str, **_: object) -> Any:
        calls.append(args)
        rid = args[-1].split("Values=")[-1]
        live = "live" in rid
        if args[1] == "describe-tags":  # answers even for deleted items: must not be used
            return {"Tags": [{"Key": "project"}]}
        if args[1] == "describe-nat-gateways":
            return {"NatGateways": [{"State": "available" if live else "deleted"}]}
        if args[1] == "describe-vpc-endpoints":
            return {"VpcEndpoints": [{"State": "deleted"}]}
        if args[1] == "describe-security-group-rules":
            return {"SecurityGroupRules": [{"SecurityGroupRuleId": rid}] if live else []}
        if args[1] == "describe-instances":
            state = "running" if live else "terminated"
            return {"Reservations": [{"Instances": [{"State": {"Name": state}}]}]}
        raise AssertionError(args)

    found = m.still_exists(list(arns.values()), fake)
    assert {name: found[arn] for name, arn in arns.items()} == {
        "nat_deleted": False,
        "nat_live": True,
        "vpce_deleted": False,
        "sgr_gone": False,
        "sgr_live": True,
        "i_terminated": False,
        "i_running": True,
        "vol_live": True,  # other EC2 types: describe-tags as before
    }
    tags_calls = [c for c in calls if c[1] == "describe-tags"]
    assert len(tags_calls) == 1 and "vol-0live" in tags_calls[0][-1]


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


# ------------------------------------------------------------------ 6.6: the app on EKS (ADR-042)
def test_seed_inputs_exist_and_are_synthetic_corpus_or_recordings() -> None:
    m = load_script()
    for rel in m.SEED_INPUTS:
        assert (ROOT / rel).exists(), rel
        assert rel.startswith(("corpus/", "backend/tests/fixtures/llm/")), rel


def test_the_runner_joins_the_eks_allowlist_only_next_to_yours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    m = load_script()
    monkeypatch.setattr(m, "ROOTS", {**m.ROOTS, "demo": ROOT / "var" / "no-such-dir"})
    monkeypatch.setenv("CASHFLOW_RUNNER_CIDR", "198.51.100.7/32")
    args = m.env_vars("demo", 1, "203.0.113.5/32")
    assert 'api_allowed_cidrs=["203.0.113.5/32", "198.51.100.7/32"]' in args
    monkeypatch.delenv("CASHFLOW_RUNNER_CIDR")
    assert 'api_allowed_cidrs=["203.0.113.5/32"]' in m.env_vars("demo", 1, "203.0.113.5/32")


def test_ingress_is_terraform_owned_and_private() -> None:
    """The ALB (internal), its target groups and CloudFront are Terraform's, so `down`
    destroys them; the ALB admits only CloudFront's origin-facing prefix list."""
    text = (INFRA / "envs" / "demo" / "ingress.tf").read_text(encoding="utf-8")
    assert "internal           = true" in text
    assert '"com.amazonaws.global.cloudfront.origin-facing"' in text
    assert 'resource "aws_cloudfront_vpc_origin" "app"' in text
    assert 'viewer_protocol_policy   = "redirect-to-https"' in text
    assert 'xff_header_processing_mode = "preserve"' in text
    # ALB / target group names <= 32 characters (AWS limit): "<project>-<env>-<suffix>".
    for suffix in ("app", "web", "mcp"):
        assert len(f"cashflow-demo-{suffix}") <= 32
    outputs = (INFRA / "envs" / "demo" / "outputs.tf").read_text(encoding="utf-8")
    assert 'output "gitops_values"' in outputs and 'output "app_url"' in outputs


def test_apply_role_may_manage_the_entrance_and_write_only_our_secrets() -> None:
    text = (INFRA / "bootstrap" / "iam_github.tf").read_text(encoding="utf-8")
    assert '"elasticloadbalancing:*", "cloudfront:*"' in text
    assert '"vpcorigin.cloudfront.amazonaws.com"' in text
    secrets = ":secretsmanager:${var.region}:${local.account_id}:secret:${var.project}/*"
    assert f'resources = ["arn:${{local.partition}}{secrets}"]' in text


def test_release_values_block_names_tag_and_digest_per_image() -> None:
    path = ROOT / "scripts" / "supply_chain.py"
    spec = importlib.util.spec_from_file_location("supply_chain", path)
    assert spec and spec.loader
    sc = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "scripts"))
    spec.loader.exec_module(sc)
    digest = "sha256:" + "a" * 64
    images = {
        n: {"repository": f"r/{n}", "tag": "abc", "digest": digest, "ref": f"r/{n}@{digest}"}
        for n in sc.EKS_IMAGES
    }
    text = sc.eks_values_text(images, "-----BEGIN PUBLIC KEY-----\nX\n-----END PUBLIC KEY-----")
    assert f'  backend: {{tag: "abc", digest: "{digest}"}}' in text
    assert f'  backendEmbed: {{tag: "abc", digest: "{digest}"}}' in text
    assert "r/" not in text.split("# deploy/signing")[0]  # no registry (account id) in Git
    assert "    -----BEGIN PUBLIC KEY-----" in text
