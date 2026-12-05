"""The 6.2 in-cluster checks (`python -m cashflow.ops.checks`) used by `helm test`."""

from __future__ import annotations

import http.server
import threading
from collections.abc import Iterator

import pytest

from cashflow.ops import checks


def test_parse_http_spec() -> None:
    assert checks.parse_http_spec("http://api:8000/healthz=200") == checks.HttpExpectation(
        "http://api:8000/healthz", 200
    )
    assert checks.parse_http_spec(
        "http://web:8080/api/v1/me?a=b=401:application/problem+json"
    ) == checks.HttpExpectation("http://web:8080/api/v1/me?a=b", 401, "application/problem+json")
    for bad in ("http://x", "=200", "http://x=ok"):
        with pytest.raises(ValueError):
            checks.parse_http_spec(bad)


def test_parse_queue_spec() -> None:
    assert checks.parse_queue_spec("wf:workflow") == ("wf", "workflow")
    assert checks.parse_queue_spec("io:activity") == ("io", "activity")
    for bad in ("wf", "wf:nexus", ":workflow"):
        with pytest.raises(ValueError):
            checks.parse_queue_spec(bad)


def test_check_http_verdicts() -> None:
    expect = checks.HttpExpectation("http://x/api/v1/me", 401, "application/problem+json")
    assert checks.check_http(expect, lambda _: (401, "application/problem+json")) == ""
    assert "status 200" in checks.check_http(expect, lambda _: (200, "application/json"))
    assert "content type" in checks.check_http(expect, lambda _: (401, "text/html"))

    def refused(_: str) -> tuple[int, str]:
        raise ConnectionRefusedError

    assert checks.check_http(expect, refused) == "no answer (ConnectionRefusedError)"


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            return
        code = 200 if self.path == "/healthz" else 401
        body = b'{"title":"Unauthorized"}'
        self.send_response(code)
        self.send_header(
            "Content-Type", "application/problem+json" if code == 401 else "text/plain"
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return None


@pytest.fixture
def server() -> Iterator[str]:
    httpd = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_fetch_reads_errors_and_does_not_follow_redirects(server: str) -> None:
    assert checks.fetch(f"{server}/healthz") == (200, "text/plain")
    assert checks.fetch(f"{server}/api/v1/me") == (401, "application/problem+json")
    assert checks.fetch(f"{server}/redirect")[0] == 302


def test_main_http_exit_codes(server: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert checks.main(["http", f"{server}/healthz=200"]) == 0
    assert checks.main(["http", f"{server}/api/v1/me=401:application/problem+json"]) == 0
    assert checks.main(["http", f"{server}/healthz=204"]) == 1
    out = capsys.readouterr().out
    assert "PASS  GET" in out
    assert "FAIL  GET" in out
    assert "status 200, expected 204" in out


async def test_retry_waits_until_the_check_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "RETRY_PAUSE_S", 0.0)
    answers = ["not yet", "", "unused"]
    now = [0.0]

    async def attempt() -> str:
        now[0] += 1
        return answers.pop(0)

    assert await checks.retry("x", attempt, 10, lambda: now[0])
    assert answers == ["unused"]


async def test_retry_gives_up_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(checks, "RETRY_PAUSE_S", 0.0)
    now = [0.0]

    async def attempt() -> str:
        now[0] += 4
        raise OSError("refused")

    assert not await checks.retry("db", attempt, 10, lambda: now[0])
    assert "FAIL  db  (error (OSError))" in capsys.readouterr().out
    assert now[0] == 12


def test_code_has_exactly_one_migration_head() -> None:
    heads = checks.code_heads()
    assert len(heads) == 1
    assert heads[0][:4].isdigit()


async def test_migrations_check_compares_with_the_head(monkeypatch: pytest.MonkeyPatch) -> None:
    head = checks.code_heads()[0]
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://cashflow_app:x@db/cashflow")
    current: list[str | None] = [head]

    async def fake_revision(url: str) -> str | None:
        return current[0]

    monkeypatch.setattr(checks, "database_revision", fake_revision)
    assert await checks.run_migrations(0, lambda: 0.0)
    current[0] = "0001"
    assert not await checks.run_migrations(0, lambda: 0.0)


def test_required_env_exits_with_the_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEMPORAL_ADDRESS", raising=False)
    with pytest.raises(SystemExit, match="TEMPORAL_ADDRESS is not set"):
        checks.required_env("TEMPORAL_ADDRESS")
