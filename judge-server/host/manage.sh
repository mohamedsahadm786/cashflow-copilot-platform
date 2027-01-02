#!/bin/bash
# The judge server's verbs (README.md). Called by the agent; also by hand as root:
#   sudo bash /opt/judge-server/current/host/manage.sh status
#
# State in /var/lib/judge-server: `data` = rehearsal | live (what the databases hold), `want` =
# all | no-jobs | none (what should run). Jobs = the three parts that act by themselves:
# worker-workflows, worker-agents, events. They must work on ONE server at a time for the same
# mailbox: a rehearsal copy has its mailboxes off, and a live copy is only made after the big
# setup's jobs were stopped (js.py cutover).
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.."
HERE="$PWD"
STATE="${STATE_DIR:-/var/lib/judge-server}"
export ENV_DIR="${ENV_DIR:-/etc/judge-server}"
JOBS=(worker-workflows worker-agents events)
FRONT=(temporal odoo api mcp web proxy)
mkdir -p "$STATE"
chmod 700 "$STATE"
set -a
# shellcheck disable=SC1091
. ./images.env
# shellcheck disable=SC1091
. ./site.env
: "${BACKEND_IMAGE:=$ECR_REGISTRY/cashflow-backend@$BACKEND_DIGEST}"
: "${BACKEND_EMBED_IMAGE:=$ECR_REGISTRY/cashflow-backend-embed@$BACKEND_EMBED_DIGEST}"
: "${WEB_IMAGE:=$ECR_REGISTRY/cashflow-web@$WEB_DIGEST}"
set +a

FILES=(-f compose.yaml)
[ -z "${COMPOSE_EXTRA:-}" ] || FILES+=(-f "$COMPOSE_EXTRA")
dc() { docker compose --project-directory "$HERE" "${FILES[@]}" "$@"; }
say() { echo "$(date -u +%H:%M:%S) $*"; }
get() { cat "$STATE/$1" 2>/dev/null || echo none; }
set_state() { echo "$2" > "$STATE/$1"; }
db() { dc ps -q postgres; }

# Start these and wait until each is healthy (its own check in compose.yaml).
up() {
  dc up -d "$@" > "$STATE/up.log" 2>&1 || { tail -15 "$STATE/up.log"; exit 1; }
  local deadline=$((SECONDS + ${WAIT_S:-900})) s state waiting
  while :; do
    waiting=""
    for s in "$@"; do
      state=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$(dc ps -aq "$s")")
      case "$state" in healthy|running) ;; *) waiting="$waiting $s($state)" ;; esac
    done
    [ -n "$waiting" ] || return 0
    [ "$SECONDS" -lt "$deadline" ] || { echo "NOT READY in time:$waiting"; cmd_diagnose; exit 1; }
    sleep 3
  done
}

one_at_a_time() {
  exec 9> "$STATE/lock"
  flock -w 1800 9 || { echo "another verb is still running"; exit 1; }
}

# ---------------------------------------------------------------- deploy
cmd_deploy() {
  python3 host/render.py "$HERE" "$ENV_DIR"
  if [ "${SKIP_PULL:-}" != yes ]; then
    mkdir -p /root/.docker
    printf '{"credHelpers": {"%s": "ecr-login"}}\n' "$ECR_REGISTRY" > /root/.docker/config.json
    say "pulling the images"
    dc --profile tools pull --quiet
  fi
  if [ "${SKIP_HOST:-}" != yes ]; then install_units; fi
  say "database"
  up postgres redis
  roles
  say "embedding model (downloaded once, ~2.3 GB, then checked)"
  dc run --rm -T models 2>&1 | tail -2
  docker image prune -f > /dev/null || true
  # A new version of this folder on a running server: apply it to what was running.
  case "$(get want)" in
    all) up "${FRONT[@]}"; up "${JOBS[@]}" ;;
    no-jobs) up "${FRONT[@]}" ;;
  esac
  say "deployed. Data: $(get data). Running: $(get want)"
}

install_units() {
  cat > /etc/systemd/system/judge-firewall.service <<'UNIT'
[Unit]
Description=Judge server: metadata service for the backend containers only
After=docker.service
Requires=docker.service
[Service]
Type=oneshot
ExecStart=/bin/bash /opt/judge-server/current/host/firewall.sh 10.77.1.0/24
[Install]
WantedBy=multi-user.target
UNIT
  cat > /etc/systemd/system/judge-backup.service <<'UNIT'
[Unit]
Description=Judge server: daily backup to S3
[Service]
Type=oneshot
ExecStart=/bin/bash /opt/judge-server/current/host/manage.sh backup
UNIT
  cat > /etc/systemd/system/judge-backup.timer <<'UNIT'
[Unit]
Description=Judge server: daily backup, 02:30 Dubai
[Timer]
OnCalendar=*-*-* 22:30:00 UTC
Persistent=true
[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload
  systemctl enable judge-firewall.service judge-backup.timer > /dev/null 2>&1
  systemctl restart judge-firewall.service
  systemctl start judge-backup.timer
  say "firewall and daily backup installed"
}

roles() {
  docker exec "$(db)" sh -c 'rm -rf /restore && mkdir -p /restore'
  docker cp -q copy/. "$(db):/restore/"
  docker exec --env-file "$(roles_env)" -u postgres "$(db)" \
    psql -qX -v ON_ERROR_STOP=1 -d postgres -f /restore/roles.sql > /dev/null
}
# `docker exec --env-file` takes values as they are, so without Compose's quotes.
roles_env() {
  (umask 077; sed "s/='\(.*\)'$/=\1/" "$ENV_DIR/roles.env" > "$STATE/roles.plain")
  echo "$STATE/roles.plain"
}

# ---------------------------------------------------------------- restore
cmd_restore() {
  local from="$1" mode="$2" work="$STATE/incoming" old
  if [ "$(get data)" = live ] && [ "$(get want)" = all ]; then
    echo "REFUSED: this server is the live one; a restore would throw away what people did here"
    exit 1
  fi
  say "stopping everything except the database"
  halt "${JOBS[@]}" "${FRONT[@]}"
  set_state want none
  rm -rf "$work"
  mkdir -p "$work"
  fetch "$from" "$work"
  roles
  docker exec "$(db)" mkdir -p /restore/in
  docker cp -q "$work/." "$(db):/restore/in/"
  docker exec "$(db)" chown -R postgres:postgres /restore
  set_state data broken   # until every check below has passed
  old=$(sed -n 's/^ODOO_URL=//p' "$work/source.env" 2>/dev/null || true)
  docker exec --env-file "$(roles_env)" -e ODOO_DATABASES="$ODOO_DATABASES" \
    -e OLD_ODOO_URL="$old" -e NEW_ODOO_URL="https://$ODOO_HOST" -u postgres "$(db)" \
    bash /restore/restore.sh /restore/in "$mode"
  docker run --rm -i --network none --user 0 --entrypoint sh -v judge_odoo:/data "$ODOO_IMAGE" -ec \
    'rm -rf /data/filestore /data/sessions; tar xzf - -C /data; chown -R 10001:10001 /data' < "$work/filestore.tgz"
  hash_filestore > "$work/filestore.now"
  cmp -s "$work/filestore.sha256" "$work/filestore.now" \
    || { echo "STOP: Odoo's files are NOT the same as the source"; exit 1; }
  say "Odoo's files: $(wc -l < "$work/filestore.now") files, every one the same by SHA-256"
  docker exec "$(db)" rm -rf /restore
  rm -rf "$work"
  dc restart redis > /dev/null 2>&1   # no cache or counter of the data that was here before
  say "secrets sealed on the big setup, opened here with the same key"
  dc run --rm -T -v "$HERE/copy:/copy:ro" schedules python /copy/open_sealed.py \
    || { echo "STOP: a copied connection can't be opened here"; exit 1; }
  if [ "$mode" = rehearsal ]; then temporal_schema; fi
  set_state data "$mode"
  say "restored and checked: $mode. Nothing runs yet: use start"
}
hash_filestore() {
  docker run --rm --network none --user 0 --entrypoint bash -v judge_odoo:/data:ro -v "$HERE/copy:/copy:ro" \
    "$ODOO_IMAGE" -c '. /copy/lib.sh; hash_files /data'
}
fetch() {
  if [ -n "${LOCAL_COPIES:-}" ]; then cp "$LOCAL_COPIES/$1/"* "$2/"; else python3 host/s3.py get "$OPS_BUCKET" "$1" "$2"; fi
}

temporal_schema() {  # the chart's two schema jobs, on empty databases
  local name dir
  for name in temporal temporal_visibility; do
    dir=$([ "$name" = temporal ] && echo temporal || echo visibility)
    dc run --rm -T -e SQL_DATABASE="$name" --entrypoint sh temporal-tools -ec \
      "temporal-sql-tool setup-schema -v 0.0 && temporal-sql-tool update-schema --schema-dir /etc/temporal/schema/postgresql/v12/$dir/versioned" \
      > "$STATE/temporal-schema.log" 2>&1 || { tail -5 "$STATE/temporal-schema.log"; exit 1; }
  done
  say "Temporal: empty schema ready"
}

# ---------------------------------------------------------------- start / stop
halt() { dc stop -t 60 "$@" > "$STATE/stop.log" 2>&1 || { tail -5 "$STATE/stop.log"; exit 1; }; }

cmd_start() {
  local data
  data=$(get data)
  case "$data" in
    rehearsal|live) ;;
    *) echo "REFUSED: no checked data here (data: $data): restore first"; exit 1 ;;
  esac
  say "starting (data: $data)"
  up temporal
  dc run --rm -T --entrypoint sh temporal-tools -ec \
    'temporal operator namespace describe -n default > /dev/null 2>&1 || temporal operator namespace create -n default --retention 3d > /dev/null'
  up "${FRONT[@]}"
  set_state want no-jobs
  # Exactly the schedules the database asks for (a mailbox that is off gets none).
  dc run --rm -T schedules > "$STATE/schedules.log" 2>&1 || { tail -5 "$STATE/schedules.log"; exit 1; }
  say "schedules: $(grep -cE '^(created|updated|unchanged|deleted)' "$STATE/schedules.log" || true)"
  up "${JOBS[@]}"
  set_state want all
  say "everything runs"
}

cmd_stop() {
  if [ "$1" = jobs ]; then
    halt "${JOBS[@]}"
    local left
    left=$(dc ps --status running -q "${JOBS[@]}" | wc -l)
    [ "$left" = 0 ] || { echo "STOP FAILED: $left job container(s) still run"; exit 1; }
    [ "$(get want)" != all ] || set_state want no-jobs
    say "background jobs stopped; the pages still open"
  else
    halt "${JOBS[@]}" "${FRONT[@]}"
    set_state want none
    say "stopped (the database stays up, the data stays)"
  fi
}

# ---------------------------------------------------------------- backup
cmd_backup() {
  local data stamp work="$STATE/outgoing"
  data=$(get data)
  case "$data" in
    rehearsal|live) ;;
    *) echo "nothing to back up yet (data: $data)"; exit 0 ;;
  esac
  stamp=$(date -u +%Y%m%d-%H%M%S)
  rm -rf "$work"
  mkdir -p "$work"
  docker exec "$(db)" sh -c 'rm -rf /backup && install -d -o postgres -g postgres -m 700 /backup'
  docker cp -q copy/. "$(db):/backup/"
  docker exec "$(db)" chown -R postgres:postgres /backup
  docker exec -u postgres -e ODOO_DATABASES="$ODOO_DATABASES" "$(db)" bash /backup/backup.sh /backup/out
  docker cp -q "$(db):/backup/out/." "$work/"
  docker exec "$(db)" rm -rf /backup
  docker run --rm --network none --user 0 --entrypoint tar -v judge_odoo:/data:ro "$ODOO_IMAGE" \
    czf - -C /data filestore > "$work/filestore.tgz"
  # shellcheck source=../copy/lib.sh
  (mkdir "$work/x" && tar xzf "$work/filestore.tgz" -C "$work/x" && . copy/lib.sh && hash_files "$work/x") \
    > "$work/filestore.sha256"
  rm -rf "$work/x"
  echo "ODOO_URL=https://$ODOO_HOST" > "$work/source.env"
  if [ -n "${LOCAL_COPIES:-}" ]; then
    mkdir -p "$LOCAL_COPIES/backups/$stamp"
    cp "$work/"* "$LOCAL_COPIES/backups/$stamp/"
  else
    python3 host/s3.py put "$work" "$OPS_BUCKET" "backups/$stamp"
  fi
  say "backup backups/$stamp ($(du -sh "$work" | cut -f1))"
  rm -rf "$work"
}

# ---------------------------------------------------------------- looking
service_of() { docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}}' "$1"; }

cmd_status() {
  echo "data: $(get data)   running: $(get want)"
  local id
  for id in $(dc ps -aq); do
    docker inspect -f '{{printf "%-18s" (index .Config.Labels "com.docker.compose.service")}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}} restarts={{.RestartCount}}' "$id"
  done | sort
  df -h / | tail -1 | awk '{print "disk: " $3 " used, " $4 " free"}'
  free -m | awk '/^Mem/ {print "memory: " $3 " MiB used, " $7 " MiB available of " $2} /^Swap/ {print "swap: " $3 " MiB used of " $2}'
}

cmd_measure() {
  local id cg now peak max oom sum=0
  printf '%-18s %10s %10s %10s %10s %6s\n' part "now MiB" "peak MiB" "limit MiB" "swap MiB" "killed"
  for id in $(dc ps -q); do
    cg=/sys/fs/cgroup$(awk -F: '$1 == 0 {print $3}' "/proc/$(docker inspect -f '{{.State.Pid}}' "$id")/cgroup")
    # now = without the file cache the kernel can take back at once; peak includes all cache.
    now=$(($(cat "$cg/memory.current") - $(awk '/^inactive_file/ {print $2}' "$cg/memory.stat")))
    peak=$(cat "$cg/memory.peak")
    max=$(cat "$cg/memory.max")
    oom=$(awk '/^oom_kill / {print $2}' "$cg/memory.events")
    printf '%-18s %10d %10d %10s %10d %6s\n' "$(service_of "$id")" $((now >> 20)) $((peak >> 20)) \
      "$([ "$max" = max ] && echo - || echo $((max >> 20)))" $(($(cat "$cg/memory.swap.current") >> 20)) "$oom"
    sum=$((sum + now))
  done
  printf '%-18s %10d\n' "all parts" $((sum >> 20))
  free -m
}

# What failed and the last error lines. The agent blanks e-mail addresses and tokens.
cmd_diagnose() {
  cmd_status
  local id
  for id in $(dc ps -aq); do
    echo "== $(service_of "$id") $(docker inspect -f 'exit={{.State.ExitCode}} oom={{.State.OOMKilled}}' "$id")"
    docker logs --tail 400 "$id" 2>&1 | grep -iE 'error|fatal|emerg|traceback|panic|refused' | grep -v bf-error-rate | tail -8 | cut -c1-400 || true
  done
  journalctl -k --since -2h --no-pager 2>/dev/null | grep -iE 'out of memory|oom-kill' | tail -5 || true
}

verb="${1:-status}"
shift || true
case "$verb" in
  deploy|backup|start) one_at_a_time; "cmd_$verb" ;;
  restore) one_at_a_time; cmd_restore "${1:?}" "${2:?}" ;;
  stop) one_at_a_time; cmd_stop "${1:?all or jobs}" ;;
  status|measure|diagnose) "cmd_$verb" ;;
  *) echo "unknown verb: $verb"; exit 2 ;;
esac
