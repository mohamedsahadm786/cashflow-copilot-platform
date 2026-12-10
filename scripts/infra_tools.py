# ruff: noqa: T201, S603, S310  (a command-line tool: it prints, and runs the pinned tools it downloaded)
"""Download the pinned infrastructure tools into var/tools/ and verify them (6.5, ADR-041).

    make infra-tools          (= uv run --no-project python scripts/infra_tools.py)

terraform, tflint (+ the tflint AWS ruleset as a pre-installed plugin, so `tflint --init`
never downloads anything) and trivy (the same version CI's trivy-action runs). Nothing is
installed system-wide: every binary lands in the git-ignored `var/tools/<os>/`; the tflint
plugin in `var/tools/<os>/tflint-plugins/` (TFLINT_PLUGIN_DIR). Every download is checked
against the SHA-256 the project publishes (copied below from the official checksum files on
10 Dec 2026: releases.hashicorp.com *_SHA256SUMS, the GitHub release checksums.txt); a
mismatch writes nothing and stops. Every download is bounded (timeout + retries).

Windows (the laptop) and Linux (CI) amd64 only. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import platform
import stat
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Terraform 1.17.2 (releases.hashicorp.com); the AWS provider and the modules are pinned in
# each root's versions.tf + .terraform.lock.hcl, not here.
TERRAFORM_VERSION = "1.17.2"
# tflint v0.66.0 (8 Nov 2026) + tflint-ruleset-aws v0.50.0 (23 Oct 2026).
TFLINT_VERSION = "v0.66.0"
TFLINT_AWS_VERSION = "0.50.0"
# trivy v0.76.2 (5 Nov 2026): the version CI's trivy-action is told to run (ADR-036).
TRIVY_VERSION = "0.76.2"

TIMEOUT_S = 300
TRIES = 3


@dataclass(frozen=True)
class Asset:
    tool: str
    url: str
    sha256: str
    kind: str  # "zip" | "tar.gz"
    member: str  # the file inside the archive
    target: str  # where it lands, relative to var/tools/<os>/


def assets(os_name: str) -> list[Asset]:
    """The pinned downloads for `os_name` ("windows" or "linux")."""
    hc = "https://releases.hashicorp.com/terraform"
    tl = f"https://github.com/terraform-linters/tflint/releases/download/{TFLINT_VERSION}"
    ta = f"https://github.com/terraform-linters/tflint-ruleset-aws/releases/download/v{TFLINT_AWS_VERSION}"
    tv = f"https://github.com/aquasecurity/trivy/releases/download/v{TRIVY_VERSION}"
    plugin = f"tflint-plugins/github.com/terraform-linters/tflint-ruleset-aws/{TFLINT_AWS_VERSION}"
    if os_name == "windows":
        return [
            Asset("terraform", f"{hc}/{TERRAFORM_VERSION}/terraform_{TERRAFORM_VERSION}_windows_amd64.zip",
                  "2244b7a379ea8c4b224a2eab411b7288f41ef36316fca27ae4b51b1cf2a53024", "zip",
                  "terraform.exe", "terraform.exe"),
            Asset("tflint", f"{tl}/tflint_windows_amd64.zip",
                  "e3acd1d89c735ce6e09108c9277f26076ebeb385c1f77a73c1cbf1826ed626a7", "zip",
                  "tflint.exe", "tflint.exe"),
            Asset("tflint-ruleset-aws", f"{ta}/tflint-ruleset-aws_windows_amd64.zip",
                  "42cb38eeef91b13b2df1fd3432685fbbff7d0f8850248beab08b0b42567ae933", "zip",
                  "tflint-ruleset-aws.exe", f"{plugin}/tflint-ruleset-aws.exe"),
            Asset("trivy", f"{tv}/trivy_{TRIVY_VERSION}_windows-64bit.zip",
                  "691f737a7e5566a673c3a74dab9160552ec32101e953b659e5c77443d16dddb6", "zip",
                  "trivy.exe", "trivy.exe"),
        ]  # fmt: skip
    if os_name == "linux":
        return [
            Asset("terraform", f"{hc}/{TERRAFORM_VERSION}/terraform_{TERRAFORM_VERSION}_linux_amd64.zip",
                  "e6f16b2f0b137ee5729caa8c4e79a3bae4ee261acd198a1fcfa8584a6296605b", "zip",
                  "terraform", "terraform"),
            Asset("tflint", f"{tl}/tflint_linux_amd64.zip",
                  "22be11cadc25cd02401e94c0ccc91aa63467debb8485c2a755d98f4c0a9d1e2e", "zip",
                  "tflint", "tflint"),
            Asset("tflint-ruleset-aws", f"{ta}/tflint-ruleset-aws_linux_amd64.zip",
                  "cdd433fdbc0929e7b9f9709dd9e72237fdfe1fc235674445c284b1e4b94a5c26", "zip",
                  "tflint-ruleset-aws", f"{plugin}/tflint-ruleset-aws"),
            Asset("trivy", f"{tv}/trivy_{TRIVY_VERSION}_Linux-64bit.tar.gz",
                  "bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf", "tar.gz",
                  "trivy", "trivy"),
        ]  # fmt: skip
    raise SystemExit(f"infra-tools: unsupported OS {os_name!r} (windows or linux, amd64)")


def os_name() -> str:
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise SystemExit(f"infra-tools: unsupported CPU {platform.machine()} (amd64 only)")
    return "windows" if sys.platform == "win32" else "linux" if sys.platform == "linux" else "?"


def tools_dir(name: str) -> Path:
    return ROOT / "var" / "tools" / name


def download(url: str) -> bytes:
    last: Exception | None = None
    for attempt in range(1, TRIES + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "cashflow-infra-tools"})
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                return bytes(response.read())
        except OSError as exc:  # URLError and timeouts are OSErrors
            last = exc
            print(f"  try {attempt}/{TRIES} failed: {type(exc).__name__}", flush=True)
            time.sleep(3 * attempt)
    raise SystemExit(f"infra-tools: could not download {url}: {last}")


def verified(asset: Asset) -> bytes:
    data = download(asset.url)
    digest = hashlib.sha256(data).hexdigest()
    if digest != asset.sha256:
        raise SystemExit(
            f"infra-tools: CHECKSUM MISMATCH for {asset.url}\n  expected {asset.sha256}\n"
            f"  got      {digest}\nNothing was written. Do not retry blindly: check the release."
        )
    return data


def extract(asset: Asset, data: bytes) -> bytes:
    if asset.kind == "zip":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return z.read(asset.member)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        member = t.extractfile(asset.member)
        if member is None:
            raise SystemExit(f"infra-tools: {asset.member} missing in {asset.url}")
        return member.read()


def stamp(name: str) -> Path:
    return tools_dir(name) / ".infra-versions"


def wanted_stamp(name: str) -> str:
    return "\n".join(f"{a.tool} {a.sha256}" for a in assets(name)) + "\n"


def ensure(name: str, force: bool = False) -> None:
    folder = tools_dir(name)
    if not force and stamp(name).exists() and stamp(name).read_text() == wanted_stamp(name):
        print(f"infra-tools: up to date in {folder.relative_to(ROOT)}")
        return
    folder.mkdir(parents=True, exist_ok=True)
    for asset in assets(name):
        print(f"infra-tools: {asset.tool} <- {asset.url}", flush=True)
        out = folder / asset.target
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(extract(asset, verified(asset)))
        out.chmod(out.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    stamp(name).write_text(wanted_stamp(name))
    print(f"infra-tools: verified and installed in {folder.relative_to(ROOT)}")


def env(name: str) -> dict[str, str]:
    """PATH with the tools first, tflint's plugin folder, and Terraform's checkpoint
    (update check / telemetry) off."""
    sep = ";" if name == "windows" else ":"
    return {
        "PATH": f"{tools_dir(name)}{sep}{os.environ.get('PATH', '')}",
        "TFLINT_PLUGIN_DIR": str(tools_dir(name) / "tflint-plugins"),
        "CHECKPOINT_DISABLE": "1",
    }


def show_versions(name: str) -> None:
    environ = os.environ | env(name)
    suffix = ".exe" if name == "windows" else ""
    for cmd in (
        [str(tools_dir(name) / f"terraform{suffix}"), "version"],
        [str(tools_dir(name) / f"tflint{suffix}"), "--version"],
        [str(tools_dir(name) / f"trivy{suffix}"), "--version"],
    ):
        out = subprocess.run(cmd, env=environ, capture_output=True, text=True, timeout=30, check=False)
        first = (out.stdout or out.stderr).strip().splitlines()
        print("  " + (first[0] if first else f"{cmd[0]}: no output"))


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--force", action="store_true", help="download again")
    parser.add_argument("--print-env", action="store_true", help="print PATH / TFLINT_PLUGIN_DIR lines")
    args = parser.parse_args()
    name = os_name()
    if args.print_env:
        for key, value in env(name).items():
            print(f"{key}={value}")
        return
    ensure(name, args.force)
    show_versions(name)


if __name__ == "__main__":
    main()
