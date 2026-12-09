# Cashflow Copilot backend: ONE image, every process (ADR-036, BLUEPRINT 2.1).
#
#   docker build -t cashflow-backend:dev backend                          (target runtime)
#   docker build -t cashflow-backend-embed:dev --target runtime-embed backend
#
# The same image runs the api (default CMD), mcp, worker-workflows, worker-agents, the event
# processes and the migrations; only the command changes (docs/runbooks/images.md).
# Build context: backend/ (see backend/.dockerignore). Based on the uv Docker guide:
# https://docs.astral.sh/uv/guides/integration/docker/

# ------------------------------------------------------------------------------ builder
# python:3.13.18-slim-trixie (25 Oct 2026), the same patch as backend/.python-version.
FROM python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS builder

# uv 0.13.9 (17 Nov 2026), by digest.
COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /uvx /bin/

# Bytecode compiled at build time (the root fs is read-only at run time); copy, not hardlink,
# out of the cache mount; the image's own Python, never a downloaded one; no dev group.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_NO_DEV=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# 1. The dependencies only (the slow layer): cached until uv.lock or pyproject.toml change.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-dev --no-editable

# 2. Our package, installed as a wheel (no-editable): the venv is all the runtime needs.
#    Prompts, models.toml, event schemas, calibrations and migrations are package data.
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# 3. 6.4 (ADR-040): drop what no process ever imports or reads from site-packages, printing the
#    size before and after (the 500 MB gate is unchanged): build-only sources shipped inside
#    wheels (temporalio's Rust sdk-core + bridge sources, ~11 MB; C / Cython sources, ~8 MB),
#    type stubs (*.pyi, ~3.5 MB) and the packages' own `tests` folders (never `testing`:
#    temporalio.testing is a runtime module). The embed venv is pruned the same way below.
COPY --chmod=0755 docker/prune-venv.sh /usr/local/bin/prune-venv
RUN prune-venv /app/.venv

# ------------------------------------------------------------------------ builder-embed
# The same venv plus the `embed` group (sentence-transformers on CPU torch). torch comes from
# the PyTorch CPU index only (pyproject: tool.uv.sources + an explicit index); the check
# below fails the build if any CUDA / NVIDIA distribution got in anyway.
FROM builder AS builder-embed
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable --group embed \
 && prune-venv /app/.venv \
 && /app/.venv/bin/python -c "import importlib.metadata as m, sys; bad = sorted({d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower().startswith('nvidia') or 'cuda' in d.metadata['Name'].lower()}); sys.exit('CUDA/NVIDIA packages in the embed image: ' + ', '.join(bad)) if bad else print('no CUDA/NVIDIA packages')"

# ------------------------------------------------------------------------- runtime-base
# Shared by both runtime targets: the same Python digest, the non-root user, the labels.
FROM python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime-base

ARG VERSION=dev
ARG REVISION=unknown
ARG CREATED=unknown
ARG SOURCE=https://github.com/mohamedsahadm786/cashflow-copilot-platform

LABEL org.opencontainers.image.title="cashflow-backend" \
      org.opencontainers.image.description="Cashflow Copilot backend: api, mcp, workers, event processes, migrations" \
      org.opencontainers.image.source="${SOURCE}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.created="${CREATED}"

# Debian security fixes released after the base image was built (5 Dec 2026: openssl 3.5.10,
# zstd): the digest pins the base, the upgrade brings its packages to today's patch level.
# Trivy then gates what is left. No new packages are installed.
# A fixed numeric user (Kubernetes runAsUser / runAsNonRoot can check it), no home, no shell.
# The base image's pip is removed: nothing installs packages at run time (the venv is built
# by uv in the builder and has no pip), and pip's vendored packages (urllib3, msgpack,
# setuptools) were Trivy findings of their own.
RUN apt-get update \
 && apt-get upgrade --yes --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb \
 && groupadd --system --gid 10001 cashflow \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
            --shell /usr/sbin/nologin cashflow \
 && python -m pip uninstall --yes --quiet pip \
 && rm -rf /root/.cache

# CASHFLOW_HOME: where repo-relative paths start (config.py); nothing is baked under it.
# HOME=/tmp: libraries that write a cache under ~ land on the tmpfs, not the read-only root.
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CASHFLOW_HOME=/app \
    HOME=/tmp

WORKDIR /app

# Alembic's config (migrations are package data: script_location = cashflow.db:migrations).
#   docker run --rm -e DATABASE_MIGRATOR_URL=... cashflow-backend alembic -c /app/alembic.ini upgrade head
COPY alembic.ini /app/alembic.ini

EXPOSE 8000

# No HEALTHCHECK on purpose (Trivy DS026 waived in .trivyignore.yaml): one image runs many
# processes and the workers have no HTTP port; Kubernetes ignores HEALTHCHECK and uses its
# own probes (6.2); Compose defines a healthcheck per service where one makes sense.

# ------------------------------------------------------------------------ runtime-embed
# worker-agents with the local embedding model (bge-m3; ~2.7 GB of RAM when loaded).
# The weights are NOT in the image: they are fetched on first use (or by
# `python -m cashflow.llm.prefetch`) into HF_HOME, a writable volume, at the revision pinned
# in llm/models.toml. With a filled volume set HF_HUB_OFFLINE=1: no call to the hub.
FROM runtime-base AS runtime-embed

COPY --from=builder-embed /app/.venv /app/.venv

# /models exists in the image and belongs to the app user, so a new named volume mounted
# there inherits that owner (Docker copies a folder's owner into an empty volume).
RUN mkdir -p /models && chown 10001:10001 /models

ENV LOCAL_EMBEDDINGS=true \
    HF_HOME=/models \
    HF_HUB_DISABLE_TELEMETRY=1

USER 10001:10001

# Exec form: SIGTERM reaches Python itself (no shell in between); the worker drains.
CMD ["python", "-m", "cashflow.workflows.agents_worker"]

# ------------------------------------------------------------------------------ runtime
# The default target: everything except the embedding model.
FROM runtime-base AS runtime

COPY --from=builder /app/.venv /app/.venv

# worker-agents in this image runs without the local model: embedding steps fail fast and
# the workflows carry on (BLUEPRINT 3, LOCAL_EMBEDDINGS); `make embed-backfill` indexes later.
ENV LOCAL_EMBEDDINGS=false

USER 10001:10001

# The api. Exec form: SIGTERM reaches uvicorn directly; it stops accepting, finishes open
# requests (up to 20 s, inside Kubernetes' default 30 s grace period) and runs the lifespan
# shutdown. --proxy-headers: the client IP (rate limits) and scheme come from
# X-Forwarded-*, trusted only from FORWARDED_ALLOW_IPS (uvicorn's own variable; default
# 127.0.0.1; set it to the ingress / web proxy addresses or subnet).
CMD ["uvicorn", "--factory", "cashflow.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-access-log", "--timeout-graceful-shutdown", "20"]
