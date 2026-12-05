#!/bin/sh
# Runs before the image's 20-envsubst-on-templates.sh: the rendered config goes to the tmpfs
# (the root filesystem is read-only), and envsubst needs the folder to exist and be writable.
set -eu
mkdir -p "${NGINX_ENVSUBST_OUTPUT_DIR:-/tmp/nginx/conf.d}"
