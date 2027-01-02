# ruff: noqa: T201, S603, S607, S310, S608, S104, S105  (a CI proof: it prints and runs docker)
"""The free proof: the whole judge server on a GitHub runner, before any AWS machine exists.

    sudo -E python3 judge-server/ci/full.py <checkout of the running version>

Real here: the images built from the commit that runs in the big setup, compose.yaml, the
memory limits, the embedding model, Odoo with its modules, Temporal, the agent and every verb,
the export with its FORCE ROW LEVEL SECURITY source, the restore and its checks.
Replaced here: S3 by RustFS, KMS by a local key (so APP_ENV=test), Secrets Manager by a file,
CloudFront by plain HTTP with its header. Not here: Gmail, Salesforce and the LLM (no login in
CI; the LLM's memory use is the provider's, not ours).

The 8 GB machine: every container runs in one cgroup of 7,100 MiB of memory, 4 GiB of swap and
2 CPUs. An m7i-flex.large shows ~7,700 MiB to Linux; ~600 MiB are kept for the system, Docker
and the agent. Every check must hold; the exit code is the number of failures.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SRC = Path(sys.argv[1]).resolve()
JS = Path(__file__).resolve().parents[1]
ROOT = JS.parent
sys.path[:0] = [str(JS), str(JS / "host")]
import js  # noqa: E402

SLICE_MIB = 7100
APP, ODOO = "app.judge.test", "odoo.judge.test"
BUCKET_OPS, BUCKET_DOCS = "ops", "documents"
CURRENT = Path("/opt/judge-server/current")
EXPORT_IMAGE = next(
    x.split("image:", 1)[1].strip()
    for x in (ROOT / "deploy/helm/eks-platform/values.yaml").read_text(encoding="utf-8").splitlines()
    if "cloudnative-pg/postgresql" in x
)
PASSWORD = "Ci-" + secrets.token_urlsafe(18)
failures: list[str] = []


def sh(*cmd: str, stdin: str | bytes | None = None, check: bool = True, quiet: bool = False, **kw: Any) -> str:
    data = stdin.encode() if isinstance(stdin, str) else stdin
    done = subprocess.run(cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False, **kw)
    out = done.stdout.decode(errors="replace")
    if done.returncode and check:
        print(out[-6000:])
        sys.exit(f"FAILED ({done.returncode}): {' '.join(cmd)[:300]}")
    if not quiet and out.strip():
        print(out.rstrip()[-3000:], flush=True)
    return out


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  ' + detail if detail else ''}", flush=True)
    if not ok:
        failures.append(name)


def title(text: str) -> None:
    print(f"\n=== {time.strftime('%H:%M:%S')} {text}", flush=True)


# ------------------------------------------------------------------ the stand-ins
def images_env() -> dict[str, str]:
    lines = (JS / "images.env").read_text(encoding="utf-8").splitlines()
    return dict(x.split("=", 1) for x in lines if x and not x.startswith("#"))


def prepare() -> dict[str, str]:
    title("stand-ins: RustFS for S3, a secret file, the 8 GB cgroup, the agent's service")
    Path("/etc/systemd/system/judge.slice").write_text(
        f"[Slice]\nMemoryMax={SLICE_MIB}M\nMemorySwapMax=4G\nCPUQuota=200%\n", encoding="ascii"
    )
    sh("systemctl", "daemon-reload")
    sh("systemctl", "start", "judge.slice")
    access, secret = "ci" + secrets.token_hex(8), secrets.token_hex(20)
    sh("docker", "run", "-d", "--name", "s3", "-p", "127.0.0.1:9000:9000", "-e", f"RUSTFS_ACCESS_KEY={access}",
       "-e", f"RUSTFS_SECRET_KEY={secret}", "rustfs/rustfs:1.0.5", quiet=True)  # fmt: skip
    env = {
        "AWS_ACCESS_KEY_ID": access,
        "AWS_SECRET_ACCESS_KEY": secret,
        "AWS_ENDPOINT_URL_S3": "http://127.0.0.1:9000",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        # RustFS, not S3: only send the checksums a server asks for.
        "AWS_REQUEST_CHECKSUM_CALCULATION": "when_required",
        "AWS_RESPONSE_CHECKSUM_VALIDATION": "when_required",
        "OPS_BUCKET": BUCKET_OPS,
        "CGROUP_PARENT": "judge.slice",
        "SKIP_PULL": "yes",
        "WAIT_S": "420",
        "BACKEND_IMAGE": "cashflow-backend:ci",
        "BACKEND_EMBED_IMAGE": "cashflow-backend-embed:ci",
        "WEB_IMAGE": "cashflow-web:ci",
        "SECRET_FILE": "/root/ci-secret.json",
        "APP_OVERRIDES": "/root/ci-overrides.json",
    }
    os.environ.update(env)
    for _ in range(60):
        if subprocess.run(["curl", "-fsS", "http://127.0.0.1:9000/health/ready"], capture_output=True, check=False).returncode == 0:
            break
        time.sleep(1)
    for bucket in (BUCKET_OPS, BUCKET_DOCS):
        sh("aws", "s3api", "create-bucket", "--bucket", bucket, quiet=True)
    pair = js.infra.jwt_pair(Path("/root"))
    values = {k: secrets.token_hex(24) for k in ("POSTGRES_PASSWORD", "APP_DB_PASSWORD", "MIGRATOR_DB_PASSWORD",
              "TEMPORAL_DB_PASSWORD", "ODOO_DB_PASSWORD", "REDIS_PASSWORD", "ORIGIN_SECRET")}  # fmt: skip
    values["APP_ENV_JSON"] = json.dumps({
        "OPENROUTER_API_KEY": "ci-no-real-key", "SSO_FLOW_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
        "PLATFORM_BOOTSTRAP_TOKEN": secrets.token_urlsafe(32)})  # fmt: skip
    values["GMAIL_JSON"] = json.dumps({"GMAIL_OAUTH_CLIENT_ID": "ci", "GMAIL_OAUTH_CLIENT_SECRET": "ci",
        "GMAIL_PUSH_SERVICE_ACCOUNT": "ci@example.com", "GMAIL_PUBSUB_TOPIC": "projects/ci/topics/ci"})  # fmt: skip
    values["JWT_JSON"] = json.dumps(pair)
    values["ODOO_ADMIN_JSON"] = json.dumps({"password": PASSWORD, "master_password": secrets.token_hex(16),
        "connector_key": secrets.token_hex(20), "seed_key": secrets.token_hex(20)})  # fmt: skip
    write_private("/root/ci-secret.json", json.dumps(values))
    write_private("/root/ci-overrides.json", json.dumps({
        "APP_ENV": "test", "KMS_KEY_ID": None, "AWS_REGION": None,
        "LOCAL_MASTER_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
        "S3_ENDPOINT_URL": "http://s3:9000", "S3_ACCESS_KEY": access, "S3_SECRET_KEY": secret,
        "S3_REGION": "us-east-1"}))  # fmt: skip
    # The real agent, as on the server.
    Path("/opt/judge-agent").mkdir(parents=True, exist_ok=True)
    shutil.copy(JS / "host/agent.py", "/opt/judge-agent/agent.py")
    write_private("/etc/judge-agent.env", "".join(f"{k}={v}\n" for k, v in env.items()))
    Path("/etc/systemd/system/judge-agent.service").write_text(
        "[Service]\nEnvironmentFile=/etc/judge-agent.env\nExecStart=/usr/bin/python3 /opt/judge-agent/agent.py\n"
        "Restart=always\nRestartSec=2\n", encoding="ascii")  # fmt: skip
    sh("systemctl", "daemon-reload")
    sh("systemctl", "start", "judge-agent")
    return values


def write_private(path: str, text: str) -> None:
    Path(path).touch(mode=0o600)
    Path(path).write_text(text, encoding="utf-8")


def verb(name: str, *args: str, expect: int = 0, **extra: str) -> str:
    code, log = js.agent(BUCKET_OPS, name, *args, **extra)
    check(f"verb {name} {' '.join(args)}".strip() + (f" is refused ({code})" if expect else ""),
          (code == 0) if expect == 0 else (code != 0))  # fmt: skip
    if expect == 0 and code != 0:
        js.agent(BUCKET_OPS, "diagnose")
        finish()
    return log


def deploy() -> None:
    title("deploy: a bundle, its checksum, the agent")
    site = {"region": "us-east-1", "ecr_registry": "none", "kms_key_arn": "none", "documents_bucket": BUCKET_DOCS,
            "ops_bucket": BUCKET_OPS, "secret_name": "none", "app_host": APP, "odoo_host": ODOO}  # fmt: skip
    data = js.bundle(site)
    sha = hashlib.sha256(data).hexdigest()
    js.s3_put(BUCKET_OPS, f"bundles/{sha}.tgz", data)
    verb("deploy", bundle=f"bundles/{sha}.tgz", sha256="0" * 64, expect=2)
    verb("reboot", expect=2)
    verb("deploy", bundle=f"bundles/{sha}.tgz", sha256=sha)
    verb("start", expect=1)  # no data yet
    sh("docker", "network", "connect", "--alias", "s3", "judge_data", "s3")


# ------------------------------------------------------------------ the source
def dc(*args: str, **kw: Any) -> str:
    extra = {**os.environ, **images_env(), "ENV_DIR": "/etc/judge-server"}
    return sh("docker", "compose", "--project-directory", str(CURRENT), "-f", str(CURRENT / "compose.yaml"),
              *args, env=extra, **kw)  # fmt: skip


def psql(sql: str, db: str = "cashflow", role: str = "", quiet: bool = True) -> str:
    step = f"SET ROLE {role};\n" if role else ""
    return dc("exec", "-T", "-u", "postgres", "postgres", "psql", "-qAtX", "-v", "ON_ERROR_STOP=1", "-d", db,
              stdin=step + sql, quiet=quiet)  # fmt: skip


def seed_source(x: dict[str, str]) -> None:
    title("the source: the big setup's databases, made by the big setup's own steps")
    for db, owner in (("cashflow", "cashflow_migrator"), ("temporal", "temporal"), ("temporal_visibility", "temporal"),
                      ("rimalcrest", "odoo"), ("company2", "odoo")):  # fmt: skip
        psql(f'CREATE DATABASE "{db}" OWNER "{owner}"', "postgres")
        psql(f'ALTER SCHEMA public OWNER TO "{owner}"', db)
    psql("CREATE EXTENSION vector; CREATE EXTENSION pg_trgm; REVOKE CREATE ON SCHEMA public FROM PUBLIC;"
         "GRANT USAGE ON SCHEMA public TO cashflow_app;"
         "ALTER DEFAULT PRIVILEGES FOR ROLE cashflow_migrator IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO cashflow_app;"
         "ALTER DEFAULT PRIVILEGES FOR ROLE cashflow_migrator IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO cashflow_app;")  # fmt: skip
    for db in ("rimalcrest", "company2"):
        psql("CREATE EXTENSION pg_trgm", db, "odoo")
    dc("run", "--rm", "-T", "migrate", quiet=True)
    for db, folder in (("temporal", "temporal"), ("temporal_visibility", "visibility")):
        dc("run", "--rm", "-T", "-e", f"SQL_DATABASE={db}", "--entrypoint", "sh", "temporal-tools", "-ec",
           "temporal-sql-tool setup-schema -v 0.0 && temporal-sql-tool update-schema --schema-dir "
           f"/etc/temporal/schema/postgresql/v12/{folder}/versioned", quiet=True)  # fmt: skip
    dc("up", "-d", "--wait", "temporal", quiet=True)
    dc("run", "--rm", "-T", "--entrypoint", "sh", "temporal-tools", "-ec",
       "temporal operator namespace create -n default --retention 3d", quiet=True)  # fmt: skip

    title("Odoo: the big setup's setup.sh (base, Invoicing, the UAE chart; two companies)")
    admin = json.loads(x["ODOO_ADMIN_JSON"])
    setup = Path("/root/odoo-setup")
    shutil.copytree(SRC / "deploy/helm/odoo/files", setup, dirs_exist_ok=True)
    script = (setup / "setup.sh").read_text(encoding="utf-8")
    (setup / "setup.sh").write_text(script.replace("db_sslmode = verify-full", "db_sslmode = prefer"), encoding="utf-8")
    sh("docker", "run", "--rm", "-u", "0", "--entrypoint", "sh", "-v", "judge_odoo:/d", images_env()["ODOO_IMAGE"],
       "-c", "mkdir -p /d/filestore && chown -R 10001:10001 /d")  # fmt: skip
    odoo_env = {
        "ODOO_DATABASE": "rimalcrest", "ODOO_EXTRA_DATABASES": "company2|Demo Company 2 LLC|100000000000102",
        "ODOO_DB_MAXCONN": "8", "ODOO_CRON_THREADS": "1", "TENANT_NAME": "Rimalcrest Distribution LLC",
        "TENANT_TRN": "100000000000099", "ODOO_BASE_URL": "https://old-odoo.example", "ODOO_ADMIN_PASSWORD": admin["password"],
        "ODOO_MASTER_PASSWORD": admin["master_password"], "ODOO_CONNECTOR_KEY": admin["connector_key"],
        "ODOO_SEED_KEY": admin["seed_key"]}  # fmt: skip
    flags = [y for k, v in odoo_env.items() for y in ("-e", f"{k}={v}")]
    run_dir = Path("/root/odoo-run")
    run_dir.mkdir(exist_ok=True)
    os.chown(run_dir, 10001, 10001)
    os.chmod("/root", 0o755)  # the setup folder is read by uid 10001 (a throw-away runner)
    out = sh("docker", "run", "--rm", "--network", "judge_data", "-u", "10001:10001", "--tmpfs",
             "/tmp:size=512m,mode=1777", "-v", f"{setup}:/setup:ro", "-v", f"{run_dir}:/run/odoo",
             "-v", "judge_odoo:/var/lib/odoo", "-e", "HOME=/var/lib/odoo", "-e", "LOGNAME=odoo",
             "-e", "PGHOST=postgres", "-e", "PGPORT=5432", "-e", "PGUSER=odoo", "-e", f"PGPASSWORD={x['ODOO_DB_PASSWORD']}",
             *flags, "--entrypoint", "sh", images_env()["ODOO_IMAGE"], "/setup/setup.sh", quiet=True)  # fmt: skip
    check("Odoo is set up by the big setup's own script", "Odoo company2 is set up" in out)
    dc("up", "-d", "--wait", "odoo", quiet=True)

    title("the demo company: the big setup's seed Job (Odoo data, sync, documents, matching)")
    sh("chmod", "-R", "a+rX", str(SRC))
    seed_env = {"SERVICE_NAME": "seed", "APP_ENV": "test", "LLM_MODE": "replay", "CASHFLOW_HOME": "/seed",
                "ODOO_URL": "http://odoo.odoo.svc.cluster.local:8069", "ODOO_DB": "rimalcrest",
                "ODOO_API_KEY": admin["connector_key"], "ODOO_ADMIN_API_KEY": admin["seed_key"],
                "DEMO_PASSWORD": PASSWORD}  # fmt: skip
    flags = [y for k, v in seed_env.items() for y in ("-e", f"{k}={v}")]
    dc("run", "--rm", "-T", *flags, "-v", f"{SRC}:/seed:ro", "schedules", "python", "-m", "cashflow.demo.cloud_seed")
    # A second company and a mailbox that is ON, so the copy has both to deal with. Rows are
    # cloned with new ids; written by the superuser (the app's own role could not).
    psql("""
DO $$
DECLARE a uuid; b uuid := gen_random_uuid(); r record;
BEGIN
  SELECT id INTO a FROM tenants WHERE slug = 'rimalcrest';
  INSERT INTO tenants SELECT (jsonb_populate_record(t, jsonb_build_object('id', b, 'slug', 'second-co', 'name', 'شركة ثانية LLC'))).* FROM tenants t WHERE id = a;
  INSERT INTO customers SELECT (jsonb_populate_record(c, jsonb_build_object('id', gen_random_uuid(), 'tenant_id', b, 'parent_customer_id', NULL))).* FROM customers c WHERE tenant_id = a;
  INSERT INTO connections (tenant_id, kind, display_name, config) VALUES (a, 'gmail', 'AR mailbox', '{"mailbox": "ar@example.com"}');
  INSERT INTO connections (tenant_id, kind, display_name, config) VALUES (b, 'odoo', 'Odoo by its public address',
    '{"url": "https://old-odoo.example", "database": "company2", "login": "x"}');
END $$;""")
    rows = psql("SELECT count(*) FROM tenants").strip()
    check("the source has two companies", rows == "2", rows)


# ------------------------------------------------------------------ export -> restore
def export(x: dict[str, str]) -> str:
    title("export: the pod's image and rights, next to a database that forces row-level security")
    forced = psql("SELECT count(*) FROM pg_class WHERE relrowsecurity AND relforcerowsecurity AND relnamespace = 'public'::regnamespace").strip()
    power = psql("SELECT count(*) FROM pg_roles WHERE rolname = 'cashflow_migrator' AND (rolsuper OR rolbypassrls)").strip()
    check("the source forces row-level security and its owner can't bypass it", int(forced) > 20 and power == "0",
          f"{forced} tables")  # fmt: skip
    plain = subprocess.run(
        ["docker", "run", "--rm", "--network", "judge_data", "-e", "PGHOST=postgres", "-e", "PGUSER=cashflow_migrator",
         "-e", f"PGPASSWORD={x['MIGRATOR_DB_PASSWORD']}", "--entrypoint", "pg_dump", EXPORT_IMAGE, "-d", "cashflow", "-f", "/dev/null"],
        capture_output=True, text=True, check=False)  # fmt: skip
    check("an ordinary pg_dump really stops on it (the reason for export.sh)",
          plain.returncode != 0 and "row-level security" in plain.stderr)  # fmt: skip
    copy_id = js.now_id()
    out = Path("/root/copies") / copy_id
    out.mkdir(parents=True)
    os.chown(out, 26, 26)
    print(sh("docker", "run", "--rm", "--network", "judge_data", "-u", "26:26", "--read-only", "--cap-drop", "ALL",
             "--memory", "256m", "--tmpfs", "/tmp:size=64m,mode=1777", "-v", f"{JS / 'copy'}:/copy:ro", "-v", f"{out}:/out",
             "-e", "HOME=/tmp", "-e", "PGHOST=postgres", "-e", "OUT=/out", "-e", "WITH_TEMPORAL=yes",
             "-e", "ODOO_DATABASES=rimalcrest company2", "-e", f"MIGRATOR_PASSWORD={x['MIGRATOR_DB_PASSWORD']}",
             "-e", f"TEMPORAL_PASSWORD={x['TEMPORAL_DB_PASSWORD']}", "-e", f"ODOO_PASSWORD={x['ODOO_DB_PASSWORD']}",
             "--entrypoint", "bash", EXPORT_IMAGE, "/copy/export.sh", quiet=True))  # fmt: skip
    js.check_sums(out)
    with open(out / "filestore.tgz", "wb") as f:
        subprocess.run(["docker", "compose", "-p", "judge", "exec", "-T", "odoo", "tar", "czf", "-", "-C", "/var/lib/odoo", "filestore"],
                       stdout=f, check=True, cwd=CURRENT, env={**os.environ, **images_env(), "ENV_DIR": "/etc/judge-server"})  # fmt: skip
    hashes = sh("docker", "run", "--rm", "--network", "none", "-u", "0", "--entrypoint", "bash", "-v", "judge_odoo:/data:ro",
                "-v", f"{JS / 'copy'}:/copy:ro", images_env()["ODOO_IMAGE"], "-c", ". /copy/lib.sh; hash_files /data", quiet=True)
    (out / "filestore.sha256").write_text(hashes, encoding="utf-8")
    (out / "source.env").write_text("ODOO_URL=https://old-odoo.example\n", encoding="utf-8")
    sh("aws", "s3", "cp", str(out), f"s3://{BUCKET_OPS}/copies/{copy_id}/", "--recursive", "--only-show-errors")
    manifest = (out / "cashflow.manifest").read_text(encoding="utf-8").splitlines()
    psql_total = sum(int(y) for y in psql(
        "SELECT (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM %I', relname), false, true, '')))[1]::text"
        " FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'").split())  # fmt: skip
    exported = sum(int(y.split("|")[2]) for y in manifest)
    check("the superuser counts as many rows as the export read", psql_total == exported, f"{exported} rows, {len(manifest)} table lines")
    return copy_id


def restores(copy_id: str) -> None:
    title("restore: a copy with one wrong row must be refused")
    bad = time.strftime("%Y%m%d-%H%M%S", time.gmtime(time.time() - 86400))
    good, broken = Path("/root/copies") / copy_id, Path("/root/copies") / bad
    shutil.copytree(good, broken)
    lines = (broken / "cashflow.manifest").read_text(encoding="utf-8").splitlines()
    i = next(n for n, y in enumerate(lines) if "|invoices|" in y and y.split("|")[2] != "0")
    scope, table, n, mark = lines[i].split("|")
    lines[i] = f"{scope}|{table}|{n}|{mark[::-1]}"  # the same number of rows, other content
    (broken / "cashflow.manifest").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sums = [f"{hashlib.sha256((broken / y.split()[1]).read_bytes()).hexdigest()}  {y.split()[1]}"
            for y in (broken / "SHA256SUMS").read_text(encoding="utf-8").splitlines()]  # fmt: skip
    (broken / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")
    sh("aws", "s3", "cp", str(broken), f"s3://{BUCKET_OPS}/copies/{bad}/", "--recursive", "--only-show-errors")
    log = verb("restore", f"copies/{bad}", "rehearsal", expect=1)
    check("the difference is named", "NOT the same as the source" in log and "invoices" in log)
    verb("start", expect=1)

    title("restore: the real copy, rehearsal mode")
    log = verb("restore", f"copies/{copy_id}", "rehearsal")
    check("every database arrived the same", log.count("PASS, every table has the same content") == 3)
    check("Odoo's files: every one the same by SHA-256", "every one the same by SHA-256" in log)
    check("the sealed Odoo login opens with the key", "PASS odoo login: 1 opened, 0 not" in log)
    check("the mailbox is off in a rehearsal", "mailboxes switched on in this copy: 0" in log)
    url = psql("SELECT config->>'url' FROM connections WHERE display_name = 'Odoo by its public address'").strip()
    check("an Odoo connection by public address follows to the new one", url == f"https://{ODOO}", url)
    base = psql("SELECT value FROM ir_config_parameter WHERE key = 'web.base.url'", "rimalcrest").strip()
    check("Odoo's own links use the new address", base == f"https://{ODOO}", base)


def documents() -> None:
    title("documents: bucket to bucket, every file by SHA-256; a wrong key opens nothing")
    sh("aws", "s3api", "create-bucket", "--bucket", "documents2", quiet=True)
    a, b = f"s3://{BUCKET_DOCS}/tenants/", "s3://documents2/tenants/"
    js.copy_objects(a, b)
    first = sorted(js.object_hashes(a))
    check("there were documents to copy", len(first) > 10, str(len(first)))
    sh("aws", "s3", "cp", "-", f"{b}{first[0]}", stdin="changed", quiet=True)
    check("one changed document is noticed", js.object_hashes(a) != js.object_hashes(b))
    other = base64.b64encode(secrets.token_bytes(32)).decode()
    out = dc("run", "--rm", "-T", "-e", f"LOCAL_MASTER_KEY={other}", "-v", f"{CURRENT}/copy:/copy:ro", "schedules",
             "python", "/copy/open_sealed.py", quiet=True, check=False)  # fmt: skip
    check("with another key the sealed login does NOT open (so the check means something)", "FAIL odoo login" in out)


# ------------------------------------------------------------------ the app
class Web:
    def __init__(self, origin_secret: str) -> None:
        self.secret = origin_secret
        self.token = ""
        self.cookie = ""

    def call(self, path: str, host: str = APP, method: str = "GET", body: bytes | None = None,
             ctype: str = "application/json", header: bool = True) -> tuple[int, bytes]:  # fmt: skip
        req = urllib.request.Request(f"http://127.0.0.1{path}", data=body, method=method)
        req.add_header("Host", host)
        req.add_header("X-Forwarded-For", "203.0.113.7")
        if header:
            req.add_header("X-Origin-Verify", self.secret)
        if body is not None:
            req.add_header("Content-Type", ctype)
        if self.cookie:
            req.add_header("Cookie", self.cookie)
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.build_opener(NoRedirect).open(req, timeout=60) as r:
                self.keep_session(r.headers)
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            self.keep_session(exc.headers)
            return exc.code, exc.read()

    def keep_session(self, headers: Any) -> None:
        for value in headers.get_all("Set-Cookie") or []:
            if value.startswith("session_id="):
                self.cookie = value.split(";")[0]

    def odoo(self, path: str, params: dict[str, Any]) -> Any:
        """One JSON call of Odoo's own web client."""
        body = json.dumps({"jsonrpc": "2.0", "method": "call", "params": params}).encode()
        code, raw = self.call(path, host=ODOO, method="POST", body=body)
        answer = json.loads(raw) if code == 200 else {}
        return answer.get("result")

    def odoo_login(self, db: str) -> bool:
        who = self.odoo("/web/session/authenticate", {"db": db, "login": "admin", "password": PASSWORD})
        return bool(who and who.get("uid"))

    def odoo_list(self, model: str, fields: list[str]) -> list[Any]:
        found = self.odoo(f"/web/dataset/call_kw/{model}/search_read",
                          {"model": model, "method": "search_read", "args": [[]], "kwargs": {"fields": fields, "limit": 80}})  # fmt: skip
        return found or []

    def login(self, who: str) -> int:
        self.token = ""
        body = {"tenant": "rimalcrest", "email": f"{who}@{DOMAIN}", "password": PASSWORD}
        code, raw = self.call("/api/v1/auth/login", method="POST", body=json.dumps(body).encode())
        if code == 200:
            self.token = json.loads(raw)["access_token"]
        return code


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


_TENANT = json.loads((SRC / "corpus/master_data.json").read_text(encoding="utf-8"))["tenant"]
DOMAIN = _TENANT["ar_mailbox"].split("@")[1]
PAGES = {
    "omar": ["me", "dashboard", "invoices", "bank-lines", "bank-lines/counts", "disputes", "collections", "inbox/emails",
             "inbox/tasks", "approval-limits", "audit", "sales-holds", "documents"],
    "admin": ["me", "connections", "users", "documents", "connections/gmail", "onboarding/checklist", "settings/ai-apps",
              "settings/dual-approval", "settings/dunning", "audit/verify", "bank-accounts"],
}  # fmt: skip


def effective_settings() -> None:
    """What each running part really sees = what check_same.py compared with the big setup's
    chart (host/render.py) + the chart's own lines for that part. Nothing added, nothing lost."""
    import render  # host/render.py, as the server ran it

    overrides = json.loads(Path("/root/ci-overrides.json").read_text(encoding="utf-8"))
    want = render.app_settings(render.site(CURRENT), render.secret({}))
    own = {"api": {}, "mcp": {"MCP_HOST", "MCP_PORT"}, "worker-workflows": {"HEALTH_PORT"}, "events": {"HEALTH_PORT"},
           "worker-agents": {"HEALTH_PORT", "LOCAL_EMBEDDINGS", "HF_HOME", "HF_HUB_OFFLINE"}}  # fmt: skip
    for part, extra in own.items():
        box = json.loads(sh("docker", "inspect", f"judge-{part}-1", quiet=True))[0]["Config"]
        image = json.loads(sh("docker", "image", "inspect", box["Image"], quiet=True))[0]["Config"]["Env"]
        seen = dict(y.split("=", 1) for y in box["Env"])
        base = dict(y.split("=", 1) for y in image)
        for key in {"SERVICE_NAME", *extra}:
            seen.pop(key, None)
        seen = {k: v for k, v in seen.items() if base.get(k) != v}
        wrong = sorted(k for k in seen.keys() | want.keys() if seen.get(k) != want.get(k) and base.get(k) != want.get(k))
        check(f"{part} runs with exactly the compared settings", not wrong, f"{len(want)} settings {wrong or ''}")
    print("test-only settings in this proof (never on the server):", ", ".join(sorted(overrides)))


def exercise(web: Web) -> None:
    title("the features, through the entrance")
    check("without CloudFront's header: 403", web.call("/", header=False)[0] == 403)
    code, page = web.call("/")
    check("the app's page opens", code == 200 and b"<div id=\"root\"" in page)
    code, raw = web.call("/.well-known/oauth-protected-resource/mcp")
    check("Ask in Claude: the connector's address card", code == 200 and APP.encode() in raw, str(code))
    code, _ = web.call("/mcp", method="POST", body=b"{}")
    check("Ask in Claude: no token, no answer (401)", code == 401, str(code))
    o = Web(web.secret)
    first, _ = o.call("/web/login?db=rimalcrest", host=ODOO)  # picks the database, then comes back
    code, raw = o.call("/web/login", host=ODOO)
    check("Odoo's sign-in page on its own address", first == 302 and code == 200 and b"oe_login_form" in raw, f"{first} {code}")
    check("Odoo: the admin signs in with the old password", o.odoo_login("rimalcrest"))
    invoices = o.odoo_list("account.move", ["name", "amount_total"])
    check("Odoo: the invoices are there", len(invoices) == 80, f"{len(invoices)} on the first page")
    check("Odoo: the second company's books open too", Web(web.secret).odoo_login("company2"))
    for who, paths in PAGES.items():
        code = web.login(who)
        check(f"sign-in as {who} with the old password", code == 200, str(code))
        for path in paths:
            code, raw = web.call(f"/api/v1/{path}")
            extra = raw[:160].decode(errors="replace") if code != 200 else ""
            check(f"{who}: /{path}", code == 200, f"{code} {extra}")
            if path == "audit/verify" and code == 200:
                check("the audit log's chain is unbroken after the copy", '"ok":true' in raw.decode().replace(" ", ""),
                      raw[:200].decode())  # fmt: skip
    web.login("omar")
    name = json.loads(web.call("/api/v1/me")[1])["display_name"]
    check("Omar is still Omar", name == "Omar Haddad", name)
    web.login("admin")
    conns = json.loads(web.call("/api/v1/connections")[1])["connections"]
    odoo = next(c for c in conns if c["kind"] == "odoo")
    code, raw = web.call(f"/api/v1/connections/{odoo['connection_id']}/sync", method="POST", body=b"{}")
    check("Odoo: 'Sync now' is accepted", code in (200, 202), f"{code} {raw[:160].decode()}")
    before = odoo["last_synced_at"]
    synced = wait_for(lambda: next(c for c in json.loads(web.call("/api/v1/connections")[1])["connections"]
                                   if c["connection_id"] == odoo["connection_id"])["last_synced_at"] != before, 180)  # fmt: skip
    check("Odoo: the sync ran with the copied, sealed key", synced)
    code, _ = web.call("/api/v1/password-reset/request", method="POST",
                       body=json.dumps({"tenant": "rimalcrest", "email": f"omar@{DOMAIN}"}).encode())  # fmt: skip
    check("password reset: the request is accepted", code == 202, str(code))
    web.login("priya")
    data = (SRC / "docs/demo/statement_2026-11-12_ai.mt940").read_bytes()
    code, raw = web.call("/api/v1/bank-statements?file_name=ci.mt940", method="POST", body=data, ctype="application/octet-stream")
    check("payments: a bank file is read and matched", code in (200, 201) and json.loads(raw).get("line_count", 0) > 0,
          f"{code} {raw[:220].decode()}")  # fmt: skip
    web.login("admin")
    pdf = next((SRC / "corpus/policies").glob("*.pdf")).read_bytes()
    code, raw = web.call("/api/v1/documents?kind=policy&file_name=ci-policy.pdf", method="POST", body=pdf,
                         ctype="application/octet-stream")  # fmt: skip
    # The corpus policy is already there: "the same file" is the right answer, from S3 and the database.
    check("documents: the upload path answers", code in (202, 409), f"{code} {raw[:200].decode()}")
    log = (Path("/var/lib/judge-server") / "schedules.log").read_text(encoding="utf-8")
    check("reminders and syncs: schedules exist, none for the mailbox",
          "collections" in log and "erp" in log and "mail" not in log.lower(), log.replace("\n", "; ")[:300])  # fmt: skip


def wait_for(test: Any, seconds: int) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if test():
                return True
        except (StopIteration, KeyError, ValueError, OSError):
            pass
        time.sleep(3)
    return False


def firewall() -> None:
    title("the metadata service: backend containers only")
    for net, allowed in (("judge_egress", True), ("judge_edge", False)):
        code = subprocess.run(
            ["docker", "run", "--rm", "--network", net, "--entrypoint", "python", "cashflow-backend:ci", "-c",
             "import socket; socket.create_connection(('169.254.169.254', 80), 4)"],
            capture_output=True, check=False).returncode  # fmt: skip
        check(f"{net} {'reaches' if allowed else 'does not reach'} it", (code == 0) == allowed)


# ------------------------------------------------------------------ memory
def load(web: Web) -> None:
    """Everything at once for a few minutes: four embeddings in parallel at the model's longest
    text, Odoo pages, the app's pages, bank matching."""
    tenant = psql("SELECT id FROM tenants WHERE slug = 'rimalcrest'").strip()
    # The model reads 512 tokens at most: make every past dispute longer than that.
    psql("ALTER TABLE disputes DISABLE TRIGGER USER; UPDATE disputes SET notes = repeat('Ten cartons arrived damaged and the customer sent photos. ', 30);"
         "ALTER TABLE disputes ENABLE TRIGGER USER")  # fmt: skip
    stop, errors, calls = threading.Event(), [0], [0]
    tokens = []
    for who in ("omar", "admin", "priya", "sara"):
        w = Web(web.secret)
        w.login(who)
        tokens.append(w)

    def browse(w: Web, paths: list[tuple[str, str]]) -> None:
        while not stop.is_set():
            for host, path in paths:
                code, _ = w.call(path, host=host)
                calls[0] += 1
                errors[0] += code >= 500
                time.sleep(0.15)

    api = [(APP, f"/api/v1/{p}") for p in ("dashboard", "invoices", "disputes", "collections", "bank-lines", "audit")]

    def books(db: str) -> None:
        w = Web(web.secret)
        ok = w.odoo_login(db)
        while ok and not stop.is_set():
            for model, fields in (("account.move", ["name", "amount_total", "state"]), ("res.partner", ["name", "email"]),
                                  ("account.move.line", ["name", "debit", "credit"]), ("account.account", ["name"])):  # fmt: skip
                errors[0] += not w.odoo_list(model, fields) and model != "account.move.line" and db == "rimalcrest"
                calls[0] += 1
                time.sleep(0.1)
        errors[0] += not ok

    threads = [threading.Thread(target=browse, args=(w, api), daemon=True) for w in tokens]
    threads += [threading.Thread(target=books, args=(db,), daemon=True) for db in ("rimalcrest", "rimalcrest", "company2")]
    for t in threads:
        t.start()
    line = next(x for x in Path("/etc/judge-server/app.env").read_text(encoding="utf-8").splitlines()
                if x.startswith("DATABASE_URL="))  # fmt: skip
    url = line.split("=", 1)[1].strip("'")
    out = sh("docker", "run", "--rm", "--network", "judge_data", "-e", f"DATABASE_URL={url}", "-v", f"{JS / 'ci/embed_load.py'}:/load.py:ro", "--entrypoint", "python",
             "cashflow-backend:ci", "/load.py", tenant, str(ROUNDS), check=False)  # fmt: skip
    stop.set()
    for t in threads:
        t.join(timeout=70)
    done = re.search(r"embedded (\d+)", out)
    check("search by meaning: past disputes embedded by the worker under load", bool(done) and int(done[1]) > 0)
    vectors = psql("SELECT count(*), max(vector_dims(embedding)) FROM embeddings WHERE source_kind = 'dispute'").strip()
    check("their vectors are stored", vectors.endswith("|1024") and not vectors.startswith("0|"), vectors)
    check("no page failed under load", errors[0] == 0, f"{calls[0]} requests, {errors[0]} server errors")


ROUNDS = 4


def memory(label: str) -> str:
    title(f"memory: {label}")
    log = verb("measure")
    now = int(Path("/sys/fs/cgroup/judge.slice/memory.current").read_text())
    peak = int(Path("/sys/fs/cgroup/judge.slice/memory.peak").read_text())
    events = Path("/sys/fs/cgroup/judge.slice/memory.events").read_text()
    swap = int(Path("/sys/fs/cgroup/judge.slice/memory.swap.current").read_text())
    swap_peak = int(Path("/sys/fs/cgroup/judge.slice/memory.swap.peak").read_text())
    line = (f"together, with file cache: now {now >> 20} MiB, highest {peak >> 20} of {SLICE_MIB} MiB; "
            f"swap now {swap >> 20}, highest {swap_peak >> 20} MiB")  # fmt: skip
    print(line)
    killed = sum(int(x) for x in re.findall(r"oom_kill (\d+)", events))
    check(f"nothing was killed for memory ({label})", killed == 0, f"{killed} kills")
    table = [x for x in log.splitlines() if re.match(r"^(part|all parts|[a-z-]+ +\d+ +\d+)", x)]
    for part in ("docker", "containerd", "judge-agent"):
        used = sh("systemctl", "show", part, "-p", "MemoryCurrent", "--value", quiet=True, check=False).strip()
        if used.isdigit():
            table.append(f"{'(system) ' + part:18} {int(used) >> 20} MiB with cache")
    return "\n".join([f"### Memory: {label}", "```", *table, line, "```"])


def finish() -> None:
    print(f"\n{len(failures)} failure(s)" + "".join(f"\n  - {x}" for x in failures), flush=True)
    sys.exit(min(len(failures), 100))


def main() -> None:
    x = prepare()
    deploy()
    firewall()
    seed_source(x)
    copy_id = export(x)
    restores(copy_id)
    documents()
    title("start: everything, all features on")
    log = verb("start")
    check("the schedules were made", "schedules: 0" not in log)
    effective_settings()
    web = Web(x["ORIGIN_SECRET"])
    exercise(web)
    # The model's file (~2.3 GB) is shared memory that counts for whoever read it first; empty
    # the file cache and start that part again, so the table shows it where it belongs.
    sh("sync")
    Path("/proc/sys/vm/drop_caches").write_text("3", encoding="ascii")
    dc("restart", "worker-agents", quiet=True)
    dc("up", "-d", "--wait", "--no-deps", "worker-agents", quiet=True)
    time.sleep(30)
    report = [memory("everything on, nobody clicking")]
    load(web)
    report.append(memory("during and after the load"))
    verb("status")

    title("backup, then a restore from it")
    verb("backup")
    stamp = sh("aws", "s3", "ls", f"s3://{BUCKET_OPS}/backups/", quiet=True).split()[-1].rstrip("/")
    verb("stop", "jobs")
    running = dc("ps", "--status", "running", "--services", quiet=True).split()
    check("stop jobs: the three background parts are off, the pages on",
          not {"worker-workflows", "worker-agents", "events"} & set(running) and {"api", "web", "proxy", "odoo"} <= set(running))  # fmt: skip
    check("the pages still open with the jobs off", web.login("omar") == 200)
    log = verb("restore", f"backups/{stamp}", "rehearsal")
    check("the backup came back the same", log.count("PASS, every table has the same content") == 3)

    title("cutover: the live copy, with Temporal's history and the mailbox on")
    log = verb("restore", f"copies/{copy_id}", "live")
    check("all five databases arrived the same", log.count("PASS, every table has the same content") == 5)
    check("the mailbox is on in a live copy", "mailboxes switched on in this copy: 1" in log)
    verb("start")
    check("sign-in works on the live copy", web.login("omar") == 200)
    log = (Path("/var/lib/judge-server") / "schedules.log").read_text(encoding="utf-8")
    check("the copied Temporal history is in use (schedules updated, not new)", "updated" in log, log.replace("\n", "; ")[:200])
    verb("restore", f"copies/{copy_id}", "rehearsal", expect=1)  # the live server protects its data
    verb("stop", "all")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    text = "\n\n".join(report)
    print("\n" + text)
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + f"\n\nChecks failed: {len(failures)}\n")
    finish()


if __name__ == "__main__":
    main()
