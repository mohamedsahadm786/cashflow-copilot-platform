#!/usr/bin/env bash
# 6.6 (ADR-042): print what a release changes in Git, for a small PR (CI never commits).
#
#   scripts/release_digests.sh <run-id>     the `release` run of ci.yml (gh run list -w ci.yml)
#   scripts/release_digests.sh              this checkout's var/supply-chain/ (inside the job)
#
# Prints the `image:` block for deploy/argocd/envs/eks-demo/cashflow.yaml (tag = the release
# commit, digest = what ECR holds, signed with awskms:///alias/cashflow-signing) and, from the
# same run, the KMS public key for deploy/signing/cosign-kms.pub and the image policy's
# values-eks-demo.yaml. Read-only: `gh run download` of the run's `release` artifact.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "${1:-}" != "" ]; then
  case "$1" in *[!0-9]*) echo "usage: $0 [<numeric run id>]" >&2; exit 2 ;; esac
  rm -rf var/supply-chain/images.json var/supply-chain/cosign-kms.pub
  mkdir -p var/supply-chain
  gh run download "$1" --name release --dir var/supply-chain
fi
test -f var/supply-chain/images.json || { echo "var/supply-chain/images.json is missing: give the release run id" >&2; exit 1; }
PY=python3
command -v "$PY" >/dev/null 2>&1 || PY=python
"$PY" scripts/supply_chain.py eks-values
