#!/bin/bash
# The instance metadata service hands out the server's AWS role. Only the backend containers
# (the `egress` network) may reach it; Odoo, web, proxy, Postgres, Redis and Temporal may not.
# Run at every boot (judge-firewall.service) and by every deploy. Idempotent.
set -euo pipefail
BACKEND_NET="${1:?CIDR of the backend network}"
IMDS=169.254.169.254/32
iptables -w -N JUDGE-IMDS 2>/dev/null || iptables -w -F JUDGE-IMDS
iptables -w -A JUDGE-IMDS -s "$BACKEND_NET" -j RETURN
iptables -w -A JUDGE-IMDS -j REJECT
iptables -w -C DOCKER-USER -d "$IMDS" -j JUDGE-IMDS 2>/dev/null \
  || iptables -w -I DOCKER-USER 1 -d "$IMDS" -j JUDGE-IMDS
echo "metadata service: backend containers only"
