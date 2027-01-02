#!/usr/bin/env python3
"""The server's settings files, written from its one secret and the bundle's site.env.

    render.py <bundle folder> <target folder>      (run by manage.sh, as root)

The app's settings are the big setup's ConfigMap, key by key (ci/check_same.py compares them
with the Helm chart). Differences: addresses, and the proxy range the api trusts. No value is
printed. SECRET_FILE and APP_OVERRIDES (CI only) replace Secrets Manager and add test settings.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DATA_NET = "10.77.0.0/24"
APP_UID = 10001
REDIS_GID = 1000


def site(bundle: Path) -> dict[str, str]:
    out = {}
    for line in (bundle / "site.env").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key] = value.strip().strip("\"'")
    return out


def secret(s: dict[str, str]) -> dict[str, str]:
    given = os.environ.get("SECRET_FILE")
    if given:
        return dict(json.loads(Path(given).read_text(encoding="utf-8")))
    import boto3

    client = boto3.client("secretsmanager", region_name=s["REGION"])
    return dict(json.loads(client.get_secret_value(SecretId=s["SECRET_NAME"])["SecretString"]))


def app_settings(s: dict[str, str], x: dict[str, str]) -> dict[str, str]:
    url = f"https://{s['APP_HOST']}"
    env = {
        "APP_ENV": "prod",
        "LOG_LEVEL": "INFO",
        "LLM_MODE": "live",
        "LLM_GLOBAL_PRIMARY": "openrouter",
        "PUBLIC_WEB_URL": url,
        "JWT_ISSUER": "https://app.cashflow.local",
        "JWT_PRIVATE_KEY_PATH": "/run/secrets/cashflow/jwt.pem",
        "JWT_PUBLIC_KEY_PATH": "/run/secrets/cashflow/jwt.pub",
        "KMS_KEY_ID": s["KMS_KEY_ARN"],
        "WORKFLOWS_BACKEND": "temporal",
        "EVENTS_BACKEND": "postgres",
        "TEMPORAL_ADDRESS": "temporal:7233",
        "TEMPORAL_NAMESPACE": "default",
        "S3_REGION": s["REGION"],
        "S3_BUCKET": s["DOCUMENTS_BUCKET"],
        "FORWARDED_ALLOW_IPS": DATA_NET,
        "MCP_RESOURCE_URL": f"{url}/mcp",
        "MCP_AUTH_ISSUER": url,
        "MCP_ALLOWED_ORIGINS": url,
        "GMAIL_PUSH_AUDIENCE": f"{url}/webhooks/gmail",
        "PLATFORM_MAILER": "gmail",
        "CONNECTOR_PRIVATE_HOSTS": "odoo.odoo.svc.cluster.local",
        "API_DB_MAX_OVERFLOW": "2",
        "API_DB_POOL_SIZE": "2",
        "AS_OF_DATE": "2026-11-10",
        "AWS_REGION": s["REGION"],
        "DATABASE_URL": f"postgresql+asyncpg://cashflow_app:{x['APP_DB_PASSWORD']}@postgres:5432/cashflow",
        "REDIS_URL": f"redis://:{x['REDIS_PASSWORD']}@redis:6379/0",
    }
    # Every key of the big setup's <prefix>/app-env and <prefix>/gmail, as they are.
    env.update(json.loads(x["APP_ENV_JSON"]))
    env.update(json.loads(x["GMAIL_JSON"]))
    extra = os.environ.get("APP_OVERRIDES")
    if extra:
        for key, value in json.loads(Path(extra).read_text(encoding="utf-8")).items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
    return env


def odoo_conf(databases: list[str], master_password: str) -> str:
    """As deploy/helm/odoo/files/setup.sh writes it; only the TLS to RDS has no place here
    (the database is a container on the same machine)."""
    return "\n".join(
        [
            "[options]",
            "addons_path = /mnt/extra-addons",
            "data_dir = /var/lib/odoo",
            f"db_name = {databases[0]}",
            f"dbfilter = ^({'|'.join(databases)})$",
            "list_db = False",
            "proxy_mode = True",
            "db_maxconn = 8",
            "workers = 0",
            "max_cron_threads = 1",
            "without_demo = True",
            "http_port = 8069",
            "log_level = info",
            f"admin_passwd = {master_password}",
            "",
        ]
    )


def write(path: Path, text: str, mode: int, uid: int = 0, gid: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.touch(mode=0o600)
    part.write_text(text, encoding="utf-8")
    os.chown(part, uid, gid)
    part.chmod(mode)
    part.replace(path)


def env_file(values: dict[str, str]) -> str:
    """Docker Compose's env_file format; single quotes = taken literally ($ and # included)."""
    for key, value in values.items():
        if "'" in value or "\n" in value:
            sys.exit(f"render: {key} holds a character an env file can't carry")
    return "".join(f"{k}='{v}'\n" for k, v in values.items())


def main() -> None:
    bundle, target = Path(sys.argv[1]), Path(sys.argv[2])
    s = site(bundle)
    x = secret(s)
    databases = s["ODOO_DATABASES"].split()
    target.mkdir(parents=True, exist_ok=True)
    target.chmod(0o755)
    migrator = (
        f"postgresql+psycopg://cashflow_migrator:{x['MIGRATOR_DB_PASSWORD']}@postgres:5432/cashflow"
    )
    roles = ("APP_DB_PASSWORD", "MIGRATOR_DB_PASSWORD", "TEMPORAL_DB_PASSWORD", "ODOO_DB_PASSWORD")
    temporal_pw = x["TEMPORAL_DB_PASSWORD"]
    files = {
        "app.env": app_settings(s, x),
        "migrator.env": {"DATABASE_MIGRATOR_URL": migrator},
        "postgres.env": {"POSTGRES_PASSWORD": x["POSTGRES_PASSWORD"]},
        "roles.env": {k: x[k] for k in roles},
        "temporal.env": {"TEMPORAL_DB_PASSWORD": temporal_pw, "SQL_PASSWORD": temporal_pw},
        "odoo.env": {
            "PGHOST": "postgres",
            "PGPORT": "5432",
            "PGUSER": "odoo",
            "PGPASSWORD": x["ODOO_DB_PASSWORD"],
        },
        "proxy.env": {"ODOO_HOST": s["ODOO_HOST"], "ORIGIN_SECRET": x["ORIGIN_SECRET"]},
    }
    for name, values in files.items():
        write(target / name, env_file(values), 0o600)
    # Read by the containers themselves, under their own numeric user.
    master = json.loads(x["ODOO_ADMIN_JSON"])["master_password"]
    write(target / "odoo" / "odoo.conf", odoo_conf(databases, master), 0o400, APP_UID, APP_UID)
    jwt = json.loads(x["JWT_JSON"])
    write(target / "jwt" / "jwt.pem", jwt["jwt.pem"], 0o400, APP_UID, APP_UID)
    write(target / "jwt" / "jwt.pub", jwt["jwt.pub"], 0o444, APP_UID, APP_UID)
    redis = [
        'save ""',
        "appendonly no",
        "maxmemory 128mb",
        "maxmemory-policy volatile-lru",
        "dir /data",
        f"requirepass {x['REDIS_PASSWORD']}",
        "",
    ]
    write(target / "redis" / "redis.conf", "\n".join(redis), 0o440, 0, REDIS_GID)
    print("settings written")


if __name__ == "__main__":
    main()
