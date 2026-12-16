# ruff: noqa: T201, S603, S310, E501  (a command-line tool: it prints, runs cosign/docker/k3d, talks to a local registry)
"""Publish, sign, attest and verify our four images (6.4, ADR-040; runbook docs/runbooks/supply-chain.md).

    supply_chain.py registry-up       a local OCI registry (registry:3.1.2 by digest) as a k3d-managed
                                      registry, so the k3d cluster pulls from it (--registry-use)
    supply_chain.py push              docker push of the built images; their digests read back
                                      from the registry -> var/supply-chain/images.json
    supply_chain.py provenance        a SLSA v1 provenance predicate per image (CI only: it is made
                                      from the GitHub Actions run that built the image)
    supply_chain.py sign              cosign sign + attest (CycloneDX SBOM, SLSA provenance) by digest,
                                      with OUR key (COSIGN_PRIVATE_KEY / COSIGN_PASSWORD), no
                                      transparency log
    supply_chain.py verify            cosign verify + verify-attestation against
                                      deploy/signing/cosign.pub; the predicates' content checked
    supply_chain.py values            a values file for the app chart: our images by digest
    supply_chain.py ecr-push          6.6 (ADR-042): docker push of the built images to ECR, digests read
                                      back from ECR (aws ecr describe-images) -> images.json
    supply_chain.py eks-values        6.6: the block for deploy/argocd/envs/eks-demo/cashflow.yaml (tag +
                                      digest per image) and the KMS public key, printed for a small PR

The registry is known by ONE name everywhere a signature is made or checked:
`k3d-cashflow-registry:5000` (the k3d registry container's name, which the cluster's nodes and
Kyverno resolve on the k3d network; the runner's /etc/hosts maps it to 127.0.0.1). Docker pushes
to `localhost:5000` (Docker trusts the registry's CA through /etc/docker/certs.d/localhost:5000):
the same registry, the same bytes, so the digest is the same.

Signing never contacts the public Sigstore services: no Rekor upload, no Fulcio, no TUF
(`--tlog-upload=false --use-signing-config=false`). Signatures and attestations are cosign v3's
default storage: Sigstore bundles (v0.3) attached to the image as OCI 1.1 referrers (registry:3
serves the referrers API). Not the classic `.sig` / `.att` tags: Kyverno 1.20's ImageValidatingPolicy
refuses a classic ATTESTATION verified with `ctlog.insecureIgnoreTlog` (cosign reports "bundle not
verified" and Kyverno treats it as a failure for attestations, not for signatures: found with the
kyverno CLI, 9 Dec 2026; ADR-040). The 6.5 seam: the same commands with
`--key awskms:///alias/cashflow-signing` (and the policy's `key.kms`); nothing else changes.
Standard library only; every external command is bounded by a timeout.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import k8s_tools  # noqa: E402

VAR = ROOT / "var" / "supply-chain"
PUBLIC_KEY = ROOT / "deploy" / "signing" / "cosign.pub"
POLICY_VALUES = ROOT / "deploy" / "helm" / "image-policy" / "values.yaml"

# registry:3.1.2 (CNCF Distribution), by digest (6.4 plan, checked 9 Dec 2026).
REGISTRY_IMAGE = (
    "registry:3.1.2@sha256:82f6ff4a7f982960c8aa51617fea3aabc485df6e55cce80d22deb1de36f1bc3c"
)
REGISTRY_NAME = "cashflow-registry"  # k3d prefixes it: container k3d-cashflow-registry
REGISTRY_PORT = 5000
# Overridable for a test against another registry (both names must reach the same storage).
REF_HOST = os.environ.get("SUPPLY_CHAIN_REGISTRY", f"k3d-{REGISTRY_NAME}:{REGISTRY_PORT}")
PUSH_HOST = os.environ.get("SUPPLY_CHAIN_PUSH", f"localhost:{REGISTRY_PORT}")
API = os.environ.get("SUPPLY_CHAIN_API", f"https://127.0.0.1:{REGISTRY_PORT}")
# The registry serves TLS only, with a certificate from a CA made at run time (registry-up):
# Kyverno 1.20 reaches a plain-HTTP registry for the referrers LIST but fetches each referrer
# over HTTPS (verifier.go re-parses the reference without its insecure option), so with HTTP
# it found "no signatures" (CI run 48239734983). Every client trusts this CA explicitly:
# cosign --registry-cacert, Docker certs.d, containerd (registries.yaml), Kyverno (its CA
# bundle), urllib below. Nothing skips verification. A test registry on plain HTTP:
# SUPPLY_CHAIN_PLAIN_HTTP=1 (never in CI).
REGISTRY_DIR = VAR / "registry"
REGISTRY_CA = REGISTRY_DIR / "tls" / "ca.crt"
NODE_CA_PATH = "/etc/rancher/k3s/cashflow-registry-ca.crt"
PLAIN_HTTP = os.environ.get("SUPPLY_CHAIN_PLAIN_HTTP") == "1"
# 6.6: a registry with a publicly trusted certificate (ECR): no CA of ours to pass.
PUBLIC_TLS = os.environ.get("SUPPLY_CHAIN_PUBLIC_TLS") == "1"
KMS_PUBLIC_KEY = VAR / "cosign-kms.pub"
# The images the EKS environment runs (no Kafka Connect there: ADR-042).
EKS_IMAGES = ["cashflow-backend", "cashflow-backend-embed", "cashflow-web"]


def registry_tls_args() -> list[str]:
    """cosign's flags to reach the registry: trust our CA (never --allow-insecure-registry)."""
    if PLAIN_HTTP:
        return ["--allow-http-registry"]
    if PUBLIC_TLS:
        return []
    if not REGISTRY_CA.exists():
        sys.exit(
            f"{REGISTRY_CA.relative_to(ROOT)} is missing: run `supply_chain.py registry-up` first"
        )
    return ["--registry-cacert", str(REGISTRY_CA)]


# Our four images: the local build tag (make images / CI) and the Dockerfile it comes from.
IMAGES: dict[str, dict[str, str]] = {
    "cashflow-backend": {
        "local": "cashflow-backend:dev",
        "dockerfile": "backend/Dockerfile",
        "lock": "backend/uv.lock",
    },
    "cashflow-backend-embed": {
        "local": "cashflow-backend-embed:dev",
        "dockerfile": "backend/Dockerfile",
        "lock": "backend/uv.lock",
    },
    "cashflow-web": {
        "local": "cashflow-web:dev",
        "dockerfile": "frontend/Dockerfile",
        "lock": "frontend/package-lock.json",
    },
    "cashflow-connect": {
        "local": "cashflow-connect:dev",
        "dockerfile": "deploy/connect/Dockerfile",
        "lock": "",
    },
}
SBOM_TYPE = "https://cyclonedx.org/bom"  # cosign attest --type cyclonedx
PROVENANCE_TYPE = "https://slsa.dev/provenance/v1"  # cosign attest --type slsaprovenance1
BUILD_TYPE = "https://actions.github.io/buildtypes/workflow/v1"
# Kyverno reads at most 10,000,000 bytes of one attestation payload (--imageVerifyPayloadLimit);
# the DSSE envelope base64-encodes the statement (x 4/3). Fail here, with the size, long before.
MAX_SBOM_BYTES = 6_000_000
# No public transparency log, no TUF (module docstring); bundles as OCI referrers (the default).
NO_TLOG = ["--tlog-upload=false", "--use-signing-config=false"]
MANIFEST_TYPES = ", ".join(
    [
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    ]
)


# ------------------------------------------------------------------ helpers
def run(cmd: Sequence[str], *, timeout: float = 300, capture: bool = False, check: bool = True,
        env: dict[str, str] | None = None, echo: bool = True, cwd: str | None = None) -> subprocess.CompletedProcess[str]:  # fmt: skip
    shown = " ".join(cmd)
    if echo:
        print(f"$ {shown}", flush=True)
    try:
        result = subprocess.run(list(cmd), text=True, capture_output=capture, timeout=timeout,
                                check=False, env=env, cwd=cwd)  # fmt: skip
    except subprocess.TimeoutExpired:
        sys.exit(f"timed out after {timeout:.0f} s: {shown}")
    if check and result.returncode != 0:
        if capture:
            sys.stderr.write(result.stdout + result.stderr)
        sys.exit(f"failed ({result.returncode}): {shown}")
    return result


def cosign() -> str:
    """cosign v3.1.6: var/tools (make k8s-tools, SHA-256 verified) first, else PATH (CI's
    sigstore/cosign-installer, pinned to the same release)."""
    local = k8s_tools.exe(k8s_tools.os_name(), "cosign")
    if local.exists():
        return str(local)
    found = shutil.which("cosign")
    if not found:
        sys.exit("cosign not found: run `make k8s-tools` (var/tools) or install cosign v3.1.6")
    return found


def k3d_bin() -> str:
    path = k8s_tools.exe(k8s_tools.os_name(), "k3d")
    if not path.exists():
        sys.exit("k3d is not in var/tools: run `make k8s-tools` first")
    return str(path)


def http(
    url: str, method: str = "GET", accept: str = MANIFEST_TYPES, timeout: float = 30
) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(
        url, method=method, headers={"Accept": accept, "User-Agent": "cashflow-supply-chain"}
    )
    context = None
    if url.startswith("https://"):
        if not REGISTRY_CA.exists():
            sys.exit(
                f"{REGISTRY_CA.relative_to(ROOT)} is missing: run `supply_chain.py registry-up` first"
            )
        context = ssl.create_default_context(cafile=str(REGISTRY_CA))
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def registry_digest(repo: str, ref: str) -> str:
    """The manifest digest the registry serves for repo:ref (the bytes Kubernetes will pull)."""
    status, headers, body = http(f"{API}/v2/{repo}/manifests/{ref}", method="GET")
    if status != 200:
        sys.exit(f"registry: {repo}:{ref} -> HTTP {status}: {body[:200]!r}")
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    served = {k.lower(): v for k, v in headers.items()}.get("docker-content-digest", digest)
    if served != digest:
        sys.exit(
            f"registry: {repo}:{ref}: Docker-Content-Digest {served} != sha256 of the body {digest}"
        )
    return digest


def wait_registry(timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if http(f"{API}/v2/", timeout=5)[0] == 200:
                print(f"ok: registry answers at {API}/v2/")
                return
        except OSError:
            pass
        if time.monotonic() > deadline:
            sys.exit(f"the registry did not answer at {API}/v2/ within {timeout:.0f} s")
        time.sleep(2)


def resolvable(host: str) -> None:
    name = host.rsplit(":", 1)[0]
    try:
        socket.gethostbyname(name)
    except OSError:
        sys.exit(
            f"{name} does not resolve on this machine. cosign must reach the registry under the "
            f"name the cluster uses (the signature records it): add `127.0.0.1 {name}` to the hosts "
            "file (CI does: .github/workflows/ci.yml job supply-chain), or set SUPPLY_CHAIN_REGISTRY."
        )


def load_images() -> dict[str, dict[str, str]]:
    path = VAR / "images.json"
    if not path.exists():
        sys.exit(f"{path.relative_to(ROOT)} is missing: run `supply_chain.py push` first")
    data: dict[str, dict[str, str]] = json.loads(path.read_text(encoding="utf-8"))
    return data


def selected(names: str | None) -> list[str]:
    if not names:
        return list(IMAGES)
    picked = [n.strip() for n in names.split(",") if n.strip()]
    unknown = [n for n in picked if n not in IMAGES]
    if unknown:
        sys.exit(f"unknown image(s) {unknown}; known: {list(IMAGES)}")
    return picked


def policy_values() -> dict[str, Any]:
    """deploy/helm/image-policy/values.yaml, read without PyYAML: the two keys we need are
    plain scalars (`builderId:`) and a block scalar (`publicKey: |`)."""
    text = POLICY_VALUES.read_text(encoding="utf-8")
    builder = re.search(r"^\s*builderId:\s*\"?([^\"\n]+)\"?\s*$", text, re.MULTILINE)
    return {"builderId": builder.group(1).strip() if builder else ""}


# ------------------------------------------------------------------ registry-up
def find_openssl() -> str:
    found = shutil.which("openssl")
    if found is None and os.name == "nt":
        for base in (
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            candidate = Path(base) / "Git" / "usr" / "bin" / "openssl.exe"
            if base and candidate.is_file():
                return str(candidate)
    if found is None:
        sys.exit("openssl not found (Git for Windows ships one; Linux: install openssl)")
    return found


def registry_tls() -> None:
    """A throwaway CA (30 days) and the registry's certificate for every name a client uses:
    k3d-cashflow-registry (cosign, the nodes, Kyverno), localhost and 127.0.0.1 (Docker push,
    this script). Private keys stay in var/ (git-ignored) and in the registry container."""
    tls = REGISTRY_DIR / "tls"
    if (tls / "registry.crt").exists():
        return
    tls.mkdir(parents=True, exist_ok=True)
    openssl = find_openssl()
    (tls / "ca.cnf").write_text(
        "[req]\ndistinguished_name = dn\nprompt = no\nx509_extensions = v3_ca\n"
        "[dn]\nCN = Cashflow Copilot CI registry CA\n"
        "[v3_ca]\nbasicConstraints = critical,CA:TRUE\nkeyUsage = critical,keyCertSign,cRLSign\n"
        "subjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid:always\n",
        encoding="ascii",
    )
    (tls / "san.ext").write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        f"extendedKeyUsage=serverAuth\nsubjectAltName=DNS:k3d-{REGISTRY_NAME},DNS:localhost,IP:127.0.0.1\n"
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n",
        encoding="ascii",
    )
    t = str(tls)
    run([openssl, "req", "-x509", "-new", "-config", f"{t}/ca.cnf", "-newkey", "ec", "-pkeyopt",
         "ec_paramgen_curve:P-256", "-nodes", "-keyout", f"{t}/ca.key", "-out", f"{t}/ca.crt", "-days", "30"],
        timeout=60, capture=True)  # fmt: skip
    run([openssl, "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
         "-keyout", f"{t}/registry.key", "-out", f"{t}/registry.csr", "-subj", f"/CN=k3d-{REGISTRY_NAME}"],
        timeout=60, capture=True)  # fmt: skip
    run([openssl, "x509", "-req", "-in", f"{t}/registry.csr", "-CA", f"{t}/ca.crt", "-CAkey", f"{t}/ca.key",
         "-CAcreateserial", "-out", f"{t}/registry.crt", "-days", "30", "-extfile", f"{t}/san.ext"],
        timeout=60, capture=True)  # fmt: skip
    # The registry's own configuration (CNCF Distribution 3 reads /etc/distribution/config.yml).
    (REGISTRY_DIR / "config.yml").write_text(
        "version: 0.1\nlog:\n  level: info\nstorage:\n  filesystem:\n    rootdirectory: /var/lib/registry\n"
        "http:\n  addr: :5000\n  tls:\n    certificate: /etc/distribution/tls/registry.crt\n"
        "    key: /etc/distribution/tls/registry.key\n",
        encoding="ascii",
    )
    # The k3s nodes: pull from the registry over TLS, trusting this CA (k3d mounts the file;
    # this overrides the http:// endpoint k3d's --registry-use would write).
    (REGISTRY_DIR / "registries.yaml").write_text(
        f'mirrors:\n  "{REF_HOST}":\n    endpoint:\n      - "https://{REF_HOST}"\n'
        f'configs:\n  "{REF_HOST}":\n    tls:\n      ca_file: "{NODE_CA_PATH}"\n',
        encoding="ascii",
    )
    print(
        f"ok: registry CA + certificate in {tls.relative_to(ROOT)} (SAN k3d-{REGISTRY_NAME}, localhost, 127.0.0.1)"
    )


def cmd_registry_up(_: argparse.Namespace) -> None:
    """A k3d-managed registry container (k3d-cashflow-registry), loopback only, TLS only:
    `k3d cluster create --registry-use` connects it to the cluster's network (and CoreDNS);
    --registry-config + a mounted CA make the nodes pull over verified TLS."""
    registry_tls()
    out = run([k3d_bin(), "registry", "list", "-o", "json"], capture=True, timeout=60).stdout
    names = {r.get("name") for r in json.loads(out or "[]")}
    if f"k3d-{REGISTRY_NAME}" in names:
        print(f"registry k3d-{REGISTRY_NAME} exists")
    else:
        run([k3d_bin(), "registry", "create", REGISTRY_NAME, "--image", REGISTRY_IMAGE,
             "--port", f"127.0.0.1:{REGISTRY_PORT}", "--no-help",
             "--volume", f"{REGISTRY_DIR.resolve().as_posix()}:/etc/distribution"], timeout=180)  # fmt: skip
    wait_registry()


# ------------------------------------------------------------------ push
def cmd_push(args: argparse.Namespace) -> None:
    VAR.mkdir(parents=True, exist_ok=True)
    tag = args.tag
    result: dict[str, dict[str, str]] = {}
    wait_registry()
    for name in selected(args.images):
        local = IMAGES[name]["local"]
        if (
            run(
                ["docker", "image", "inspect", local],
                capture=True,
                check=False,
                timeout=60,
                echo=False,
            ).returncode
            != 0
        ):
            sys.exit(f"{local} is not built (make images / the CI build step)")
        pushed = f"{PUSH_HOST}/{name}:{tag}"
        run(["docker", "tag", local, pushed], timeout=60)
        for attempt in (1, 2, 3):
            r = run(["docker", "push", pushed], timeout=900, check=False)
            if r.returncode == 0:
                break
            print(f"push of {pushed} failed (attempt {attempt}/3)", flush=True)
            if attempt == 3:
                sys.exit(f"docker push {pushed} failed 3 times")
            time.sleep(5 * attempt)
        digest = registry_digest(name, tag)
        result[name] = {"repository": f"{REF_HOST}/{name}", "tag": tag, "digest": digest,
                        "ref": f"{REF_HOST}/{name}@{digest}"}  # fmt: skip
        print(f"ok: {name} -> {result[name]['ref']}")
    (VAR / "images.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    github_output({k.replace("cashflow-", ""): v["ref"] for k, v in result.items()})


def github_output(values: dict[str, str]) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            for k, v in values.items():
                fh.write(f"{k}={v}\n")


# ------------------------------------------------------------------ provenance
def dockerfile_materials(dockerfile: Path) -> list[dict[str, Any]]:
    """Every pinned input a Dockerfile names: base images (FROM / COPY --from by digest) and
    downloads (ADD --checksum=sha256:... <url>)."""
    text = dockerfile.read_text(encoding="utf-8").replace("\\\n", " ")
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in re.finditer(r"(?:^FROM\s+|--from=)(\S+@sha256:([0-9a-f]{64}))", text, re.MULTILINE):
        ref, digest = m.group(1), m.group(2)
        if ref not in seen:
            seen.add(ref)
            found.append({"uri": f"docker://{ref.split('@')[0]}", "digest": {"sha256": digest},
                          "name": "base image"})  # fmt: skip
    for m in re.finditer(r"^ADD\s+--checksum=sha256:([0-9a-f]{64})\s+(\S+)", text, re.MULTILINE):
        found.append({"uri": m.group(2), "digest": {"sha256": m.group(1)}, "name": "download"})
    return found


def file_material(path: str) -> list[dict[str, Any]]:
    if not path:
        return []
    data = (ROOT / path).read_bytes()
    return [
        {
            "uri": f"file:{path}",
            "digest": {"sha256": hashlib.sha256(data).hexdigest()},
            "name": "lockfile",
        }
    ]


def ci_context() -> dict[str, str]:
    need = ["GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_WORKFLOW_REF", "GITHUB_SHA", "GITHUB_REF",
            "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_EVENT_NAME"]  # fmt: skip
    missing = [k for k in need if not os.environ.get(k)]
    if os.environ.get("GITHUB_ACTIONS") != "true" or missing:
        sys.exit(
            "provenance is made only inside GitHub Actions (it describes the CI run that built the "
            f"image); missing: {missing or ['GITHUB_ACTIONS=true']}. A laptop build is unsigned by design."
        )
    return {k: os.environ[k] for k in need} | {
        "RUNNER_ENVIRONMENT": os.environ.get("RUNNER_ENVIRONMENT", ""),
        "GITHUB_REPOSITORY_ID": os.environ.get("GITHUB_REPOSITORY_ID", ""),
        "GITHUB_REPOSITORY_OWNER_ID": os.environ.get("GITHUB_REPOSITORY_OWNER_ID", ""),
    }


def builder_id(ctx: dict[str, str]) -> str:
    """The workflow file that built and signed the image, without the ref (the ref is in
    externalParameters; the policy may restrict it): https://github.com/o/r/.github/workflows/ci.yml"""
    return f"{ctx['GITHUB_SERVER_URL']}/{ctx['GITHUB_WORKFLOW_REF'].split('@', 1)[0]}"


def provenance(
    name: str, image: dict[str, str], ctx: dict[str, str], started: str
) -> dict[str, Any]:
    spec = IMAGES[name]
    repo_url = f"{ctx['GITHUB_SERVER_URL']}/{ctx['GITHUB_REPOSITORY']}"
    workflow_path = ctx["GITHUB_WORKFLOW_REF"].split("@", 1)[0].split("/", 2)[2]
    return {
        "buildDefinition": {
            "buildType": BUILD_TYPE,
            "externalParameters": {
                "workflow": {
                    "ref": ctx["GITHUB_REF"],
                    "repository": repo_url,
                    "path": workflow_path,
                },
                "image": {
                    "name": name,
                    "dockerfile": spec["dockerfile"],
                    "target": {
                        "cashflow-backend": "runtime",
                        "cashflow-backend-embed": "runtime-embed",
                    }.get(name, ""),
                },
            },
            "internalParameters": {
                "github": {
                    "event_name": ctx["GITHUB_EVENT_NAME"],
                    "repository_id": ctx["GITHUB_REPOSITORY_ID"],
                    "repository_owner_id": ctx["GITHUB_REPOSITORY_OWNER_ID"],
                    "runner_environment": ctx["RUNNER_ENVIRONMENT"],
                }
            },
            "resolvedDependencies": [
                {
                    "uri": f"git+{repo_url}@{ctx['GITHUB_REF']}",
                    "digest": {"gitCommit": ctx["GITHUB_SHA"]},
                },
                *dockerfile_materials(ROOT / spec["dockerfile"]),
                *file_material(spec["lock"]),
            ],
        },
        "runDetails": {
            "builder": {"id": builder_id(ctx)},
            "metadata": {
                "invocationId": f"{repo_url}/actions/runs/{ctx['GITHUB_RUN_ID']}/attempts/{ctx['GITHUB_RUN_ATTEMPT']}",
                "startedOn": started,
                "finishedOn": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            "byproducts": [
                {
                    "name": "image",
                    "uri": image["ref"],
                    "digest": {"sha256": image["digest"].removeprefix("sha256:")},
                }
            ],
        },
    }


def cmd_provenance(args: argparse.Namespace) -> None:
    ctx = ci_context()
    expected = policy_values()["builderId"]
    actual = builder_id(ctx)
    if actual != expected:
        sys.exit(
            f"builder id mismatch: this run is {actual}, the image policy expects {expected} "
            "(deploy/helm/image-policy/values.yaml provenance.builderId). After a repository rename "
            "or a workflow move, change the policy in the same PR, or the cluster refuses every new image."
        )
    images = load_images()
    started = os.environ.get("BUILD_STARTED") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for name in selected(args.images):
        path = VAR / f"provenance-{name}.json"
        path.write_text(
            json.dumps(provenance(name, images[name], ctx, started), indent=2) + "\n",
            encoding="utf-8",
        )
        print(
            f"ok: {path.relative_to(ROOT)} (builder {actual}, {ctx['GITHUB_REF']} @ {ctx['GITHUB_SHA'][:12]})"
        )


# ------------------------------------------------------------------ sign
def signing_env() -> dict[str, str]:
    missing = [k for k in ("COSIGN_PRIVATE_KEY", "COSIGN_PASSWORD") if not os.environ.get(k)]
    if missing:
        sys.exit(
            f"SIGNING KEY NOT CONFIGURED: {', '.join(missing)} empty. Our images are signed with the "
            "project's cosign key, stored only as GitHub Actions secrets of this repository "
            "(runbook docs/runbooks/supply-chain.md, 'Key generation': scripts/signing_keygen.py prints "
            "the exact `gh secret set` commands). Pull requests from forks get no secrets and skip this job."
        )
    if not PUBLIC_KEY.exists():
        sys.exit(
            f"{PUBLIC_KEY.relative_to(ROOT)} is missing: commit the public half of the signing key"
        )
    return os.environ.copy()


def check_key_pair(env: dict[str, str]) -> None:
    """The private key in the secret and the committed public key are one pair (and the
    password opens the key): otherwise every signature would be rejected by the cluster."""
    r = run([cosign(), "public-key", "--key", "env://COSIGN_PRIVATE_KEY"], capture=True, check=False,
            env=env, timeout=60, echo=False)  # fmt: skip
    if r.returncode != 0:
        sys.exit("cosign could not open COSIGN_PRIVATE_KEY with COSIGN_PASSWORD (wrong password or not a "
                 f"cosign key): {r.stderr.strip()[-300:]}")  # fmt: skip
    derived = r.stdout.strip()
    committed = PUBLIC_KEY.read_text(encoding="utf-8").strip()
    if derived != committed:
        sys.exit("COSIGN_PRIVATE_KEY does not belong to deploy/signing/cosign.pub: the secret and the "
                 "committed public key are from different key pairs (rotation half done?)")  # fmt: skip
    print("ok: the signing key opens and matches deploy/signing/cosign.pub")


def sbom_file(name: str) -> Path:
    path = VAR / f"sbom-{name}.cdx.json"
    if not path.exists():
        sys.exit(
            f"{path.relative_to(ROOT)} is missing (Trivy --format cyclonedx of the pushed digest)"
        )
    size = path.stat().st_size
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("bomFormat") != "CycloneDX" or not data.get("components"):
        sys.exit(f"{path.name}: not a CycloneDX SBOM with components")
    if size > MAX_SBOM_BYTES:
        sys.exit(f"{path.name} is {size:,} bytes: above {MAX_SBOM_BYTES:,}, Kyverno's 10 MB payload limit "
                 "would refuse the attestation (raise --imageVerifyPayloadLimit with a reason first)")  # fmt: skip
    print(
        f"ok: {path.name}: CycloneDX {data.get('specVersion')}, {len(data['components'])} components, {size:,} bytes"
    )
    return path


def kms_public_key(key: str) -> str:
    """6.6: the AWS KMS signing key's public half, as cosign reads it (kms:GetPublicKey):
    printed for deploy/signing/cosign-kms.pub and saved for the job's artifact."""
    r = run([cosign(), "public-key", "--key", key], capture=True, timeout=60, echo=False)
    pem = r.stdout.strip()
    if not pem.startswith("-----BEGIN PUBLIC KEY-----"):
        sys.exit(f"cosign public-key --key {key}: no PEM public key ({r.stderr.strip()[-300:]})")
    VAR.mkdir(parents=True, exist_ok=True)
    KMS_PUBLIC_KEY.write_text(pem + "\n", encoding="ascii")
    return pem


def cmd_sign(args: argparse.Namespace) -> None:
    key = args.key or "env://COSIGN_PRIVATE_KEY"
    if key.startswith("awskms://"):
        # 6.6 (ADR-042): the private key never leaves AWS KMS; cosign signs through kms:Sign
        # with the job's short-lived OIDC credentials (the release role). No secret here.
        env = os.environ.copy()
        print("ok: signing with AWS KMS; the public key:\n" + kms_public_key(key))
    else:
        env = signing_env()
        check_key_pair(env)
    if not PUBLIC_TLS:
        resolvable(REF_HOST)
    images = load_images()
    for name in selected(args.images):
        ref = images[name]["ref"]
        sbom = sbom_file(name)
        prov = VAR / f"provenance-{name}.json"
        if not prov.exists():
            sys.exit(f"{prov.relative_to(ROOT)} is missing: run `supply_chain.py provenance` first")
        base = ["--key", key, *NO_TLOG, "--yes", *registry_tls_args()]
        run([cosign(), "sign", *base, ref], env=env, timeout=300)
        run(
            [cosign(), "attest", *base, "--type", "cyclonedx", "--predicate", str(sbom), ref],
            env=env,
            timeout=600,
        )
        run(
            [cosign(), "attest", *base, "--type", "slsaprovenance1", "--predicate", str(prov), ref],
            env=env,
            timeout=300,
        )
        print(f"ok: {name} signed + 2 attestations ({ref})")


# ------------------------------------------------------------------ verify
def statements(output: str) -> list[dict[str, Any]]:
    """cosign verify-attestation prints one DSSE envelope (JSON) per line; the in-toto
    statement is its base64 payload."""
    found = []
    for line in output.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        envelope = json.loads(line)
        if "payload" in envelope:
            found.append(json.loads(base64.b64decode(envelope["payload"])))
    return found


def verify_image(ref: str, key: str, builder: str, refs: Sequence[str]) -> None:
    """What the cluster will check, checked here first with cosign itself."""
    common = ["--key", key, "--insecure-ignore-tlog=true", *registry_tls_args()]
    digest = ref.split("@", 1)[1].removeprefix("sha256:")
    r = run([cosign(), "verify", *common, ref], capture=True, timeout=180)
    # cosign prints a JSON array of the verified signature payloads.
    sigs: list[dict[str, Any]] = []
    for line in r.stdout.splitlines():
        if line.strip().startswith(("[", "{")):
            parsed = json.loads(line)
            sigs += parsed if isinstance(parsed, list) else [parsed]
    if not sigs or any(
        s["critical"]["image"]["docker-manifest-digest"] != f"sha256:{digest}" for s in sigs
    ):
        sys.exit(f"{ref}: cosign verify returned no signature for this digest")
    r = run(
        [cosign(), "verify-attestation", *common, "--type", "cyclonedx", ref],
        capture=True,
        timeout=300,
    )
    st = [s for s in statements(r.stdout) if s.get("predicateType") == SBOM_TYPE]
    if not st or st[0]["predicate"].get("bomFormat") != "CycloneDX":
        sys.exit(f"{ref}: no verified CycloneDX SBOM attestation")
    if not any(sub.get("digest", {}).get("sha256") == digest for sub in st[0].get("subject", [])):
        sys.exit(f"{ref}: the SBOM attestation's subject is not this digest")
    r = run(
        [cosign(), "verify-attestation", *common, "--type", "slsaprovenance1", ref],
        capture=True,
        timeout=180,
    )
    pv = [s for s in statements(r.stdout) if s.get("predicateType") == PROVENANCE_TYPE]
    if not pv:
        sys.exit(f"{ref}: no verified SLSA v1 provenance attestation")
    pred = pv[0]["predicate"]
    got = pred["runDetails"]["builder"]["id"]
    if got != builder:
        sys.exit(f"{ref}: provenance builder id {got} != the policy's {builder}")
    ref_built = pred["buildDefinition"]["externalParameters"]["workflow"]["ref"]
    if refs and ref_built not in refs:
        sys.exit(f"{ref}: built from {ref_built}, the policy accepts only {list(refs)}")
    print(f"ok: {ref}: signature, CycloneDX SBOM ({len(st[0]['predicate'].get('components', []))} components), "
          f"SLSA provenance (builder {got}, {ref_built})")  # fmt: skip


def cmd_verify(args: argparse.Namespace) -> None:
    images = load_images()
    key = args.key or str(PUBLIC_KEY)
    if not Path(key).exists() and "://" not in key:
        sys.exit(f"{key} is missing: the public key to verify against")
    builder = args.builder or policy_values()["builderId"]
    for name in selected(args.images):
        verify_image(images[name]["ref"], key, builder, args.ref or [])


# ------------------------------------------------------------------ values
def ecr_digest(region: str, repo: str, tag: str) -> str:
    r = run(["aws", "ecr", "describe-images", "--region", region, "--repository-name", repo,
             "--image-ids", f"imageTag={tag}", "--query", "imageDetails[0].imageDigest", "--output", "text"],
            capture=True, timeout=90, echo=False)  # fmt: skip
    digest = r.stdout.strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        sys.exit(f"ECR {repo}:{tag}: no digest ({digest or r.stderr.strip()[-200:]})")
    return digest


def cmd_ecr_push(args: argparse.Namespace) -> None:
    """6.6 (ADR-042): push the built images to ECR as <registry>/<name>:<git sha>; the tag is
    IMMUTABLE there, so a re-run of the same commit is refused instead of re-pointing it.
    The digest comes from ECR itself (what the cluster will pull)."""
    VAR.mkdir(parents=True, exist_ok=True)
    region = args.region or os.environ.get("AWS_REGION", "")
    if not region:
        sys.exit("ecr-push needs --region (or AWS_REGION)")
    result: dict[str, dict[str, str]] = {}
    for name in [n.strip() for n in args.images.split(",") if n.strip()]:
        if name not in IMAGES:
            sys.exit(f"unknown image {name}")
        local = IMAGES[name]["local"]
        pushed = f"{args.registry}/{name}:{args.tag}"
        run(["docker", "tag", local, pushed], timeout=60)
        for attempt in (1, 2, 3):
            r = run(["docker", "push", pushed], timeout=1200, check=False)
            if r.returncode == 0:
                break
            print(f"push of {pushed} failed (attempt {attempt}/3)", flush=True)
            if attempt == 3:
                sys.exit(f"docker push {pushed} failed 3 times (an existing tag is IMMUTABLE in ECR: one release per commit)")
            time.sleep(10 * attempt)
        digest = ecr_digest(region, name, args.tag)
        result[name] = {"repository": f"{args.registry}/{name}", "tag": args.tag, "digest": digest,
                        "ref": f"{args.registry}/{name}@{digest}"}  # fmt: skip
        print(f"ok: {name} -> {result[name]['ref']}")
    (VAR / "images.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    github_output({k.replace("cashflow-", ""): v["ref"] for k, v in result.items()})


def eks_values_text(images: dict[str, dict[str, str]], pem: str) -> str:
    keys = {"cashflow-backend": "backend", "cashflow-backend-embed": "backendEmbed", "cashflow-web": "web"}
    lines = ["# deploy/argocd/envs/eks-demo/cashflow.yaml -> image: (tag = the release commit)", "image:"]
    for name in EKS_IMAGES:
        if name not in images:
            sys.exit(f"{name} is not in images.json: the release pushed {sorted(images)}")
        i = images[name]
        lines.append(f'  {keys[name]}: {{tag: "{i["tag"]}", digest: "{i["digest"]}"}}')
    if pem:
        lines += ["", "# deploy/signing/cosign-kms.pub (the whole file):", pem, "",
                  "# deploy/helm/image-policy/values-eks-demo.yaml -> signing.publicKey:",
                  "  publicKey: |", *[f"    {line}" for line in pem.splitlines()]]  # fmt: skip
    return "\n".join(lines) + "\n"


def cmd_eks_values(args: argparse.Namespace) -> None:
    """6.6: what a release changes in Git, printed (never committed by CI: a small PR)."""
    images = load_images()
    pem = KMS_PUBLIC_KEY.read_text(encoding="ascii").strip() if KMS_PUBLIC_KEY.exists() else ""
    text = eks_values_text(images, pem)
    print(text, end="")
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")


def cmd_values(args: argparse.Namespace) -> None:
    """The app chart's image values for our signed images, by digest (the chart renders
    repository@digest when `digest` is set; no tag, so nothing mutable is ever pulled)."""
    images = load_images()
    keys = {
        "cashflow-backend": "backend",
        "cashflow-backend-embed": "backendEmbed",
        "cashflow-web": "web",
    }
    lines = [
        "# Generated by scripts/supply_chain.py values: our signed images by digest (6.4).",
        "image:",
    ]
    for name, key in keys.items():
        if name in images:
            i = images[name]
            lines += [f"  {key}:", f"    repository: {i['repository']}", f"    tag: \"{i['tag']}\"",
                      f"    digest: \"{i['digest']}\"", "    pullPolicy: IfNotPresent"]  # fmt: skip
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"ok: {out}")


# ------------------------------------------------------------------ diagnose
def cmd_diagnose(_: argparse.Namespace) -> None:
    """What the registry holds for each pushed image (CI failure dump; never fails): its
    referrers by artifact type, as the registry's referrers API returns them, and `cosign
    tree` (signatures + attestations as cosign finds them)."""
    path = VAR / "images.json"
    if not path.exists():
        print("diagnose: no var/supply-chain/images.json (nothing was pushed)")
        return
    for name, image in json.loads(path.read_text(encoding="utf-8")).items():
        digest = image["digest"]
        print(f"===== {image['ref']}")
        try:
            status, _headers, body = http(f"{API}/v2/{name}/referrers/{digest}",
                                   accept="application/vnd.oci.image.index.v1+json")  # fmt: skip
            refs = json.loads(body).get("manifests", []) if status == 200 else []
            print(f"referrers API: HTTP {status}, {len(refs)} referrer(s)")
            if status == 404:  # registry:3.1.2: no API; cosign keeps the tag-schema index
                tag = digest.replace(":", "-")
                status, _headers, body = http(f"{API}/v2/{name}/manifests/{tag}",
                                              accept="application/vnd.oci.image.index.v1+json")  # fmt: skip
                refs = json.loads(body).get("manifests", []) if status == 200 else []
                print(f"referrers tag {tag}: HTTP {status}, {len(refs)} referrer(s)")
            for ref in refs:
                print(
                    f"  {ref.get('digest')}  artifactType={ref.get('artifactType')}  size={ref.get('size')}"
                )
        except (OSError, ValueError) as exc:
            print(f"referrers API: {type(exc).__name__}: {exc}")
        r = run([cosign(), "tree", *registry_tls_args(), image["ref"]], capture=True, check=False,
                timeout=120, echo=False)  # fmt: skip
        print((r.stdout + r.stderr).strip()[-3000:])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("registry-up")
    p = sub.add_parser("push")
    p.add_argument(
        "--tag",
        default=os.environ.get("IMAGE_PUSH_TAG", "dev"),
        help="the registry tag (CI: ci-<run>)",
    )
    p.add_argument("--images", help="comma-separated subset (default: all four)")
    p = sub.add_parser("provenance")
    p.add_argument("--images")
    p = sub.add_parser("sign")
    p.add_argument("--images")
    p.add_argument(
        "--key", help="default env://COSIGN_PRIVATE_KEY; 6.5: awskms:///alias/cashflow-signing"
    )
    p = sub.add_parser("verify")
    p.add_argument("--images")
    p.add_argument("--key", help="default deploy/signing/cosign.pub")
    p.add_argument("--builder", help="default: the image policy's provenance.builderId")
    p.add_argument("--ref", action="append", help="accepted source refs (default: any)")
    sub.add_parser("diagnose")
    p = sub.add_parser("ecr-push")
    p.add_argument("--registry", required=True, help="<account>.dkr.ecr.<region>.amazonaws.com")
    p.add_argument("--tag", required=True, help="the git SHA")
    p.add_argument("--images", default=",".join(EKS_IMAGES))
    p.add_argument("--region", default=None)
    p = sub.add_parser("eks-values")
    p.add_argument("--out", default=None)
    p = sub.add_parser("values")
    p.add_argument("--out", default=str(VAR / "cashflow-images.yaml"))
    args = parser.parse_args()
    {
        "registry-up": cmd_registry_up,
        "push": cmd_push,
        "provenance": cmd_provenance,
        "sign": cmd_sign,
        "verify": cmd_verify,
        "values": cmd_values,
        "diagnose": cmd_diagnose,
        "ecr-push": cmd_ecr_push,
        "eks-values": cmd_eks_values,
    }[args.command](args)


if __name__ == "__main__":
    main()
