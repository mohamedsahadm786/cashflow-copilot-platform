# cashflow (Helm chart)

Cashflow Copilot's application on Kubernetes (6.2a, ADR-037). Helm **4** (server-side apply),
Kubernetes ≥ 1.33 (tested on 1.37.2). One backend image runs every process (ADR-036).

| Workload | Command (BLUEPRINT 2.1) | Port / probes | Default replicas |
|---|---|---|---|
| api | `uvicorn --factory cashflow.main:create_app ... --proxy-headers --timeout-graceful-shutdown 20` | 8000: startup + liveness `/healthz`, readiness `/readyz` | 2, HPA 2–8 |
| mcp | `python -m cashflow.mcp` (MCP_HOST=0.0.0.0) | 8001: `/healthz`, `/readyz` | 2 |
| worker-workflows | `python -m cashflow.workflows.worker` (queues wf + io) | health 8090: `/livez`, `/readyz` | 2 |
| worker-agents | `python -m cashflow.workflows.agents_worker` (queue llm) | health 8090 | 2 |
| events | `python -m cashflow.events.run` (Postgres mode) / `cashflow.events.kafka_run --consumer <c>` (Kafka mode: one Deployment per consumer) | health 8090 | 2 |
| web | the `cashflow-web` image (nginx, uid 101) | 8080: `/healthz` | 2, HPA 2–6 |
| migrations | `alembic -c /app/alembic.ini upgrade head` (hook: pre-install, pre-upgrade) | — | Job |

Not in this chart (separate releases or managed services): Postgres, Redis, S3, Temporal, Kafka (`deploy/helm/kafka-platform` + the Strimzi operator, 6.2b).
On k3d they come from `deploy/helm/platform-dev`, the CloudNativePG chart and the Temporal
chart (`make k3d-deps`, runbook `docs/runbooks/k3d.md`).

## Before installing

1. The namespace, labelled for Pod Security Admission `restricted` (enforce).
2. Three Secrets (names are values; the chart holds no secret value):
   - `secrets.app.existingSecret` (default `cashflow-app-env`): `DATABASE_URL` (the
     `cashflow_app` role), `REDIS_URL`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `LOCAL_MASTER_KEY`
     (app.env ≠ prod), optional `SSO_FLOW_KEY`, provider keys (`ANTHROPIC_API_KEY`, ...).
   - `secrets.migrator.existingSecret` (`cashflow-migrator`): `DATABASE_MIGRATOR_URL`.
   - `secrets.jwt.existingSecret` (`cashflow-jwt`): `jwt.pem`, `jwt.pub`.
3. The database prepared with the roles of BLUEPRINT 4.1 and the `vector` + `pg_trgm`
   extensions (`deploy/helm/platform-dev/templates/postgres-bootstrap.yaml` has the SQL).
4. A TLS Secret for the ingress host (`ingress.tls.secretName`), e.g. from cert-manager.

## Install

```
helm upgrade --install cashflow deploy/helm/cashflow -n cashflow \
  -f deploy/helm/cashflow/values-k3d.yaml --wait --timeout 10m      # or values-byoc.yaml / your own
helm test cashflow -n cashflow --logs
kubectl -n cashflow delete pods,serviceaccounts -l cashflow.io/helm-test=true
```

A bare `helm install` with only `values.yaml` stops with a message naming what is missing
(`app.publicUrl`, `ingress.host`, `app.kmsKeyId` for `app.env=prod`). `values.schema.json`
rejects wrong types and unknown keys.

## Values that matter

| Value | Default | Meaning |
|---|---|---|
| `app.env` / `app.llmMode` | `prod` / `live` | prod needs `app.kmsKeyId` (KMS adapters: later in M6; until then `test`) |
| `app.publicUrl` | (required) | the browser origin; also the MCP resource (`+ mcp.path`) and issuer |
| `app.eventsBackend` | `postgres` | `kafka` (6.2b, ADR-038): one Deployment per consumer (`events-<consumer>`), each with its own Kafka user (`kafka.userSecretPrefix` + consumer), TLS + SCRAM to the Strimzi listener (CA from `kafka.caSecret`); needs `app.kafkaBootstrapServers`; prod refuses anything but `SASL_SSL`. k3d: `values-k3d-events.yaml` |
| `app.forwardedAllowIps` | empty (trust nobody) | the ingress / web pod range whose `X-Forwarded-*` the api trusts |
| `workerAgents.embed.enabled` | `false` | the embed image + a `/models` PVC filled by a prefetch init container (~2.7 GB RAM per pod) |
| `networkPolicy.egress.<road>.to` | any destination on the road's ports | set the real peers per environment (k3d: the data namespace's pods; BYOC: the VPC range) |
| `ingress.*` | Traefik, TLS, HSTS | `gatewayApi.enabled` adds an HTTPRoute (Gateway API v1.7.0) |
| `podAnnotations`, `minReadySeconds` | `{}`, 5 | on every pod / Deployment |
| `progressDeadlineSeconds` | 600 (k3d 180) | a stuck rollout is marked failed: Argo CD shows Degraded, the old pods keep serving (6.3) |

## Checks

`make helm-check` (offline): `helm lint --strict` with each values file, the helm-unittest
suites in `tests/`, kubeconform strict against Kubernetes 1.37.2. CI job `helm` installs it on
k3d and runs `scripts/k3d_proof.py`.
