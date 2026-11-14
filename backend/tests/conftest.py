"""Shared fixtures. Unit and API tests never touch the real .env, Postgres or Redis."""

from __future__ import annotations

import base64
import json
import logging
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from cashflow.auth.keys import generate_key_files
from cashflow.config import Settings
from cashflow.observability.logs import JsonFormatter

# One throwaway ES256 key pair for the whole test run (never the laptop's var/keys).
TEST_KEYS = Path(tempfile.mkdtemp(prefix="cashflow-test-keys-"))
generate_key_files(TEST_KEYS / "jwt.pem", TEST_KEYS / "jwt.pub")

VALID_ENV = {
    "APP_ENV": "test",
    "DATABASE_URL": "postgresql+asyncpg://cashflow_app:app-secret-123@localhost:5433/cashflow",
    "REDIS_URL": "redis://localhost:6379/0",
    "S3_BUCKET": "cashflow-test",
    "S3_ACCESS_KEY": "test-access",
    "S3_SECRET_KEY": "s3-secret-456",
    # 32 zero bytes: obviously not a real key (a random-looking value trips gitleaks, rightly).
    "LOCAL_MASTER_KEY": base64.b64encode(bytes(32)).decode(),
    "JWT_PRIVATE_KEY_PATH": str(TEST_KEYS / "jwt.pem"),
    "JWT_PUBLIC_KEY_PATH": str(TEST_KEYS / "jwt.pub"),
}


def make_settings(**overrides: Any) -> Settings:
    """Settings from plain values: no environment, no .env file."""
    values: dict[str, Any] = {k.lower(): v for k, v in VALID_ENV.items()} | overrides
    return Settings.model_validate(values)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


class _ListHandler(logging.Handler):
    """Formats each record the moment it's logged, while the request context is still bound."""

    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(JsonFormatter("api"))
        self.lines: list[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(self.format(record)))


@pytest.fixture
def json_logs() -> Iterator[list[dict[str, Any]]]:
    handler = _ListHandler()
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        yield handler.lines
    finally:
        root.removeHandler(handler)
