# ruff: noqa: T201, S603, S310  (a command-line tool: it prints, and runs the pinned tools it downloaded)
"""Download the pinned Kubernetes tools into var/tools/ and verify them (6.2a, ADR-037).

    make k8s-tools          (= uv run --no-project python scripts/k8s_tools.py)
    python scripts/k8s_tools.py --print-env     shell lines that put the tools first on PATH

Nothing is installed system-wide: every binary lands in the git-ignored `var/tools/<os>/`,
and Helm keeps its config, cache, data and plugins under `var/tools/<os>/helm-home/`, so the
laptop's own Helm (if any) is never touched. Every download is checked against the SHA-256
the project publishes (copied below from the official checksum files on 5 Dec 2026); a
mismatch deletes the file and stops. Every download is bounded (timeout + retries).

Windows (the laptop) and Linux (CI) amd64 only. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import platform
import shutil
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

HELM_VERSION = "v4.3.2"
KUBECTL_VERSION = "v1.37.2"
K3D_VERSION = "v5.9.0"
KUBECONFORM_VERSION = "v0.8.0"
HELM_UNITTEST_VERSION = "1.2.1"
# 6.4 (ADR-040): cosign v3.1.6 (25 Nov 2026; fixes 4 GHSAs), SHA-256 from cosign_checksums.txt.
COSIGN_VERSION = "v3.1.6"

TIMEOUT_S = 120
TRIES = 3


@dataclass(frozen=True)
class Asset:
    tool: str
    url: str
    sha256: str
    kind: str  # "bin" | "tar.gz" | "zip"
    member: str  # the file inside the archive ("" for a plain binary)


def assets(os_name: str) -> list[Asset]:
    """The pinned downloads for `os_name` ("windows" or "linux"); checksums from the
    projects' own files: get.helm.sh/*.sha256sum, dl.k8s.io/*.sha256, k3d checksums.txt,
    kubeconform CHECKSUMS, helm-unittest-checksum.sha, cosign_checksums.txt."""
    if os_name == "windows":
        return [
            Asset("helm", f"https://get.helm.sh/helm-{HELM_VERSION}-windows-amd64.zip",
                  "77c5c782aaef1abbfafe75b88412d2b6df8e4a36d14522273397f0d02c6ecc29", "zip",
                  "windows-amd64/helm.exe"),
            Asset("kubectl", f"https://dl.k8s.io/release/{KUBECTL_VERSION}/bin/windows/amd64/kubectl.exe",
                  "1691938f7de0e931969f9968c3601cf32d6b0d573573afb4ce471f3d28f51984", "bin", ""),
            Asset("k3d", f"https://github.com/k3d-io/k3d/releases/download/{K3D_VERSION}/k3d-windows-amd64.exe",
                  "49d0b9c796f5b8ba6f58a1dd5469e8b7b34bf9b6ce9078633eedb2789680a034", "bin", ""),
            Asset("kubeconform", f"https://github.com/yannh/kubeconform/releases/download/{KUBECONFORM_VERSION}/kubeconform-windows-amd64.zip",
                  "e3f56102bcf4f50b034a567e2482a1c5330799983ddd655952310211aef73d93", "zip",
                  "kubeconform.exe"),
            Asset("helm-unittest", f"https://github.com/helm-unittest/helm-unittest/releases/download/v{HELM_UNITTEST_VERSION}/helm-unittest-windows-amd64-{HELM_UNITTEST_VERSION}.tgz",
                  "25878995e493f68604d3b0976aa9b7ac6cdf154db7b98a61b589e834be7835c1", "plugin", ""),
            Asset("cosign", f"https://github.com/sigstore/cosign/releases/download/{COSIGN_VERSION}/cosign-windows-amd64.exe",
                  "0a5abb35f16b18266d6f3991cb69f8933c4449c1eafb475ae57bde554b273ddf", "bin", ""),
        ]  # fmt: skip
    if os_name == "linux":
        return [
            Asset("helm", f"https://get.helm.sh/helm-{HELM_VERSION}-linux-amd64.tar.gz",
                  "d1c0278d46beab79582d7e50f5b3dc206944ba8e577cde618513fd07daa53983", "tar.gz",
                  "linux-amd64/helm"),
            Asset("kubectl", f"https://dl.k8s.io/release/{KUBECTL_VERSION}/bin/linux/amd64/kubectl",
                  "c04487523e7aa7d1493f7808174c899db93d7a9cf57531420cd76b9bd415f8f4", "bin", ""),
            Asset("k3d", f"https://github.com/k3d-io/k3d/releases/download/{K3D_VERSION}/k3d-linux-amd64",
                  "06d8f25bc3a971c4eb29e0ff08429b180402db0f4dec838c9eac427e296800a0", "bin", ""),
            Asset("kubeconform", f"https://github.com/yannh/kubeconform/releases/download/{KUBECONFORM_VERSION}/kubeconform-linux-amd64.tar.gz",
                  "9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883", "tar.gz",
                  "kubeconform"),
            Asset("helm-unittest", f"https://github.com/helm-unittest/helm-unittest/releases/download/v{HELM_UNITTEST_VERSION}/helm-unittest-linux-amd64-{HELM_UNITTEST_VERSION}.tgz",
                  "48e86ecc1467b009630e5954375e5d8494139f73b466df5fe8c04fa45b634939", "plugin", ""),
            Asset("cosign", f"https://github.com/sigstore/cosign/releases/download/{COSIGN_VERSION}/cosign-linux-amd64",
                  "318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6", "bin", ""),
        ]  # fmt: skip
    raise SystemExit(f"k8s-tools: unsupported OS {os_name!r} (windows or linux, amd64)")


def os_name() -> str:
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise SystemExit(f"k8s-tools: unsupported CPU {platform.machine()} (amd64 only)")
    return "windows" if sys.platform == "win32" else "linux" if sys.platform == "linux" else "?"


def tools_dir(name: str) -> Path:
    return ROOT / "var" / "tools" / name


def exe(name: str, tool: str) -> Path:
    return tools_dir(name) / (f"{tool}.exe" if name == "windows" else tool)


def helm_env(name: str) -> dict[str, str]:
    """Helm's own folders, inside var/tools (never the user's ~/.config/helm)."""
    home = tools_dir(name) / "helm-home"
    return {
        "HELM_CONFIG_HOME": str(home / "config"),
        "HELM_CACHE_HOME": str(home / "cache"),
        "HELM_DATA_HOME": str(home / "data"),
        "HELM_PLUGINS": str(home / "plugins"),
    }


def download(url: str) -> bytes:
    last: Exception | None = None
    for attempt in range(1, TRIES + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "cashflow-k8s-tools"})
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                return bytes(response.read())
        except OSError as exc:  # URLError and timeouts are OSErrors
            last = exc
            print(f"  try {attempt}/{TRIES} failed: {type(exc).__name__}", flush=True)
            time.sleep(3 * attempt)
    raise SystemExit(f"k8s-tools: could not download {url}: {last}")


def verified(asset: Asset) -> bytes:
    data = download(asset.url)
    digest = hashlib.sha256(data).hexdigest()
    if digest != asset.sha256:
        raise SystemExit(
            f"k8s-tools: CHECKSUM MISMATCH for {asset.url}\n  expected {asset.sha256}\n"
            f"  got      {digest}\nNothing was written. Do not retry blindly: check the release."
        )
    return data


def extract(asset: Asset, data: bytes) -> bytes:
    if asset.kind == "bin":
        return data
    if asset.kind == "zip":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return z.read(asset.member)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        member = t.extractfile(asset.member)
        if member is None:
            raise SystemExit(f"k8s-tools: {asset.member} missing in {asset.url}")
        return member.read()


def install_plugin(name: str, data: bytes) -> Path:
    """helm-unittest as a Helm plugin: the release archive unpacked into HELM_PLUGINS
    (what `helm plugin install` does, without running its install hook's second download)."""
    target = Path(helm_env(name)["HELM_PLUGINS"]) / "unittest"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        for member in t.getmembers():
            if not member.isfile() or "/" in member.name.strip("./") or ".." in member.name:
                continue  # flat archive: refuse anything with a path
            extracted = t.extractfile(member)
            if extracted is None:
                continue
            out = target / Path(member.name).name
            out.write_bytes(extracted.read())
            if out.name.startswith("untt"):
                out.chmod(out.stat().st_mode | stat.S_IEXEC)
    return target


def stamp(name: str) -> Path:
    return tools_dir(name) / ".versions"


def wanted_stamp(name: str) -> str:
    return "\n".join(f"{a.tool} {a.sha256}" for a in assets(name)) + "\n"


def ensure(name: str, force: bool = False) -> None:
    folder = tools_dir(name)
    if not force and stamp(name).exists() and stamp(name).read_text() == wanted_stamp(name):
        print(f"k8s-tools: up to date in {folder.relative_to(ROOT)}")
        return
    folder.mkdir(parents=True, exist_ok=True)
    for asset in assets(name):
        print(f"k8s-tools: {asset.tool} <- {asset.url}", flush=True)
        data = verified(asset)
        if asset.kind == "plugin":
            install_plugin(name, data)
            continue
        out = exe(name, asset.tool)
        out.write_bytes(extract(asset, data))
        out.chmod(out.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    stamp(name).write_text(wanted_stamp(name))
    print(f"k8s-tools: verified and installed in {folder.relative_to(ROOT)}")


def show_versions(name: str) -> None:
    env = os.environ | helm_env(name)
    for cmd in (
        [str(exe(name, "helm")), "version", "--short"],
        [str(exe(name, "kubectl")), "version", "--client"],
        [str(exe(name, "k3d")), "version"],
        [str(exe(name, "kubeconform")), "-v"],
        [str(exe(name, "helm")), "plugin", "list"],
    ):
        out = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30, check=False)
        print("  " + (out.stdout or out.stderr).strip().replace("\n", "\n  "))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="download again")
    parser.add_argument("--print-env", action="store_true", help="print PATH/HELM_* lines")
    args = parser.parse_args()
    name = os_name()
    if args.print_env:
        sep = ";" if name == "windows" else ":"
        print(f"PATH={tools_dir(name)}{sep}{os.environ.get('PATH', '')}")
        for key, value in helm_env(name).items():
            print(f"{key}={value}")
        return
    ensure(name, args.force)
    show_versions(name)


if __name__ == "__main__":
    main()
