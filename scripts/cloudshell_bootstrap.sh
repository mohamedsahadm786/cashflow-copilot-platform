#!/usr/bin/env bash
# The Terraform bootstrap from AWS CloudShell (6.5, ADR-041 amendment): no access keys
# anywhere. CloudShell already has the signed-in IAM user's short-lived credentials, the AWS
# CLI v2, git and python3; this script adds Terraform 1.17.2 (SHA-256 checked) and runs
# `scripts/aws_infra.py up --env bootstrap` with its guards (cost printed, CONFIRM phrase,
# root refused, plan saved then applied, state migrated into the bucket it creates).
#
#   curl -fsSLO https://raw.githubusercontent.com/<owner>/<repo>/main/scripts/cloudshell_bootstrap.sh
#   less cloudshell_bootstrap.sh                 # read it first
#   CONFIRM=yes-i-accept-charges REPO=<owner>/<repo> bash cloudshell_bootstrap.sh
#
# Asks for the budget e-mail at the prompt (never written to disk or committed).
set -euo pipefail

REGION="${REGION:-eu-north-1}"
REPO="${REPO:?set REPO=<owner>/<repo> (the GitHub repository; public)}"
REF="${REF:-main}"
TF_VERSION="1.17.2"
# releases.hashicorp.com/terraform/1.17.2/terraform_1.17.2_SHA256SUMS (read 10-15 Dec 2026)
TF_SHA256_AMD64="e6f16b2f0b137ee5729caa8c4e79a3bae4ee261acd198a1fcfa8584a6296605b"
TF_SHA256_ARM64="858e08c181a76b6b223e8c767a8e983922eebe2d062db949a2de66ce040c368c"

# CloudShell sets AWS_REGION to the console's Region: pin ours for every tool.
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION" CASHFLOW_AWS_REGION="$REGION"

echo "== who am I (must be the IAM admin user, not root)"
aws sts get-caller-identity --query Arn --output text

# $HOME (1 GB, persistent) keeps only the small checkout; Terraform's providers (~700 MB)
# go to /tmp (ephemeral, larger).
WORK="$HOME/cashflow-bootstrap"
BIN="$HOME/bin"
export TF_PLUGIN_CACHE_DIR="/tmp/tf-plugin-cache"
export TF_DATA_DIR="/tmp/tf-data-bootstrap"
mkdir -p "$BIN" "$TF_PLUGIN_CACHE_DIR"

case "$(uname -m)" in
  x86_64) ARCH=amd64; SUM="$TF_SHA256_AMD64" ;;
  aarch64) ARCH=arm64; SUM="$TF_SHA256_ARM64" ;;
  *) echo "unsupported CPU $(uname -m)"; exit 1 ;;
esac

if ! "$BIN/terraform" version 2>/dev/null | grep -q "v$TF_VERSION"; then
  echo "== terraform $TF_VERSION ($ARCH), checked by SHA-256"
  ZIP="/tmp/terraform_${TF_VERSION}_linux_${ARCH}.zip"
  curl --fail --silent --show-error --location --retry 3 --max-time 300 -o "$ZIP" \
    "https://releases.hashicorp.com/terraform/${TF_VERSION}/terraform_${TF_VERSION}_linux_${ARCH}.zip"
  if ! echo "$SUM  $ZIP" | sha256sum -c --status -; then
    echo "CHECKSUM MISMATCH for $ZIP (expected $SUM, got $(sha256sum "$ZIP" | cut -d' ' -f1)); nothing installed"
    rm -f "$ZIP"; exit 1
  fi
  python3 -c "import zipfile,sys; zipfile.ZipFile(sys.argv[1]).extract('terraform', sys.argv[2])" "$ZIP" "$BIN"
  chmod 0755 "$BIN/terraform"; rm -f "$ZIP"
fi
export TERRAFORM_BIN="$BIN/terraform"
"$TERRAFORM_BIN" version | head -1

echo "== the repository ($REPO @ $REF): only what the bootstrap needs"
if [ -f "$WORK/infra/aws/bootstrap/terraform.tfstate" ]; then
  echo "REFUSED: $WORK holds a local bootstrap state that was not migrated to S3 yet."
  echo "Finish it: cd $WORK && TERRAFORM_BIN=$BIN/terraform python3 scripts/aws_infra.py up --env bootstrap --confirm yes-i-accept-charges"
  exit 1
fi
rm -rf "$WORK"
git clone --quiet --depth 1 --branch "$REF" --filter=blob:none --sparse "https://github.com/$REPO.git" "$WORK"
git -C "$WORK" sparse-checkout set infra/aws scripts
echo "   commit $(git -C "$WORK" rev-parse --short HEAD)"

echo "== inputs (kept in this shell only)"
read -r -p "Budget alert e-mail: " EMAIL
export TF_VAR_github_repository="$REPO"
# GitHub's OIDC `sub` uses immutable IDs when the repo opts in (`use_immutable_subject`); pass the
# prefix from `gh api repos/<owner>/<name>/actions/oidc/customization/sub` -> sub_claim_prefix.
export TF_VAR_github_sub_prefix="${SUB_PREFIX:-}"
export TF_VAR_budget_alert_emails="[\"$EMAIL\"]"
# 6.6d (optional): the SES sender identity, kept between sessions (infra/aws/bootstrap/ses.tf).
# Give the SAME value on every re-run (SES_SENDER_EMAIL=... bash cloudshell_bootstrap.sh):
# without it the plan removes the identity. Unset = no SES identity.
export TF_VAR_ses_sender_email="${SES_SENDER_EMAIL:-}"
if [ -n "$TF_VAR_ses_sender_email" ]; then
  echo "   SES sender identity: kept (SES e-mails it a verification link the first time)"
fi

echo "== pre-flight: what this Region offers"
aws eks describe-cluster-versions --cluster-versions 1.37 --query "clusterVersions[0].[clusterVersion,versionStatus]" --output text \
  || echo "   (could not read EKS versions)"
aws rds describe-db-engine-versions --engine postgres --engine-version 18.7 --query "DBEngineVersions[0].EngineVersion" --output text \
  || echo "   (could not read RDS versions)"
aws elasticache describe-cache-engine-versions --engine valkey --query "CacheEngineVersions[].EngineVersion" --output text \
  || echo "   (could not read Valkey versions)"

cd "$WORK"
python3 scripts/aws_infra.py estimate --hours 6
python3 scripts/aws_infra.py up --env bootstrap --confirm "${CONFIRM:-}"

echo "== done. Next (runbook section 2): put the printed ci_role_arns into GitHub variables,"
echo "   create the environment aws-apply, and delete the local state copy if one was printed."
