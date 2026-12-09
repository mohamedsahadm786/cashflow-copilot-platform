# Runbook: production images (phase 6.1, ADR-036)

Three images, built from this repo:

| Image | Dockerfile / target | Runs | User | Size gate (uncompressed) |
|---|---|---|---|---|
| `cashflow-backend` | `backend/Dockerfile`, target `runtime` (default) | api (default CMD), mcp, worker-workflows, consumers, poller, migrations | 10001:10001 | ≤ 500 MB |
| `cashflow-backend-embed` | `backend/Dockerfile`, target `runtime-embed` | worker-agents with the local embedding model (CPU torch) | 10001:10001 | ≤ 2.5 GB (no weights) |
| `cashflow-web` | `frontend/Dockerfile` | nginx on :8080: the React build + the API proxy | 101:101 | ≤ 60 MB |

RAM (8 GB laptop): building the embed image is the heaviest step (torch wheel unpack); build
the three images one at a time (`make images` does) with nothing optional running.

## Build

```powershell
make images                 # tags :dev; IMAGE_TAG=x for another tag
make images-size            # Docker's view of the three sizes
```

Build arguments `VERSION`, `REVISION` (git SHA) and `CREATED` fill the OCI labels
(`org.opencontainers.image.*`). Nothing is pushed: the registry, SBOM and signing come in 6.4.

## Scan

```powershell
make images-scan
```

1. hadolint v2.15.1 on both Dockerfiles (`.hadolint.yaml`: any warning fails, no ignores).
2. Trivy v0.76.2 on the repo: Dockerfile misconfigurations + committed secrets.
3. Trivy on each image: vulnerabilities + secrets. **Fails on HIGH/CRITICAL that have a fix.**

Settings: `trivy.yaml`. Waivers: `.trivyignore.yaml`, each with a `statement` (the reason) and
an `expired_at` date; after it the finding fails again and must be decided anew. Never add a
waiver to make a build green without a reason that would convince a reviewer.

If an image scan fails on an OS package: rebuild (the runtime stages apply the distribution's
security updates at build time); if the fix is not published yet, the finding is "unfixed" and
does not block. If it fails on a Python package: bump it in `backend/pyproject.toml` /
`uv.lock` (the 14-day rule for new releases still applies; a security fix may justify an
exception, written in the PR).

## Prove (the smoke test)

```powershell
make images-smoke           # = make env + make images-keys + scripts/images_smoke.py
```

It checks every image (user, read-only root, entrypoint imports, package data, no pip,
CPU-only torch in the embed image, no weights baked, fail-fast configuration, size gates),
then runs the app stack from the images against `core` (migrations from the image, api
`/healthz` + `/readyz`, worker-workflows polling Temporal's `wf` + `io` queues, web shell +
SPA route + `/api/` proxy + security headers + CSP, SIGTERM stop within 30 s). It stops what
it started. CI runs the same script (job `images`). Options: `--no-stack`, `--no-embed`.

## Run the app from the images (laptop)

```powershell
make app-up                 # core + migrations + api + worker-workflows + web
# browser: http://localhost:8080   (make demo first if the database is empty)
make app-down               # app containers only; `make down` stops core too
```

`deploy/compose/docker-compose.app.yml` runs every container read-only with tmpfs `/tmp`,
`cap_drop: [ALL]`, `no-new-privileges`, pids and memory limits. The API has no host port: the
browser reaches it through `web` (same origin, as in production). `APP_ENV=test` there,
because `prod` requires `KMS_KEY_ID` and the cloud key adapters are not built yet (ADR-036).

### JWT keys

The containers read `JWT_PRIVATE_KEY_PATH=/run/secrets/cashflow/jwt.pem` and
`JWT_PUBLIC_KEY_PATH=/run/secrets/cashflow/jwt.pub`, mounted read-only from `var/app-keys/`.
`make images-keys` fills it: a copy of `var/keys/` (from `make keys`) or, if there is none, a
new P-256 pair made with openssl. The copies are mode 0444 because the container user
(10001) can't read your 0600 originals; they are dev keys, git-ignored. In the cloud the
same two paths come from a Kubernetes Secret (6.2), mode 0400 with `fsGroup`.

## Migrations from the image

```powershell
docker run --rm --network <net> -e DATABASE_MIGRATOR_URL=postgresql+psycopg://cashflow_migrator:...@<host>:5432/cashflow `
  cashflow-backend:dev alembic -c /app/alembic.ini upgrade head
# Compose: docker compose ... run --rm --no-deps migrate
```

Only `DATABASE_MIGRATOR_URL` is needed (the migrator role, never the app role). Migrations
are package data (`script_location = cashflow.db:migrations`), so the same `alembic.ini`
works from the checkout and from the image. Run them before the new api/workers start (a
Kubernetes Job / Helm hook in 6.2).

## Other processes from the same image

| Process | Command |
|---|---|
| mcp | `python -m cashflow.mcp` with `MCP_HOST=0.0.0.0` (its default binds 127.0.0.1) |
| worker-workflows | `python -m cashflow.workflows.worker` |
| worker-agents | `python -m cashflow.workflows.agents_worker` (embed image: its default CMD) |
| outbox poller (Postgres mode) | `python -m cashflow.events.run --poller` |
| a consumer (Postgres / Kafka mode) | `python -m cashflow.events.run --consumer <name>` / `python -m cashflow.events.kafka_run --consumer <name>` |

All exec-form: SIGTERM reaches Python directly; the workers stop polling and let Temporal hand
unfinished activities to the next worker. Give pods a 30 s grace period.

## The embedding model cache (embed image)

The weights are not in the image. They go to `HF_HOME=/models`, a writable volume owned by
uid 10001, at the revision pinned in `backend/src/cashflow/llm/models.toml` (a Hugging Face
commit; changing it means re-recording and re-embedding, so it is not an environment setting).

```powershell
# fill the volume once (downloads only the files the model loads, then embeds one text)
docker run --rm -v cashflow_models:/models cashflow-backend-embed:dev python -m cashflow.llm.prefetch
# afterwards the worker needs no internet for the model:
#   HF_HUB_OFFLINE=1
```

RAM: ~2.7 GB per worker-agents process once bge-m3 is loaded (Compose limit 3.5 GB). On the
8 GB laptop run it (`--profile app-embed`) only with nothing else optional.

## Dev-only extras (not in any image)

The fake connectors read `corpus/` and replay reads `backend/tests/fixtures/llm/`; neither is
in an image. Mount them under `CASHFLOW_HOME` (`/app`) when a demo needs them, e.g.
`-v ./corpus:/app/corpus:ro`. Fakes are refused in `APP_ENV=prod` anyway.

## When something fails

| Symptom | Cause | Fix |
|---|---|---|
| `cashflow: invalid configuration, refusing to start` + a list | a required setting is missing or wrong | set the named variables (the message never prints values) |
| `can't load the JWT keys (/run/secrets/...)` | keys not mounted, or not readable by uid 10001 | `make images-keys`; check the mount |
| web container exits at start, `host not found in upstream "api"` | nginx resolves `API_UPSTREAM` at start | start the api first (Compose: `depends_on` healthy) |
| `Read-only file system` in a log | a library writes outside `/tmp` | point it at `/tmp` (env) or mount a volume; never drop `--read-only` |
| Trivy gate fails after a quiet week | a new fixed CVE in a base package | rebuild; bump the base digest if the tag moved |

## 6.4 additions

- **Slimmer venvs:** `backend/docker/prune-venv.sh` runs in the builder after every `uv sync` and
  removes build-only files from site-packages (temporalio's Rust sources, C/Cython sources,
  `*.pyi`, packages' `tests/`; never `testing/`). The build log prints `prune-venv: site-packages
  X KiB -> Y KiB`. Measured offline on the locked Linux wheels, bytecode compiled: 322 -> 298 MiB.
  If a package ever needs a removed file at run time, the smoke test's imports fail: delete the
  matching line in the script, never the gate.
- **Signing, SBOM, provenance and admission:** `docs/runbooks/supply-chain.md` (ADR-040).
