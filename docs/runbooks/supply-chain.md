# Runbook: signed images, SBOMs, provenance and admission (6.4)

Our four images (backend, backend-embed, web, connect) are signed with **our own cosign key**,
each carries a signed **CycloneDX SBOM** and a signed **SLSA v1 provenance**, and the cluster
(Kyverno 1.20) admits only those, plus third-party images whose exact digest we reviewed.
ADR-040 says why; this page says how. CI runs it all in the job `supply-chain`.

## 1. The pieces

| Piece | Where | Notes |
|---|---|---|
| Public key (trust root) | `deploy/signing/cosign.pub` = `deploy/helm/image-policy/values.yaml` `signing.publicKey` | committed; `make helm-check` fails if the two differ |
| Private key + password | GitHub Actions secrets `COSIGN_PRIVATE_KEY`, `COSIGN_PASSWORD` | + one offline backup (password manager); never on disk in the repo |
| Sign / attest / verify | `scripts/supply_chain.py` (`make supply-chain-*`) | cosign v3.1.6 from `make k8s-tools`; no Rekor, no Fulcio, no TUF |
| Policies | `deploy/helm/image-policy` (release `image-policy`, namespace `kyverno`) | `cashflow-signed-images` (ImageValidatingPolicy), `cashflow-image-sources` (ValidatingPolicy) |
| Engine | Kyverno 1.20.0, chart 3.10.0, `deploy/helm/values/kyverno-k3d.yaml` | `make k3d-kyverno`; Argo CD waves 1-2 |
| Proof | `scripts/supply_chain_proof.py` (`make supply-chain-proof`) | CI job `supply-chain` |

Policy files: `values.yaml` (production: Enforce, `refs/heads/main` only, no exceptions),
`values-k3d.yaml` (the import path: also the local `cashflow-*:dev` builds by exact name),
`values-k3d-registry.yaml` (k3d pulling signed images from the local registry: production rules,
any source ref).

## 2. Key generation (once; the main session does this before the first push of 6.4)

```powershell
make k8s-tools
make signing-keygen            # = uv run --no-project python scripts/signing_keygen.py
```

It writes `var/signing/cosign.key` (encrypted), `var/signing/cosign.password` (random, 32 bytes),
copies the public key to `deploy/signing/cosign.pub` and into the policy's values, and prints:

```powershell
gh secret set COSIGN_PRIVATE_KEY < var/signing/cosign.key
gh secret set COSIGN_PASSWORD < var/signing/cosign.password
git add deploy/signing/cosign.pub deploy/helm/image-policy/values.yaml
git commit -m "chore(signing): the image-signing public key"
```

(In PowerShell, `<` redirection is not available: run those two `gh secret set` lines in Git Bash,
or `Get-Content -Raw var/signing/cosign.key | gh secret set COSIGN_PRIVATE_KEY`.)
Then back up the two files offline and delete them: `rm var/signing/cosign.key var/signing/cosign.password`.
It refuses to run if a key already exists (rotation is deliberate: section 4).

## 3. Verify an image by hand (anyone with the public key: us, an auditor, a BYOC customer)

```bash
IMG=<registry>/cashflow-backend@sha256:<digest>          # always by digest
cosign verify --key deploy/signing/cosign.pub --insecure-ignore-tlog=true $IMG
cosign verify-attestation --key deploy/signing/cosign.pub --insecure-ignore-tlog=true --type cyclonedx $IMG \
  | jq -r .payload | base64 -d | jq '.predicate.components | length'
cosign verify-attestation --key deploy/signing/cosign.pub --insecure-ignore-tlog=true --type slsaprovenance1 $IMG \
  | jq -r .payload | base64 -d | jq '.predicate.runDetails.builder.id, .predicate.buildDefinition.externalParameters.workflow'
```

`--insecure-ignore-tlog` is expected: we never publish to the public transparency log (ADR-040);
the key is the trust root. For the CI / k3d registry add `--registry-cacert var/supply-chain/registry/tls/ca.crt`
(it serves TLS only, with a CA made per run; never `--allow-http-registry` or `--allow-insecure-registry`).
`make supply-chain-verify` does the same for every image in `var/supply-chain/images.json` and
checks the content (subject digest, bomFormat, builder id, source ref).

**What a BYOC customer runs:** we hand over `cosign.pub` (or, from 6.5, the KMS key's public key)
and the image digests of a release; they run the three commands above against their mirror,
and install `deploy/helm/image-policy` with their registry in `ours.registries`, so their
cluster enforces the same rules.

## 4. Key rotation (planned, e.g. yearly, or when someone with access leaves)

1. `make signing-keygen FORCE=1` makes a new pair (the old public key is overwritten in the files).
2. **Overlap:** for one release, trust both keys: in the policy, a second attestor with the old
   key and the rules accepting either (or keep the old cluster policy until every running image is
   re-signed). Simplest on our scale: re-sign the images in use with the new key (re-run CI on
   main), then roll the policy.
3. `gh secret set` both secrets with the new files; commit the new public key in one PR; CI signs
   with the new key from then on.
4. Destroy the old private key backup once no running image needs it.

## 5. Revocation (the private key leaked)

1. **At once:** `gh secret delete COSIGN_PRIVATE_KEY` and `gh secret delete COSIGN_PASSWORD`
   (nothing can sign with it in CI any more).
2. Generate a new pair (section 2 with `FORCE=1`), commit the new public key, merge: the policy now
   trusts only the new key, so **every image signed with the leaked key is refused** at the next
   pod creation (running pods keep running).
3. Re-run CI on main to sign the current images with the new key; Argo CD rolls them.
4. Review the registry for images signed in the window (anything we didn't build is the incident).

## 6. Kyverno is down (pods can't start in our namespaces)

The webhook fails closed on purpose. Check `kubectl -n kyverno get pods` and
`kubectl -n kyverno logs deploy/kyverno-admission-controller`. Break-glass (incident only, logged):
delete Kyverno's webhook configurations (`kubectl get validatingwebhookconfigurations,mutatingwebhookconfigurations | grep kyverno`,
then `kubectl delete` those names; Kyverno re-creates them when it is back). Never by Git: the policy stays in Git unchanged.

## 7. A refusal, explained

| Message (from `kubectl` / Argo CD / Helm) | Meaning | Fix |
|---|---|---|
| `image ... does not have a digest` | our image referenced by tag | set `image.*.digest` (CI writes `var/supply-chain/cashflow-images.yaml`) |
| `not signed by the Cashflow release key` | no signature, or another key | sign in CI; check the image came from our registry |
| `no CycloneDX SBOM attestation ...` | signed but the SBOM attestation is missing | re-run the CI job (SBOM step) |
| `no SLSA v1 provenance ... builder ...` | provenance missing, wrong builder (repo renamed?) or not built from main | build on main; after a rename update `provenance.builderId` in the same PR |
| `not from the Cashflow registry and not an allowlisted third-party digest` | a third-party image not on the list (an upgrade changed the digest?) | add the exact `repo:tag@sha256:` to `thirdParty`; `make helm-check` tells you which |

## 8. The 6.5 seam: the key in AWS KMS (key built in 6.5, switch-over in 6.6)

**6.5 (built):** the Terraform bootstrap creates the key itself (`infra/aws/bootstrap/kms.tf`:
ECC_NIST_P256, SIGN_VERIFY, alias `alias/cashflow-signing`), so no `cosign generate-key-pair
--kms` is needed and the key is in code review like everything else. Only the GitHub role
`cashflow-ci-release` (workflows on `refs/heads/main`) may call `kms:Sign`; the workload
boundary denies `kms:Sign` to every other role the envs create.

**6.6 (to do, with the first ECR push):**

1. Export the public key and commit it next to the current one:
   `cosign public-key --key awskms:///alias/cashflow-signing > deploy/signing/cosign-kms.pub`
   (any admin session; the private half never leaves KMS).
2. Trust both keys during the overlap (section 5's rotation), with `signing.publicKey` set to the
   exported PEM. Kyverno keeps verifying offline with the public key, so it needs no AWS
   credentials (no Pod Identity for Kyverno; `signing.kms` stays unused on purpose).
3. CI's sign step uses `--key awskms:///alias/cashflow-signing` with the release role
   (`AWS_RELEASE_ROLE_ARN`, `id-token: write` on that job only); then delete the GitHub secrets
   `COSIGN_PRIVATE_KEY` / `COSIGN_PASSWORD` and drop the old key after the overlap.
