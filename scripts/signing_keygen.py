# ruff: noqa: T201, S603  (a command-line tool: it prints, runs the pinned cosign)
"""Create the image-signing key pair (6.4, ADR-040; runbook docs/runbooks/supply-chain.md).

    uv run --no-project python scripts/signing_keygen.py            (make signing-keygen)
    uv run --no-project python scripts/signing_keygen.py --force    rotation: replace the key

What it does:
  1. `cosign generate-key-pair` (cosign v3.1.6 from var/tools, `make k8s-tools`) into the
     git-ignored folder var/signing/, encrypted with a random 32-byte password it writes next
     to it (var/signing/cosign.password, owner-only);
  2. copies the PUBLIC key to deploy/signing/cosign.pub and into the image policy's
     signing.publicKey (deploy/helm/image-policy/values.yaml): both are committed;
  3. prints the exact `gh secret set` commands that store the private key and its password as
     the GitHub Actions secrets COSIGN_PRIVATE_KEY / COSIGN_PASSWORD (read from the files,
     never typed on a command line), and what to do with the local copies afterwards.

It refuses to overwrite an existing key (local or committed) without --force: a new key makes
every image signed with the old one inadmissible once the policy changes (that is rotation;
follow the runbook).

The 6.5 seam (not built here): `cosign generate-key-pair --kms awskms:///alias/cashflow-signing`
creates the key inside AWS KMS (the private half never exists outside it) and prints its public
key; the policy then uses signing.kms instead of signing.publicKey.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import k8s_tools  # noqa: E402

VAR = ROOT / "var" / "signing"
PUB = ROOT / "deploy" / "signing" / "cosign.pub"
VALUES = ROOT / "deploy" / "helm" / "image-policy" / "values.yaml"
PUBLIC_KEY_LINE = re.compile(r"^(  publicKey:)[^\n]*\n((?:    [^\n]*\n)*)", re.MULTILINE)


def cosign() -> str:
    path = k8s_tools.exe(k8s_tools.os_name(), "cosign")
    if not path.exists():
        sys.exit("cosign is not in var/tools: run `make k8s-tools` first")
    return str(path)


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def owner_only(path: Path) -> None:
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def set_public_key(pem: str) -> None:
    """Replace `signing.publicKey` in values.yaml with the PEM as a YAML block scalar."""
    text = VALUES.read_text(encoding="utf-8")
    block = "  publicKey: |\n" + "".join(f"    {line}\n" for line in pem.strip().splitlines())
    new, count = PUBLIC_KEY_LINE.subn(lambda _: block, text, count=1)
    if count != 1:
        sys.exit(f"could not find `  publicKey:` under signing in {VALUES.relative_to(ROOT)}")
    VALUES.write_text(new, encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="replace an existing key (rotation)")
    args = parser.parse_args()

    key, password_file = VAR / "cosign.key", VAR / "cosign.password"
    existing = [p for p in (key, VAR / "cosign.pub", PUB) if p.exists()]
    if existing and not args.force:
        sys.exit(
            "a signing key already exists: "
            + ", ".join(str(p.relative_to(ROOT)) for p in existing)
            + "\nRefusing to overwrite it. Rotation is deliberate: read "
            "docs/runbooks/supply-chain.md ('Key rotation'), then run again with --force."
        )
    VAR.mkdir(parents=True, exist_ok=True)
    for p in (key, VAR / "cosign.pub", password_file):
        if p.exists():
            p.unlink()
    password = secrets.token_urlsafe(32)
    password_file.write_text(password, encoding="utf-8")
    owner_only(password_file)
    env = os.environ | {"COSIGN_PASSWORD": password}
    try:
        subprocess.run([cosign(), "generate-key-pair"], cwd=VAR, env=env, check=True, timeout=60,
                       capture_output=True, text=True)  # fmt: skip
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"cosign generate-key-pair failed: {exc}")
    owner_only(key)
    pem = (VAR / "cosign.pub").read_text(encoding="utf-8")
    if "BEGIN PUBLIC KEY" not in pem:
        sys.exit("cosign did not write a PEM public key")
    PUB.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(VAR / "cosign.pub", PUB)
    set_public_key(pem)

    print(f"""
Key pair created (ECDSA P-256, cosign {k8s_tools.COSIGN_VERSION}):
  private  {rel(key)}            (encrypted; NEVER commit, var/ is git-ignored)
  password {rel(password_file)}       (owner-only)
  public   {rel(PUB)}  and  {rel(VALUES)} signing.publicKey  (commit both)

1. Store the private half as GitHub Actions secrets (from the files: nothing on a command line):

     gh secret set COSIGN_PRIVATE_KEY < {rel(key)}
     gh secret set COSIGN_PASSWORD < {rel(password_file)}

2. Commit the public half (the cluster's trust root) on the branch that will run CI:

     git add {rel(PUB)} {rel(VALUES)}
     git commit -m "chore(signing): the image-signing public key"

3. Keep an offline backup of {rel(key)} + its password in your password manager (the only
   copy outside GitHub, which never shows a secret again), then delete the local files:

     rm {rel(key)} {rel(password_file)}

Verify any image by hand: cosign verify --key {rel(PUB)} --insecure-ignore-tlog=true <image@digest>
""")


if __name__ == "__main__":
    main()
