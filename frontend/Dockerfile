# Cashflow Copilot web: the Vite build served by unprivileged nginx (ADR-036).
#
#   docker build -t cashflow-web:dev frontend
#
# Runs as uid 101 on port 8080 with a read-only root filesystem (+ tmpfs /tmp). /api/,
# /webhooks/ and /.well-known/ are proxied to API_UPSTREAM (same origin for the cookie).
# Build context: frontend/ (see frontend/.dockerignore).

# -------------------------------------------------------------------------------- build
# node:22.23.5-trixie-slim (11 Nov 2026), multi-arch index digest (Docker Hub, 5 Dec 2026).
FROM node:22.23.5-trixie-slim@sha256:f0960f8dc047f358e3fb428f36ccba21732194fa5f0cac849f401e63e62fb9e6 AS build

WORKDIR /src

# The image ships npm 10.9.x, which crashes on this lockfile's tree (the reason `make
# fe-install` uses npm 11); the same pinned npm as package.json's packageManager.
RUN npm install --global --no-fund --no-audit npm@11.21.1

# Dependencies first: cached until the lockfile changes. Exactly what package-lock.json says.
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    npm ci --no-fund --no-audit

COPY index.html tsconfig.json vite.config.ts ./
COPY public ./public
COPY src ./src
# `npm run build` = type check + vite build (dist/ with hashed /assets/ names).
RUN npm run build

# ------------------------------------------------------------------------------ runtime
# nginx-unprivileged 1.30.7 (18 Nov 2026) on Alpine, by digest: runs as uid 101, listens on
# 8080, pid and temp files under /tmp. (The old nginxinc/ name stopped at an older 1.30.x.)
FROM nginx/nginx-unprivileged:1.30.7-alpine@sha256:0c53a1f2890c3526bfd201440f0fd3970e5b78f80630f58284aad0d34b5ec7bd AS runtime

ARG VERSION=dev
ARG REVISION=unknown
ARG CREATED=unknown
ARG SOURCE=https://github.com/mohamedsahadm786/cashflow-copilot-platform

LABEL org.opencontainers.image.title="cashflow-web" \
      org.opencontainers.image.description="Cashflow Copilot web app (React build) behind nginx" \
      org.opencontainers.image.source="${SOURCE}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.created="${CREATED}"

# Alpine security fixes released after the base image was built (5 Dec 2026: openssl,
# libxml2, busybox): the digest pins the base, the upgrade brings its packages to today's
# patch level; Trivy then gates what is left. No new packages are installed.
# The stock server block is replaced by ours (and its file would be edited at start by the
# IPv6 entrypoint script, which a read-only root filesystem refuses).
USER 0:0
RUN apk upgrade --no-cache \
 && rm -f /etc/nginx/conf.d/default.conf
USER 101:101

COPY --chown=root:root nginx/nginx.conf /etc/nginx/nginx.conf
COPY --chown=root:root nginx/snippets/ /etc/nginx/snippets/
COPY --chown=root:root nginx/templates/ /etc/nginx/templates/
COPY --chown=root:root --chmod=0755 nginx/05-cashflow-tmp-dirs.sh /docker-entrypoint.d/05-cashflow-tmp-dirs.sh
COPY --from=build --chown=root:root /src/dist/ /usr/share/nginx/html/

# envsubst renders the templates into the tmpfs; only API_UPSTREAM is substituted.
ENV API_UPSTREAM=http://api:8000 \
    NGINX_ENVSUBST_OUTPUT_DIR=/tmp/nginx/conf.d \
    NGINX_ENVSUBST_FILTER=^API_UPSTREAM$

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD ["wget", "--quiet", "--spider", "http://127.0.0.1:8080/healthz"]

# The base image's entrypoint and CMD (nginx -g 'daemon off;') are kept: exec form, so
# SIGTERM reaches nginx (fast shutdown); STOPSIGNAL SIGQUIT in the base = graceful.
