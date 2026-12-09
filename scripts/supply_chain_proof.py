# ruff: noqa: T201, S310, E501  (a command-line proof: it prints, runs the pinned tools, talks to the local registry)
"""The 6.4 proof on a live k3d cluster (CI job `supply-chain`; `make supply-chain-proof`).

Needs (the CI job does these in order; runbook docs/runbooks/supply-chain.md):
  the registry (supply_chain.py registry-up), the cluster created with --registry-use, our four
  images pushed, SBOM'd, signed, attested and verified (supply_chain.py push / provenance /
  sign / verify), Kyverno + the image policies with values-k3d-registry.yaml (make k3d-kyverno
  POLICY=registry), the dependencies and the app installed from the SIGNED digests.

Then proves, one PASS / FAIL line each, every request a server-side dry run through the real
admission chain (nothing is created, nothing is pulled):
 a. the policies are Ready; every pod in `cashflow` runs one of OUR signed digests and is
    Ready (they were admitted); a pod with the signed web digest is admitted;
 b. an unsigned image of ours (the web image copied to another repository, no signature) is
    refused, as a Pod and as a Deployment (Kyverno's autogen);
 c. the same image signed and attested with a DIFFERENT key is refused;
 d. signed with our key and with our provenance but WITHOUT the SBOM attestation: refused;
 e. a third-party image that is not allowlisted (busybox, by digest) is refused;
 f. one of our images by TAG instead of digest is refused;
 g. memory: every pod and the k3d containers with Kyverno, vs the 4.5 GiB pod budget and the
    5 GiB the laptop gives Docker (WSL memory=5GB).
Every expected refusal must carry Kyverno's own message (printed), not just any error.

Exit code = the number of failures. Targets are gates (rt-027). Standard library only; every
wait is bounded.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import k3d
import k3d_proof
import supply_chain as sc

APP_NS = k3d.APP_NS
POD_BUDGET_MIB = 4.5 * 1024  # the k3d core stack's pods (6.2a plan)
DOCKER_BUDGET_MIB = 5 * 1024  # what the laptop gives Docker (.wslconfig memory=5GB)
# busybox 1.37.0 (docker.io/library), by digest: a real, well-known third-party image that is
# not on our allowlist. Never pulled: the request is refused at admission.
BUSYBOX = "busybox:1.37.0@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec"  # index digest, 9 Dec 2026
SIGNATURE = "signature"
# cosign v3 stores an image signature as a DSSE bundle whose statement has this predicate type
# (older bundles: a plain messageSignature).
COSIGN_SIGN_TYPE = "https://sigstore.dev/cosign/sign/v1"
check = k3d_proof.check  # PASS / FAIL line; failures collected in k3d_proof.failures


# ------------------------------------------------------------------ registry client (OCI distribution API)
def req(method: str, path: str, data: bytes | None = None, headers: dict[str, str] | None = None,
        accept: str = sc.MANIFEST_TYPES) -> tuple[int, dict[str, str], bytes]:  # fmt: skip
    url = path if path.startswith("http") else f"{sc.API}{path}"
    h = {"Accept": accept, "User-Agent": "cashflow-supply-chain-proof"} | (headers or {})
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    context = (
        ssl.create_default_context(cafile=str(sc.REGISTRY_CA))
        if url.startswith("https://")
        else None
    )
    try:
        with urllib.request.urlopen(r, timeout=120, context=context) as resp:
            return (
                resp.status,
                {k.lower(): v for k, v in resp.headers.items()},
                resp.read(),
            )
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def get_manifest(repo: str, ref: str) -> tuple[bytes, str]:
    status, headers, body = req("GET", f"/v2/{repo}/manifests/{ref}")
    if status != 200:
        sys.exit(f"registry: GET {repo} manifest {ref} -> {status}")
    return body, headers.get("content-type", "application/vnd.oci.image.manifest.v1+json")


def copy_blob(src: str, dst: str, digest: str) -> None:
    if req("HEAD", f"/v2/{dst}/blobs/{digest}")[0] == 200:
        return
    status, headers, _ = req("POST", f"/v2/{dst}/blobs/uploads/?mount={digest}&from={src}")
    if status == 201:
        return  # mounted across repositories, no bytes moved
    if status != 202:
        sys.exit(f"registry: blob upload to {dst} -> {status}")
    status_get, _, blob = req("GET", f"/v2/{src}/blobs/{digest}", accept="*/*")
    if status_get != 200:
        sys.exit(f"registry: GET blob {src}@{digest} -> {status_get}")
    location = headers["location"]
    location = location if location.startswith("http") else f"{sc.API}{location}"
    sep = "&" if "?" in location else "?"
    status, _, body = req("PUT", f"{location}{sep}digest={digest}", data=blob,
                          headers={"Content-Type": "application/octet-stream"})  # fmt: skip
    if status != 201:
        sys.exit(f"registry: blob PUT to {dst} -> {status}: {body[:200]!r}")


def copy_manifest(src: str, dst: str, digest: str, tag: str | None = None) -> None:
    """Copy one manifest (and its blobs) by digest; the registry indexes it as a referrer if it
    has a `subject`."""
    body, ctype = get_manifest(src, digest)
    doc = json.loads(body)
    for desc in [doc.get("config"), *(doc.get("layers") or [])]:
        if desc:
            copy_blob(src, dst, desc["digest"])
    status, _, out = req(
        "PUT",
        f"/v2/{dst}/manifests/{tag or digest}",
        data=body,
        headers={"Content-Type": ctype},
    )
    if status != 201:
        sys.exit(f"registry: PUT manifest {dst}:{tag or digest} -> {status}: {out[:200]!r}")


INDEX_TYPE = "application/vnd.oci.image.index.v1+json"


def fallback_tag(digest: str) -> str:
    """The OCI 1.1 referrers tag schema: `sha256-<hex>` names an index of the referrers."""
    return digest.replace(":", "-")


def referrer_descriptors(repo: str, digest: str) -> list[dict[str, Any]]:
    """The descriptors of everything attached to repo@digest, the way cosign and Kyverno find
    them: the referrers API if the registry serves it, else the referrers tag schema.
    registry:3.1.2 has no referrers API (every image answers 404, CI run 48343999800), so
    cosign v3 keeps an index under the tag `sha256-<hex>` and updates it on every sign / attest."""
    status, _, body = req("GET", f"/v2/{repo}/referrers/{digest}", accept=INDEX_TYPE)
    if status == 200:
        return list(json.loads(body).get("manifests") or [])
    if status != 404:
        sys.exit(f"registry: referrers API of {repo}@{digest} -> {status}")
    status, _, body = req("GET", f"/v2/{repo}/manifests/{fallback_tag(digest)}", accept=INDEX_TYPE)
    if status == 200:
        return list(json.loads(body).get("manifests") or [])
    head, _, _ = req("HEAD", f"/v2/{repo}/manifests/{digest}")
    if status == 404 and head == 200:
        return []  # the image is there and nothing refers to it
    sys.exit(f"registry: referrers tag {repo}:{fallback_tag(digest)} -> {status}, image -> {head}")


def kind_of(repo: str, desc: dict[str, Any]) -> str:
    """`signature` or the in-toto predicate type of the Sigstore bundle a referrer holds."""
    manifest = json.loads(get_manifest(repo, desc["digest"])[0])
    _, _, blob = req("GET", f"/v2/{repo}/blobs/{manifest['layers'][0]['digest']}", accept="*/*")
    bundle = json.loads(blob)
    if "messageSignature" in bundle:
        return SIGNATURE
    if "dsseEnvelope" in bundle:
        statement = json.loads(base64.b64decode(bundle["dsseEnvelope"]["payload"]))
        kind = str(statement.get("predicateType", "?"))
        return SIGNATURE if kind == COSIGN_SIGN_TYPE else kind
    return "?"


def referrers(repo: str, digest: str) -> list[tuple[str, str]]:
    """(referrer digest, kind) for every Sigstore bundle attached to repo@digest."""
    return [(d["digest"], kind_of(repo, d)) for d in referrer_descriptors(repo, digest)]


def copy_referrers(src: str, dst: str, digest: str, kinds: set[str]) -> list[str]:
    """Attach to dst@digest only the referrers of src@digest whose kind is in `kinds`: each
    referrer manifest (+ blobs) copied by digest, and the referrers index rebuilt with just
    those (the tag schema, which is what this registry serves; a registry with the API also
    indexes them from their `subject`)."""
    chosen = [d for d in referrer_descriptors(src, digest) if kind_of(src, d) in kinds]
    for d in chosen:
        copy_manifest(src, dst, d["digest"])
    index = json.dumps({"schemaVersion": 2, "mediaType": INDEX_TYPE, "manifests": chosen}).encode()
    status, _, out = req("PUT", f"/v2/{dst}/manifests/{fallback_tag(digest)}", data=index,
                         headers={"Content-Type": INDEX_TYPE})  # fmt: skip
    if status != 201:
        sys.exit(
            f"registry: PUT referrers index {dst}:{fallback_tag(digest)} -> {status}: {out[:200]!r}"
        )
    return [kind_of(src, d) for d in chosen]


# ------------------------------------------------------------------ admission (server-side dry run)
def pod(name: str, image: str) -> dict[str, Any]:
    """A pod that passes Pod Security `restricted`, so only the image policies can refuse it."""
    return {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": name, "namespace": APP_NS, "labels": {"cashflow.io/proof": "supply-chain"}},
        "spec": {
            "automountServiceAccountToken": False,
            "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001,
                                "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [{"name": "c", "image": image, "command": ["sleep", "1"],
                            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                                "capabilities": {"drop": ["ALL"]}}}],
        },
    }  # fmt: skip


def deployment(name: str, image: str) -> dict[str, Any]:
    spec = pod(name, image)
    return {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": name, "namespace": APP_NS},
        "spec": {"replicas": 1, "selector": {"matchLabels": {"cashflow.io/proof": name}},
                 "template": {"metadata": {"labels": {"cashflow.io/proof": name}}, "spec": spec["spec"]}},
    }  # fmt: skip


def dry_run(obj: dict[str, Any]) -> tuple[bool, str]:
    rc, out = k3d_proof.kc(
        "apply", "--dry-run=server", "-f", "-", stdin=json.dumps(obj), timeout=90
    )
    return rc == 0, " ".join(out.split())


def expect_refused(label: str, obj: dict[str, Any], needle: str) -> None:
    admitted, out = dry_run(obj)
    print(
        f"  {obj['kind']} {obj['spec'].get('containers', [{}])[0].get('image') or obj['spec']['template']['spec']['containers'][0]['image']}"
    )
    print(f"  -> {out[:600]}")
    check(
        not admitted and needle in out,
        label,
        f"expected Kyverno's message containing {needle!r}",
    )


# ------------------------------------------------------------------ steps
def step_a(images: dict[str, dict[str, str]]) -> None:
    print("\n(a) our signed images are admitted and the stack is healthy")
    for kind, name in (
        ("imagevalidatingpolicy", "cashflow-signed-images"),
        ("validatingpolicy", "cashflow-image-sources"),
    ):
        data = k3d_proof.kjson("get", kind, name)
        conds = (data.get("status") or {}).get("conditionStatus") or {}
        check(
            bool(conds.get("ready")),
            f"{kind}/{name} is ready",
            json.dumps(conds.get("conditions") or [])[:300],
        )
    signed = {i["ref"].split("@", 1)[1] for i in images.values()}
    data = k3d_proof.kjson("-n", APP_NS, "get", "pods")
    rows = []
    for p in data.get("items", []):
        if (p["metadata"].get("labels") or {}).get("cashflow.io/helm-test") == "true":
            continue
        imgs = [
            c["image"] for c in p["spec"]["containers"] + (p["spec"].get("initContainers") or [])
        ]
        ready = any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in (p.get("status") or {}).get("conditions") or []
        )
        done = (p.get("status") or {}).get("phase") == "Succeeded"
        ours = all(
            i.startswith(f"{sc.REF_HOST}/cashflow-") and "@" in i and i.split("@", 1)[1] in signed
            for i in imgs
        )
        rows.append((p["metadata"]["name"], ours, ready or done))
        print(
            f"  {p['metadata']['name']:48} {'signed digest' if ours else 'NOT OURS'}  {'ready' if ready or done else 'NOT READY'}"
        )
    check(
        bool(rows) and all(o for _, o, _ in rows),
        "every app pod runs one of our signed digests",
        f"{len(rows)} pods",
    )
    check(
        bool(rows) and all(r for _, _, r in rows),
        "every app pod is Ready (admitted by both policies)",
    )
    admitted, out = dry_run(pod("proof-signed", images["cashflow-web"]["ref"]))
    check(
        admitted,
        "a pod with the signed web digest is admitted (server dry run)",
        out[:300] if not admitted else "",
    )


def step_b(images: dict[str, dict[str, str]]) -> None:
    print("\n(b) an unsigned image of ours is refused")
    web = images["cashflow-web"]
    digest = web["digest"]
    copy_manifest("cashflow-web", "cashflow-proof-unsigned", digest, tag="proof")
    ref = f"{sc.REF_HOST}/cashflow-proof-unsigned@{digest}"
    print(
        f"  {ref}: the web image's bytes, no signature in that repository; referrers: {referrers('cashflow-proof-unsigned', digest)}"
    )
    expect_refused(
        "unsigned image refused (Pod)",
        pod("proof-unsigned", ref),
        "not signed by the Cashflow release key",
    )
    expect_refused(
        "unsigned image refused (Deployment, Kyverno autogen)",
        deployment("proof-unsigned", ref),
        "not signed by the Cashflow release key",
    )


def step_c(images: dict[str, dict[str, str]]) -> None:
    print("\n(c) an image signed and attested with a different key is refused")
    web = images["cashflow-web"]
    digest = web["digest"]
    copy_manifest("cashflow-web", "cashflow-proof-otherkey", digest, tag="proof")
    ref = f"{sc.REF_HOST}/cashflow-proof-otherkey@{digest}"
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env["COSIGN_PASSWORD"] = secrets.token_urlsafe(24)
        env.pop("COSIGN_PRIVATE_KEY", None)
        # generate-key-pair writes cosign.key / cosign.pub into its working directory
        sc.run(
            [sc.cosign(), "generate-key-pair"],
            env=env,
            timeout=60,
            capture=True,
            echo=False,
            cwd=tmp,
        )
        key = str(Path(tmp) / "cosign.key")
        base = ["--key", key, *sc.NO_TLOG, "--yes", *sc.registry_tls_args()]
        sc.run([sc.cosign(), "sign", *base, ref], env=env, timeout=180, capture=True)
        sc.run(
            [
                sc.cosign(),
                "attest",
                *base,
                "--type",
                "cyclonedx",
                "--predicate",
                str(sc.VAR / "sbom-cashflow-web.cdx.json"),
                ref,
            ],
            env=env,
            timeout=300,
            capture=True,
        )
        sc.run(
            [
                sc.cosign(),
                "attest",
                *base,
                "--type",
                "slsaprovenance1",
                "--predicate",
                str(sc.VAR / "provenance-cashflow-web.json"),
                ref,
            ],
            env=env,
            timeout=180,
            capture=True,
        )
    kinds = sorted(k for _, k in referrers("cashflow-proof-otherkey", digest))
    print(f"  {ref}: signed + SBOM + provenance with a throwaway key: {kinds}")
    check(
        set(kinds) == {SIGNATURE, sc.SBOM_TYPE, sc.PROVENANCE_TYPE},
        "the other-key image carries a signature and both attestations",
    )
    expect_refused(
        "image signed with another key refused",
        pod("proof-otherkey", ref),
        "not signed by the Cashflow release key",
    )


def step_d(images: dict[str, dict[str, str]]) -> None:
    print("\n(d) signed by our key, with our provenance, but no SBOM attestation: refused")
    web = images["cashflow-web"]
    digest = web["digest"]
    copy_manifest("cashflow-web", "cashflow-proof-nosbom", digest, tag="proof")
    kept = copy_referrers(
        "cashflow-web", "cashflow-proof-nosbom", digest, {SIGNATURE, sc.PROVENANCE_TYPE}
    )
    ref = f"{sc.REF_HOST}/cashflow-proof-nosbom@{digest}"
    now = sorted(k for _, k in referrers("cashflow-proof-nosbom", digest))
    print(f"  {ref}: copied our signature and provenance only: {now}")
    check(sorted(kept) == now and SIGNATURE in now and sc.PROVENANCE_TYPE in now and sc.SBOM_TYPE not in now,
          "the no-SBOM image has our signature and provenance and no SBOM")  # fmt: skip
    expect_refused(
        "signed image without an SBOM attestation refused",
        pod("proof-nosbom", ref),
        "no CycloneDX SBOM attestation",
    )


def step_e() -> None:
    print("\n(e) a third-party image that is not on the allowlist is refused")
    expect_refused(
        "non-allowlisted third-party image refused",
        pod("proof-busybox", BUSYBOX),
        "not an allowlisted third-party",
    )


def step_f(images: dict[str, dict[str, str]]) -> None:
    print("\n(f) one of our images by tag instead of digest is refused")
    web = images["cashflow-web"]
    tagged = f"{web['repository']}:{web['tag']}"
    expect_refused(
        "our image by tag refused (verifyDigest)",
        pod("proof-tag", tagged),
        "does not have a digest",
    )


def step_g() -> None:
    print("\n(g) memory with Kyverno")
    deadline = time.monotonic() + 180
    out = ""
    while time.monotonic() < deadline:
        rc, out = k3d_proof.kc("top", "pods", "-A", "--no-headers")
        if rc == 0 and out.strip() and "error" not in out.lower():
            break
        time.sleep(10)
    rows = [
        (p[0], p[1], k3d_proof.mib(p[3]))
        for p in (line.split() for line in out.strip().splitlines())
        if len(p) >= 4
    ]
    for ns, name, m in sorted(rows, key=lambda r: (r[0], -r[2])):
        print(f"  {ns:16} {name:52} {m:7.0f} Mi")
    kyverno = sum(m for ns, _, m in rows if ns == "kyverno")
    total = sum(m for _, _, m in rows)
    stack = k3d_proof.k3d_containers_mib()
    r = sc.run(
        ["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}"],
        capture=True,
        check=False,
        timeout=60,
        echo=False,
    )
    registry = sum(k3d_proof.docker_mib(line.split(" ", 1)[1].split("/")[0].strip())
                   for line in (r.stdout or "").splitlines() if line.startswith(f"k3d-{sc.REGISTRY_NAME} "))  # fmt: skip
    docker_total = sum(stack.values()) + registry
    print(f"  Kyverno {kyverno:.0f} Mi; pods total {total:.0f} Mi (budget {POD_BUDGET_MIB:.0f}); k3d containers "
          f"{sum(stack.values()):.0f} Mi + registry {registry:.0f} Mi = {docker_total:.0f} Mi (Docker budget {DOCKER_BUDGET_MIB:.0f})")  # fmt: skip
    check(
        bool(rows) and kyverno > 0,
        "kubectl top reports the Kyverno pods",
        f"{kyverno:.0f} Mi",
    )
    check(
        0 < total <= POD_BUDGET_MIB,
        "every pod incl. Kyverno fits the 4.5 GiB pod budget",
        f"{total:.0f} Mi",
    )
    check(
        0 < docker_total <= DOCKER_BUDGET_MIB,
        "the k3d containers + registry fit Docker's 5 GiB",
        f"{docker_total:.0f} Mi",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="comma-separated steps (a-g); default all")
    args = parser.parse_args()
    sc.resolvable(sc.REF_HOST)
    images = sc.load_images()
    steps: dict[str, Callable[[], None]] = {
        "a": lambda: step_a(images),
        "b": lambda: step_b(images),
        "c": lambda: step_c(images),
        "d": lambda: step_d(images),
        "e": step_e,
        "f": lambda: step_f(images),
        "g": step_g,
    }
    wanted = (args.only or ",".join(steps)).split(",")
    if unknown := [s for s in wanted if s not in steps]:
        sys.exit(f"unknown step(s) {unknown}: a-g")
    started = time.monotonic()
    for s in wanted:
        steps[s]()
    failures = k3d_proof.failures
    print(f"\nsupply-chain proof: {len(failures)} failure(s) in {time.monotonic() - started:.0f} s")
    for f in failures:
        print(f"  - {f}")
    sys.exit(len(failures))


if __name__ == "__main__":
    main()
