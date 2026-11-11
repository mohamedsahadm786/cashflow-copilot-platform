"""/healthz never looks outside the process; /readyz reports each dependency, fast."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator, Mapping

import pytest
from fastapi.testclient import TestClient

from cashflow.api import health
from cashflow.api.health import ReadinessCheck
from cashflow.config import Settings
from cashflow.main import create_app


async def _ok() -> None:
    return None


async def _broken() -> None:
    raise ConnectionRefusedError("connect to cashflow_app@10.0.0.5:5432 refused")


async def _hangs() -> None:
    await asyncio.sleep(30)


def _client(settings: Settings, checks: Mapping[str, ReadinessCheck]) -> Iterator[TestClient]:
    with TestClient(create_app(settings, readiness_checks=checks)) as client:
        yield client


@pytest.fixture
def healthy(settings: Settings) -> Iterator[TestClient]:
    yield from _client(settings, {"postgres": _ok, "redis": _ok})


@pytest.fixture
def redis_down(settings: Settings) -> Iterator[TestClient]:
    yield from _client(settings, {"postgres": _ok, "redis": _broken})


def test_healthz_is_ok_even_when_dependencies_are_down(redis_down: TestClient) -> None:
    r = redis_down.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_readyz_ok_when_every_check_passes(healthy: TestClient) -> None:
    r = healthy.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "checks": {"postgres": "ok", "redis": "ok"}}


def test_readyz_names_the_failing_dependency(redis_down: TestClient) -> None:
    r = redis_down.get("/readyz")
    assert r.status_code == 503
    assert r.headers["content-type"] == "application/problem+json"
    assert r.headers["retry-after"] == "5"
    body = r.json()
    assert body["checks"] == {"postgres": "ok", "redis": "fail"}
    assert body["status"] == 503
    assert "trace_id" in body


def test_readyz_never_leaks_the_error_text(redis_down: TestClient) -> None:
    text = redis_down.get("/readyz").text
    assert "10.0.0.5" not in text
    assert "refused" not in text


def test_failed_check_is_logged_with_its_reason(
    redis_down: TestClient, json_logs: list[dict[str, object]]
) -> None:
    redis_down.get("/readyz")
    failure = next(line for line in json_logs if line["msg"] == "readiness check failed")
    assert failure["check"] == "redis"
    assert failure["error_type"] == "ConnectionRefusedError"
    assert failure["trace_id"]


def test_a_hung_dependency_gives_a_fast_503(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.2)
    for client in _client(settings, {"postgres": _hangs, "redis": _ok}):
        begin = time.perf_counter()
        r = client.get("/readyz")
        assert time.perf_counter() - begin < 2
        assert r.status_code == 503
        assert r.json()["checks"]["postgres"] == "fail"
