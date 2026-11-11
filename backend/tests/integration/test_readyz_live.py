"""/readyz against the real Compose stack (`make up` first; run with `make test-int`)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from cashflow.config import load_settings
from cashflow.main import create_app

pytestmark = pytest.mark.integration


def test_readyz_is_ready_against_the_real_stack() -> None:
    with TestClient(create_app(load_settings())) as client:
        r = client.get("/readyz")
    assert r.status_code == 200, r.text
    assert r.json()["checks"] == {"postgres": "ok", "redis": "ok"}


def test_readyz_reports_a_real_outage() -> None:
    # Nothing listens on 6390. (model_copy skips validation, so pass the SecretStr itself.)
    settings = load_settings().model_copy(
        update={"redis_url": SecretStr("redis://localhost:6390/0")}
    )
    with TestClient(create_app(settings)) as client:
        r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"] == {"postgres": "ok", "redis": "fail"}
