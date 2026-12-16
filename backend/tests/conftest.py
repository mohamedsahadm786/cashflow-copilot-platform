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


# Every optional outside secret, set to "none" so the laptop's .env and environment can't
# leak in (an OS-level OPENAI_API_KEY did, 18 Nov 2026).
NO_OUTSIDE_SECRETS: dict[str, Any] = {
    "anthropic_api_key": None,
    "openai_api_key": None,
    "openrouter_api_key": None,
    "azure_openai_endpoint": None,
    "azure_openai_api_key": None,
    "langfuse_public_key": None,
    "langfuse_secret_key": None,
    "langfuse_host": None,
    "otel_exporter_otlp_endpoint": None,  # a test never exports spans (2.5)
    "oidc_entra_client_id": None,
    "oidc_entra_client_secret": None,
    "oidc_google_client_id": None,
    "oidc_google_client_secret": None,
    "gmail_push_audience": None,
    "gmail_push_service_account": None,
    "gmail_oauth_client_id": None,
    "gmail_oauth_client_secret": None,
    "gmail_pubsub_topic": None,
    "sf_client_id": None,
    "sf_client_secret": None,
    "sf_seed_client_id": None,
    "sf_seed_client_secret": None,
    "aws_region": None,  # 6.6: a CloudShell / CI AWS_REGION must not decide a unit test
}


def make_settings(**overrides: Any) -> Settings:
    """Settings from plain values: no environment, no .env file."""
    values: dict[str, Any] = (
        {k.lower(): v for k, v in VALID_ENV.items()} | NO_OUTSIDE_SECRETS | overrides
    )
    # `_env_file=None`: model_validate() would still read the repo's .env, which holds real
    # API keys on the laptop. Explicit values (above) also beat Windows environment
    # variables. A unit test must never be able to reach a real key.
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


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
