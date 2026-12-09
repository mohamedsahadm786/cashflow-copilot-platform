# Runbook: the core stack on Kubernetes (k3d), 6.2a

The production images (6.1) on a real Kubernetes 1.37 cluster on the laptop: the app chart
(`deploy/helm/cashflow`) plus its data services as separate releases (CloudNativePG Postgres,
Redis, RustFS, Temporal). ADR-037 says why; this page says how. CI runs exactly these targets
in the job `helm` on every push (the integration test of record).

**6.3:** the same charts can be deployed by Git instead, with Argo CD (`make k3d-argocd`,
[argocd.md](argocd.md)). Use one path per cluster (`make k3d-down` between them).

## 1. Before you start (8 GB laptop)

| Step | Why |
|---|---|
| `make down` (and `make app-down`, `make erp-down`, `make events-down`) | Compose and k3d both live in Docker's VM; the laptop can't hold both. Compose's `app` profile also uses port 8080 |
| `C:\Users\<you>\.wslconfig`: `memory=5GB` (keep `swap=2GB`, `processors=2`), then `wsl --shutdown` and start Docker Desktop | The whole k3d core stack needs ~4.5 GB at its peak (table in §4); the 2 GB setting used for Compose is too small. Put it back to 2 GB afterwards if you want the RAM for Windows |
| Close the browser tabs you don't need | Windows itself needs ~2.5 GB of the 8 |
| One-line RAM check: `Get-CimInstance Win32_OperatingSystem \| % { "{0:N1} GB free" -f ($_.FreePhysicalMemory/1MB) }` | ≥ 5.5 GB free before `make k3d-up` |

Tools: `make k8s-tools` downloads helm 4.3.2, kubectl 1.37.2, k3d 5.9.0, kubeconform 0.8.0 and
helm-unittest 1.2.1 into `var/tools/windows/` and checks each against its official SHA-256.
Nothing is installed system-wide; your own Helm (if any) is untouched. Run every `make` from
Git Bash (openssl is needed for the local certificate).

## 2. Bring it up (about 10–15 minutes the first time)

```
make helm-check        # offline: lint, unit tests, schemas (no Docker needed)
make k3d-core          # = the seven steps below, in order
```

| Target | What it does | Waits (bounded) |
|---|---|---|
| `make k3d-up` | Cluster `cashflow`: 1 server + 1 agent, `rancher/k3s:v1.37.2-k3s1` by digest, Traefik, metrics-server; namespaces `cashflow`, `cashflow-data`, `cnpg-system` (PSA `restricted` enforced) and `temporal` (`baseline`) | nodes, Traefik, metrics-server, CoreDNS: 300 s each |
| `make k3d-images` | Builds `cashflow-backend:dev` + `cashflow-web:dev` (no embed image) and imports them (`NO_BUILD=1`: import only) | 15 min |
| `make k3d-tls` | A local CA + a certificate for `cashflow.localhost` in `var/k3d-tls/` (git-ignored, made on your machine) and the `cashflow-tls` Secret | — |
| `make k3d-secrets` | The Secrets the charts reference, built from `.env` + `var/keys/` and applied from stdin (nothing written to the repo) | — |
| `make k3d-deps` | CloudNativePG operator → platform-dev (Postgres 18 + pgvector, the roles / databases / grants job, Redis, RustFS) → Temporal 1.32.2 (schema jobs, namespace `default`) | 5 + 10 + 12 min |
| `make k3d-install` | The app chart with `values-k3d.yaml`: the migrations hook first, then every Deployment | 10 min |
| `make k3d-test` | `helm test`: api `/healthz` + `/readyz`; web `/`, `/healthz`, `/api/v1/me` → 401 problem+json; Temporal pollers on `wf`, `io`, `llm`; migrations at head. Then the test pods are removed | 5 min |

Open **https://cashflow.localhost:8443/** (Chrome, Edge and Firefox resolve `*.localhost` to
your machine). The browser warns once about the certificate: accept it, or trust our CA
(Windows: double-click `var\k3d-tls\ca.crt` → Install Certificate → Current User → "Trusted
Root Certification Authorities"; remove it later from `certmgr.msc`). HTTPS matters: the
refresh cookie is `Secure` and MCP requires https.

The database is empty of demo data: seeding the demo tenant in the cluster is a later step
(the dev fakes need the corpus mounted). The API, sign-in page, MCP metadata and the workers
are all live.

## 3. Prove it

`make k3d-proof` (`scripts/k3d_proof.py`; add `--keep` by running the script directly to skip
the final uninstall). One PASS/FAIL line per check:

1. release deployed, every Deployment available;
2. `helm test` passes; pgvector's version printed;
3. an api pod deleted → a new one Ready, the api Service never without a ready endpoint;
4. NetworkPolicy: a pod in another namespace and an unlabelled pod in `cashflow` can't open
   Postgres or Redis; an api pod can;
5. PSA: a privileged pod is rejected in `cashflow`;
6. `helm upgrade` with a changed value rolls every Deployment while requests loop through the
   ingress over https (our CA verified): zero failed requests to `/healthz` and `/api/v1/me`;
7. memory per pod (`kubectl top`), and the whole stack (`docker stats` of the k3d containers: k3s, containerd and every pod) vs the 4.5 GB budget;
8. `helm uninstall` leaves nothing of the release (Secrets made by `make k3d-secrets` and any
   models PVC are kept on purpose and listed).

## 4. RAM budget (k3d values)

The plan's budget for the whole stack is **4.5 GB**. Requests/limits are what the charts set;
"expected" is the planning estimate (Compose measurements for our processes, upstream
defaults for the rest). **The measured numbers are printed by `make k3d-proof` (step 7) and
recorded in `docs/BUILD_LOG.md`**: trust those over this table.

| Pod (namespace) | Count | Request | Limit | Expected |
|---|---|---|---|---|
| k3s server + agent (control plane, kubelet, containerd; not pods) | 2 nodes | — | — | ~700 MB |
| Traefik, CoreDNS, metrics-server, local-path, svclb (kube-system) | 5–6 | ~200 MB | — | ~140 MB |
| CloudNativePG operator (cnpg-system) | 1 | 96 Mi | 256 Mi | ~80 MB |
| Postgres 18 `cashflow-pg-1` (cashflow-data) | 1 | 384 Mi | 640 Mi | ~300 MB |
| Redis (cashflow-data) | 1 | 48 Mi | 192 Mi | ~10 MB |
| RustFS (cashflow-data) | 1 | 96 Mi | 384 Mi | ~120 MB |
| Temporal frontend / history / matching / worker (temporal) | 4 | 400 Mi | 1,024 Mi | ~360 MB |
| api (cashflow) | 2 | 2 × 256 Mi | 2 × 448 Mi | ~400 MB |
| mcp | 1 | 160 Mi | 256 Mi | ~140 MB |
| worker-workflows | 1 | 256 Mi | 448 Mi | ~200 MB |
| worker-agents (no local model) | 1 | 224 Mi | 384 Mi | ~180 MB |
| events (poller + consumers) | 1 | 192 Mi | 320 Mi | ~160 MB |
| web | 2 | 2 × 24 Mi | 2 × 64 Mi | ~16 MB |
| **Total** | | **~2.6 GB** | **~4.9 GB (pods)** | **~2.8 GB** |

During a rolling update every Deployment surges one pod (maxUnavailable 0): ~1 GB more for a
minute. The embedding model (`workerAgents.embed.enabled=true`) adds ~2.7 GB: not on this
laptop with the rest running.

## 5. Day to day

| Task | Command |
|---|---|
| Status | `var/tools/windows/kubectl --context k3d-cashflow get pods -A` |
| Logs of a process | `... -n cashflow logs deploy/cashflow-api -f` |
| A changed image | `make k3d-images`, then `... -n cashflow rollout restart deploy -l app.kubernetes.io/instance=cashflow` |
| A changed `.env` secret | `make k3d-secrets`, then the rollout restart above (Secrets have no checksum; 6.6 adds a reloader) |
| Stop for the day (keeps data) | `var/tools/windows/k3d cluster stop cashflow` (start: `make k3d-up`) |
| Remove everything | `make k3d-down` |
| Temporal UI (optional, ~60 MB) | `var/tools/windows/helm --kube-context k3d-cashflow upgrade temporal var/tools/charts/temporal-1.8.0.tgz -n temporal -f deploy/helm/values/temporal-k3d.yaml --set web.enabled=true`, then `kubectl -n temporal port-forward svc/temporal-web 8233:8080` |

## 6. Troubleshooting

| Symptom | Cause → fix |
|---|---|
| `make k3d-up`: "Docker is not running" | Start Docker Desktop (after `wsl --shutdown` if you changed `.wslconfig`) |
| `k3d-up` hangs on Traefik / metrics-server | The VM is short of memory: check `.wslconfig` memory=5GB and that Compose is down |
| Port 8080 or 8443 already in use | Compose's `app` profile or another tool: `make app-down`; `netstat -ano \| findstr :8443` |
| `cashflow-migrations` Job failed (install aborted) | `kubectl -n cashflow logs job/cashflow-migrations`. Usually the database: is `make k3d-deps` done, and was `make k3d-secrets` run after the last `make env`? |
| Pods `CreateContainerConfigError` | A referenced Secret is missing: `make k3d-secrets` |
| `ErrImageNeverPull` | The image isn't imported: `make k3d-images` |
| Temporal schema job fails | `kubectl -n temporal logs job/temporal-schema --all-containers`. PG 18 isn't on Temporal's tested list: if the schema tool refuses it, the fallback is a PG 17 CNPG cluster for Temporal (ADR-037) |
| Browser: "your connection is not private" | Expected with the local CA: accept, or trust `var/k3d-tls/ca.crt` (§2) |
| Sign-in loops / no refresh cookie | You opened `http://...:8080`: use `https://cashflow.localhost:8443` |
| `kubectl top`: "metrics not available yet" | metrics-server needs ~1 minute after the pods start |
| Workers or events not Ready | `kubectl -n cashflow port-forward deploy/cashflow-worker-workflows 8090`, then open http://127.0.0.1:8090/readyz: the JSON names the failing check (`temporal`, `postgres`, `workers`, `loops_ok`) |

## 6.4: Kyverno first

`make k3d-deps` now starts with Kyverno 1.20 (admission controller only, ~160-384 Mi) and the
image policies (`deploy/helm/image-policy`, `POLICY=k3d`: the imported `cashflow-*:dev` builds are
allowed by exact name, every third-party image must be an allowlisted digest). A refused pod names
the image and the reason (runbook `docs/runbooks/supply-chain.md` §7). `make k3d-kyverno` installs
only those two releases. The signed path (`make k3d-up REGISTRY=1`, `POLICY=registry`) is what CI's
`supply-chain` job runs (the registry serves TLS with a CA made per run in `var/supply-chain/registry/tls/`).
