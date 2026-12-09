# ruff: noqa: E501  (one-line Python programs run inside the images; splitting them hides them)
"""The 6.1 proof: the three production images do what ADR-036 says (laptop and CI).

    make images-smoke                      (= uv run --no-project python scripts/images_smoke.py)
    python scripts/images_smoke.py --no-stack      image checks only (no Compose stack)
    python scripts/images_smoke.py --no-embed      skip the embed image (not built)
    python scripts/images_smoke.py --no-connect    skip cashflow-connect (6.2b; not built)

Standard library only. Needs Docker, the three images (`make images`), and for the stack
part `.env` (`make env`) and `var/app-keys/` (`make images-keys`). The embedding model is
never loaded (8 GB laptop): the embed image is checked for its packages, not its weights.

Every check prints one line, PASS or FAIL; the exit code is the number of failures (0 = the
proof holds). Size targets are gates, not reports: never raise a target to make it pass
(fix the image instead).
"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG = "dev"
BACKEND = f"cashflow-backend:{TAG}"
EMBED = f"cashflow-backend-embed:{TAG}"
WEB = f"cashflow-web:{TAG}"
CONNECT = f"cashflow-connect:{TAG}"

MB = 1_000_000  # decimal megabytes, as Docker prints them
SIZE_LIMITS = {BACKEND: 500 * MB, WEB: 60 * MB, EMBED: 2_500 * MB}

COMPOSE = [
    "docker", "compose", "--env-file", str(ROOT / ".env"),
    "-f", str(ROOT / "deploy/compose/docker-compose.yml"),
    "-f", str(ROOT / "deploy/compose/docker-compose.app.yml"),
    "--profile", "core", "--profile", "app",
]  # fmt: skip
CORE = ["postgres", "redis", "temporal", "s3"]
APP = ["api", "worker-workflows", "web"]
WAIT_S = 300  # every wait is bounded

ENTRYPOINT_MODULES = [
    "cashflow.main",  # api: uvicorn --factory cashflow.main:create_app
    "cashflow.mcp.app",  # mcp: python -m cashflow.mcp
    "cashflow.mcp.__main__",
    "cashflow.workflows.worker",  # worker-workflows
    "cashflow.workflows.agents_worker",  # worker-agents
    "cashflow.events.run",  # Postgres-mode poller + consumers
    "cashflow.events.kafka_run",  # Kafka-mode consumers
    "cashflow.llm.prefetch",  # model cache filler (embed image)
]

SECURITY_HEADERS = {
    "content-security-policy": "default-src 'self'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "strict-origin-when-cross-origin",
    "x-frame-options": "DENY",
    "permissions-policy": "camera=()",
}

# A dummy LOCAL_MASTER_KEY (base64 of a plain phrase), to prove a refused value is never echoed.
FAKE_KEY = base64.b64encode(b"not-a-real-key-6.1-smoke").decode()

failures: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> bool:
    line = f"{'PASS' if ok else 'FAIL'}  {what}" + (f"  ({detail})" if detail else "")
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    if not ok:
        failures.append(what)
    return ok


def run(
    cmd: list[str], timeout: float = 120, check_rc: bool = False
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603  (fixed argv, no shell)
        cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace"
    )
    if check_rc and proc.returncode != 0:
        raise RuntimeError(
            f"{' '.join(cmd)} failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
        )
    return proc


def in_image(
    image: str, *args: str, env: dict[str, str] | None = None, timeout: float = 180
) -> subprocess.CompletedProcess[str]:
    """Run a command in a fresh container exactly as production runs it: read-only root,
    tmpfs /tmp, no capabilities, no new privileges, the image's own user."""
    tmp = "/tmp"  # noqa: S108  (the container's tmpfs, not a host path)
    cmd = ["docker", "run", "--rm", "--read-only", "--tmpfs", tmp, "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges:true", "--network", "none"]  # fmt: skip
    for k, v in (env or {}).items():
        cmd += ["-e", f"{k}={v}"]
    return run([*cmd, image, *args], timeout=timeout)


# ------------------------------------------------------------------------------ image checks
def image_user(image: str) -> str:
    return run(
        ["docker", "image", "inspect", "--format", "{{.Config.User}}", image], check_rc=True
    ).stdout.strip()


def image_sizes(image: str) -> tuple[int, int]:
    """(uncompressed, compressed) bytes. Uncompressed = the root filesystem as a container
    sees it (du, independent of Docker's image store); compressed = `docker save | gzip`,
    about what a registry stores and a node pulls."""
    du = run(
        ["docker", "run", "--rm", "--user", "0", "--entrypoint", "du", image, "-sxk", "/"],
        timeout=300,
        check_rc=True,
    )
    uncompressed = int(du.stdout.split()[0]) * 1024
    counter = _CountingWriter()  # streamed: the embed image never sits in memory
    with subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE) as save:  # noqa: S603, S607
        if save.stdout is None:
            raise RuntimeError("docker save gave no output")
        with gzip.GzipFile(fileobj=counter, mode="wb", compresslevel=6) as gz:
            while chunk := save.stdout.read(1 << 20):
                gz.write(chunk)
    return uncompressed, counter.n


class _CountingWriter:
    def __init__(self) -> None:
        self.n = 0

    def write(self, data: bytes) -> int:
        self.n += len(data)
        return len(data)

    def flush(self) -> None:
        pass


def check_size(image: str) -> None:
    uncompressed, compressed = image_sizes(image)
    limit = SIZE_LIMITS[image]
    check(
        uncompressed <= limit,
        f"{image} size <= {limit // MB} MB uncompressed",
        f"{uncompressed / MB:.0f} MB uncompressed, {compressed / MB:.0f} MB gzip",
    )


# 6.2b: cashflow-connect = Strimzi's Kafka image (the FROM line of deploy/connect/Dockerfile,
# by digest) + the Debezium plugin + guava 33.7.2 + the day's UBI updates - Cruise Control and
# the Kafka Exporter. Gate on what a container sees (du): at most 50 MB above the base. Our
# own files are ~10 MB (plugin 6.3 MB, guava 3 MB); the removed parts are larger than that,
# so normally it is smaller than the base. 50 MB leaves room for the OS updates rewriting
# files at a different size, and still catches an accidental extra (a Maven repo, a JDK, a
# second plugin set) at once.
CONNECT_OVER_BASE = 50 * MB
DEBEZIUM_JAR = "/opt/kafka/plugins/debezium-postgres/debezium-connector-postgres-3.7.1.Final.jar"


def connect_base() -> str:
    for line in (ROOT / "deploy/connect/Dockerfile").read_text(encoding="utf-8").splitlines():
        if line.startswith("FROM quay.io/strimzi/kafka:"):
            return line.split()[1]
    raise RuntimeError("deploy/connect/Dockerfile has no Strimzi FROM line")


def connect_checks() -> None:
    check(image_user(CONNECT) == "1001", f"{CONNECT} runs as uid 1001 (Strimzi's, non-root)", image_user(CONNECT))
    probe = (
        f"test -f {DEBEZIUM_JAR} && echo plugin; "
        "ls /opt/kafka/libs | grep -E '^guava-' ; "
        "ls /opt/kafka/libs | grep -E '^kafka-clients-' ; "
        "test -e /opt/cruise-control || echo no-cruise-control; "
        "test -e /opt/kafka-exporter || echo no-kafka-exporter; "
        "stat -c '%U %a' /opt/kafka/plugins/debezium-postgres"
    )
    out = run(["docker", "run", "--rm", "--entrypoint", "sh", CONNECT, "-c", probe], timeout=120).stdout
    lines = out.split()
    check("plugin" in lines, f"{CONNECT}: the Debezium 3.7.1.Final Postgres plugin is on Strimzi's plugin path")
    check("guava-33.7.2-android.jar" in lines and not any(x.startswith("guava-33.5") for x in lines),
          f"{CONNECT}: only guava 33.7.2-android (the base's 33.5.0 removed)", " ".join(x for x in lines if x.startswith("guava")))  # fmt: skip
    check("kafka-clients-4.3.2.jar" in lines, f"{CONNECT}: Kafka 4.3.2 (the broker's line)")
    check("no-cruise-control" in lines and "no-kafka-exporter" in lines, f"{CONNECT}: Cruise Control and the Kafka Exporter removed")
    check(out.strip().endswith("root 755"), f"{CONNECT}: the plugin folder is root-owned, read-only for uid 1001", out.strip().splitlines()[-1] if out.strip() else "")
    base = connect_base()
    if run(["docker", "image", "inspect", base]).returncode != 0:
        run(["docker", "pull", base], timeout=900, check_rc=True)
    ours, ours_gz = image_sizes(CONNECT)
    theirs, theirs_gz = image_sizes(base)
    check(
        ours <= theirs + CONNECT_OVER_BASE,
        f"{CONNECT} size <= the Strimzi base + {CONNECT_OVER_BASE // MB} MB uncompressed",
        f"ours {ours / MB:.0f} MB ({ours_gz / MB:.0f} MB gzip), base {theirs / MB:.0f} MB ({theirs_gz / MB:.0f} MB gzip)",
    )


def backend_checks(image: str, embed: bool) -> None:
    check(image_user(image) == "10001:10001", f"{image} runs as 10001:10001", image_user(image))
    imports = "; ".join(f"import {m}" for m in ENTRYPOINT_MODULES)
    proc = in_image(image, "python", "-c", imports + "; print('ok')")
    check(
        proc.returncode == 0,
        f"{image} imports every entrypoint (read-only root)",
        (proc.stderr or proc.stdout).strip()[-300:],
    )

    head = max(
        p.name.split("_")[0]
        for p in (ROOT / "backend/src/cashflow/db/migrations/versions").glob("0*.py")
    )
    proc = in_image(image, "alembic", "-c", "/app/alembic.ini", "heads")
    check(
        f"{head} (head)" in proc.stdout,
        f"{image} ships the migrations (alembic heads = {head})",
        proc.stdout.strip() or proc.stderr.strip()[-300:],
    )

    data = (
        "from importlib.resources import files; r = files('cashflow');"
        "n = len(list((r / 'events' / 'schemas').rglob('v*.json'))); assert n > 30, n;"
        "assert (r / 'llm' / 'models.toml').is_file(); assert (r / 'llm' / 'prompts' / 'LOCK.json').is_file();"
        "assert any((r / 'matching' / 'calibrations').iterdir()); print(n)"
    )
    proc = in_image(image, "python", "-c", data)
    check(
        proc.returncode == 0,
        f"{image} ships the package data (prompts, models.toml, event schemas, calibrations)",
        proc.stdout.strip() or proc.stderr.strip()[-300:],
    )

    proc = in_image(
        image,
        "python",
        "-c",
        "import importlib.util as u; import sys; sys.exit(1 if u.find_spec('pip') else 0)",
    )
    check(proc.returncode == 0, f"{image} has no pip at run time")

    nvidia = (
        "import importlib.metadata as m; bad = sorted({d.metadata['Name'] for d in m.distributions() "
        "if d.metadata['Name'].lower().startswith('nvidia') or 'cuda' in d.metadata['Name'].lower()}); print(bad)"
    )
    proc = in_image(image, "python", "-c", nvidia)
    check(
        proc.stdout.strip() == "[]",
        f"{image} has no NVIDIA/CUDA packages",
        proc.stdout.strip() or proc.stderr.strip()[-200:],
    )

    if embed:
        torch = (
            "import torch, sentence_transformers, transformers; assert torch.version.cuda is None, torch.version.cuda;"
            "assert not torch.cuda.is_available(); print(torch.__version__, sentence_transformers.__version__)"
        )
        proc = in_image(image, "python", "-c", torch, timeout=300)
        check(
            proc.returncode == 0,
            f"{image} imports CPU torch + sentence-transformers (torch.version.cuda is None)",
            (proc.stdout or proc.stderr).strip()[-300:],
        )
        proc = in_image(
            image,
            "python",
            "-c",
            "import os; print(os.environ['HF_HOME'], os.environ['LOCAL_EMBEDDINGS'])",
        )
        check(
            proc.stdout.split() == ["/models", "true"],
            f"{image} caches the model in HF_HOME=/models (a volume), embeddings on",
            proc.stdout.strip(),
        )
        proc = in_image(
            image,
            "sh",
            "-c",
            "find /models /app -name '*.safetensors' -o -name 'pytorch_model.bin' | head -1",
        )
        check(
            proc.stdout.strip() == "", f"{image} has no model weights baked in", proc.stdout.strip()
        )
    else:
        proc = in_image(
            image,
            "python",
            "-c",
            "import importlib.util as u, sys; sys.exit(1 if u.find_spec('torch') or u.find_spec('sentence_transformers') else 0)",
        )
        check(
            proc.returncode == 0,
            f"{image} has no torch / sentence-transformers (the embed image does)",
        )

    # Fail fast: a container without its configuration stops at once with a clear message
    # that names what is missing (and never prints a value).
    proc = in_image(image, timeout=60)  # the default CMD (api), no environment at all
    out = proc.stdout + proc.stderr
    check(
        proc.returncode != 0 and "refusing to start" in out and "DATABASE_URL" in out,
        f"{image} without configuration refuses to start and names the missing settings",
        f"exit {proc.returncode}",
    )
    prod_wrong = {
        "APP_ENV": "prod",
        "DATABASE_URL": "postgresql+asyncpg://cashflow_app:x@db:5432/cashflow",
        "REDIS_URL": "redis://redis:6379/0",
        "S3_BUCKET": "b", "S3_ACCESS_KEY": "a", "S3_SECRET_KEY": "s",
        "LOCAL_MASTER_KEY": FAKE_KEY,
    }  # fmt: skip
    proc = in_image(image, env=prod_wrong, timeout=60)
    out = proc.stdout + proc.stderr
    check(
        proc.returncode != 0 and "KMS_KEY_ID is required in prod" in out and FAKE_KEY not in out,
        f"{image} in prod refuses the dev key service and needs KMS_KEY_ID (no secret echoed)",
        f"exit {proc.returncode}",
    )


def web_static_checks() -> None:
    check(image_user(WEB) == "101:101", f"{WEB} runs as 101:101", image_user(WEB))
    proc = run(
        ["docker", "image", "inspect", "--format", "{{json .Config.Healthcheck}}", WEB],
        check_rc=True,
    )
    check(
        "healthz" in proc.stdout, f"{WEB} has a HEALTHCHECK on /healthz", proc.stdout.strip()[:120]
    )


# ------------------------------------------------------------------------------ the stack
def compose(*args: str, timeout: float = WAIT_S + 60) -> subprocess.CompletedProcess[str]:
    return run([*COMPOSE, *args], timeout=timeout)


def container_id(service: str) -> str:
    return compose("ps", "-q", service, timeout=60).stdout.strip()


def http(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, headers=headers or {})  # noqa: S310  (http://127.0.0.1 only)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


def exec_python(service: str, code: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return compose("exec", "-T", service, "python", "-c", code, timeout=timeout)


POLLERS = """
import asyncio, json, os
from temporalio.client import Client
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.enums.v1 import TaskQueueType as T
async def main():
    ns = os.environ.get("TEMPORAL_NAMESPACE", "default")
    c = await Client.connect(os.environ["TEMPORAL_ADDRESS"], namespace=ns)
    out = {}
    for q, t in (("wf", T.TASK_QUEUE_TYPE_WORKFLOW), ("io", T.TASK_QUEUE_TYPE_ACTIVITY)):
        r = await c.workflow_service.describe_task_queue(
            DescribeTaskQueueRequest(namespace=ns, task_queue=TaskQueue(name=q), task_queue_type=t))
        out[q] = len(r.pollers)
    print(json.dumps(out), flush=True)
asyncio.run(main())
# The Temporal client's Rust runtime can block interpreter shutdown (cashflow.ops.checks): exit hard.
os._exit(0)
"""

API_STATUS = """
import json, urllib.request, urllib.error
out = {}
for path in ("/healthz", "/readyz"):
    try:
        out[path] = urllib.request.urlopen("http://127.0.0.1:8000" + path, timeout=5).status
    except urllib.error.HTTPError as e:
        out[path] = e.code
print(json.dumps(out))
"""


def csp_static_check(html: str) -> None:
    """The CSP has no 'unsafe-inline' and only 'self': the shell must have no inline script,
    no inline style and nothing from another origin (else the browser blocks it)."""
    inline_scripts = [m for m in re.findall(r"<script\b([^>]*)>", html) if "src=" not in m]
    inline_styles = re.findall(r"<style\b|\sstyle=", html)
    handlers = re.findall(r"\son[a-z]+=", html)
    urls = re.findall(r"(?:src|href)=\"([^\"]+)\"", html)
    foreign = [u for u in urls if not u.startswith("/")]
    check(
        not (inline_scripts or inline_styles or handlers or foreign),
        "index.html passes the CSP (no inline script/style/handlers, same-origin assets only)",
        f"inline scripts {len(inline_scripts)}, styles {len(inline_styles)}, handlers {len(handlers)}, foreign {foreign}",
    )


def stack_checks(web_port: int) -> None:
    started_core = not container_id("postgres")
    try:
        proc = compose("up", "-d", "--wait", "--wait-timeout", str(WAIT_S), *CORE)
        if not check(
            proc.returncode == 0,
            "core services up (postgres, redis, temporal, s3)",
            proc.stderr.strip()[-300:],
        ):
            return

        head = max(
            p.name.split("_")[0]
            for p in (ROOT / "backend/src/cashflow/db/migrations/versions").glob("0*.py")
        )
        proc = compose("run", "--rm", "-T", "--no-deps", "migrate")
        check(
            proc.returncode == 0,
            "migrations ran from the image (alembic upgrade head, as cashflow_migrator)",
            (proc.stderr or proc.stdout).strip()[-300:],
        )
        proc = compose(
            "run",
            "--rm",
            "-T",
            "--no-deps",
            "migrate",
            "alembic",
            "-c",
            "/app/alembic.ini",
            "current",
        )
        check(
            f"{head} (head)" in proc.stdout,
            f"the database is at head ({head})",
            proc.stdout.strip()[-200:],
        )

        proc = compose("up", "-d", "--wait", "--wait-timeout", str(WAIT_S), *APP)
        if not check(
            proc.returncode == 0,
            "app services up (api healthy, worker-workflows, web healthy)",
            proc.stderr.strip()[-500:],
        ):
            sys.stdout.write(compose("logs", "--no-color", "--tail", "60", *APP).stdout)
            return

        proc = exec_python("api", API_STATUS)
        status = json.loads(proc.stdout or "{}") if proc.returncode == 0 else {}
        check(status.get("/healthz") == 200, "api /healthz 200", str(status))
        check(
            status.get("/readyz") == 200,
            "api /readyz 200 (Postgres + Redis reachable)",
            str(status),
        )

        pollers: dict[str, int] = {}
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            proc = exec_python("worker-workflows", POLLERS)
            if proc.returncode == 0:
                pollers = json.loads(proc.stdout)
                if pollers.get("wf", 0) > 0 and pollers.get("io", 0) > 0:
                    break
            time.sleep(3)
        check(
            pollers.get("wf", 0) > 0 and pollers.get("io", 0) > 0,
            "worker-workflows polls Temporal (task queues wf + io)",
            str(pollers or proc.stderr.strip()[-200:]),
        )

        base = f"http://127.0.0.1:{web_port}"
        code, headers, body = http(base + "/")
        html = body.decode("utf-8", "replace")
        check(code == 200 and '<div id="root">' in html, "web serves / (the app shell)", f"{code}")
        missing = [h for h, v in SECURITY_HEADERS.items() if v not in headers.get(h, "")]
        check(
            not missing, "web sends the security headers", f"missing {missing}" if missing else ""
        )
        check(
            "unsafe-inline" not in headers.get("content-security-policy", "")
            and "unsafe-eval" not in headers.get("content-security-policy", ""),
            "CSP has no unsafe-inline / unsafe-eval",
        )
        check(
            headers.get("cache-control") == "no-cache",
            "index.html is not cached",
            headers.get("cache-control", ""),
        )
        check(
            headers.get("server", "") == "nginx",
            "server_tokens off (no nginx version)",
            headers.get("server", ""),
        )
        csp_static_check(html)

        code, _, deep = http(base + "/disputes/D-0001")
        check(code == 200 and deep == body, "a deep SPA route returns index.html", f"{code}")

        asset = re.search(r'src="(/assets/[^"]+\.js)"', html)
        check(asset is not None, "the shell references a hashed /assets/ bundle")
        if asset is not None:
            code, ah, _ = http(base + asset.group(1), {"Accept-Encoding": "gzip"})
            check(
                code == 200
                and "immutable" in ah.get("cache-control", "")
                and "max-age=31536000" in ah.get("cache-control", ""),
                "hashed assets cached 1 year, immutable",
                ah.get("cache-control", ""),
            )
            check(
                ah.get("content-encoding") == "gzip",
                "text assets are gzip-compressed",
                ah.get("content-encoding", "none"),
            )
            check("x-content-type-options" in ah, "assets carry the security headers too")
        code, _, _ = http(base + "/assets/does-not-exist.js")
        check(code == 404, "a missing asset is 404, not the app shell", f"{code}")

        code, ph, _ = http(base + "/api/v1/me")
        check(
            code == 401 and ph.get("content-type", "").startswith("application/problem+json"),
            "web proxies /api/ to the api (GET /api/v1/me without a token: 401 problem+json)",
            f"{code} {ph.get('content-type', '')}",
        )
        code, _, _ = http(base + "/.well-known/jwks.json")
        check(code == 200, "web proxies /.well-known/ (JWKS 200)", f"{code}")
        code, _, _ = http(base + "/healthz")
        check(code == 200, "web /healthz 200", f"{code}")

        for service, user in (
            ("api", "10001:10001"),
            ("worker-workflows", "10001:10001"),
            ("web", "101:101"),
        ):
            cid = container_id(service)
            info = json.loads(run(["docker", "inspect", cid], check_rc=True).stdout)[0]
            hc = info["HostConfig"]
            check(
                info["Config"]["User"] == user,
                f"{service} container runs as {user}",
                info["Config"]["User"],
            )
            check(hc.get("ReadonlyRootfs") is True, f"{service} root filesystem is read-only")
            check(
                "ALL" in (hc.get("CapDrop") or [])
                and any("no-new-privileges" in s for s in hc.get("SecurityOpt") or []),
                f"{service} drops all capabilities, no-new-privileges",
            )
            check(
                (hc.get("Memory") or 0) > 0,
                f"{service} has a memory limit",
                f"{(hc.get('Memory') or 0) // (1 << 20)} MiB",
            )

        # Graceful shutdown: SIGTERM reaches the process (exec-form CMD, no shell) and it
        # exits on its own well inside the 30 s grace period (no SIGKILL = no exit 137).
        for service in ("api", "worker-workflows", "web"):
            cid = container_id(service)
            started = time.monotonic()
            run(["docker", "stop", "--time", "30", cid], timeout=60)
            took = time.monotonic() - started
            state = json.loads(run(["docker", "inspect", cid], check_rc=True).stdout)[0]["State"]
            code = state["ExitCode"]
            check(
                code in (0, 143) and took < 30,
                f"{service} stops on SIGTERM within 30 s (exit {code})",
                f"{took:.1f} s",
            )
    finally:
        compose("rm", "--stop", "--force", *APP, timeout=120)
        if started_core:
            compose("down", timeout=180)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-stack", action="store_true", help="image checks only")
    parser.add_argument("--no-embed", action="store_true", help="skip the embed image")
    parser.add_argument("--no-connect", action="store_true", help="skip cashflow-connect")
    parser.add_argument("--web-port", type=int, default=8080)
    args = parser.parse_args()

    images = [BACKEND, WEB] + ([] if args.no_embed else [EMBED])
    if not args.no_connect:
        proc = run(["docker", "image", "inspect", CONNECT])
        if check(proc.returncode == 0, f"{CONNECT} exists (make images-connect)"):
            connect_checks()
    for image in images:
        proc = run(["docker", "image", "inspect", image])
        if not check(proc.returncode == 0, f"{image} exists (make images)"):
            sys.exit(len(failures))

    backend_checks(BACKEND, embed=False)
    if not args.no_embed:
        backend_checks(EMBED, embed=True)
    web_static_checks()
    for image in images:
        check_size(image)
    if not args.no_stack:
        stack_checks(args.web_port)

    sys.stdout.write(
        f"\n{'PROOF HOLDS' if not failures else 'FAILED'}: {len(failures)} failure(s)\n"
    )
    for f in failures:
        sys.stdout.write(f"  - {f}\n")
    sys.exit(min(len(failures), 100))


if __name__ == "__main__":
    main()
