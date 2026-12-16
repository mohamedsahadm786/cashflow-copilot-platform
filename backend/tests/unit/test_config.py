"""The settings fail fast, explain themselves, and never print a secret."""

from __future__ import annotations

import pytest

from cashflow.config import Settings, load_settings
from tests.conftest import VALID_ENV, make_settings


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """A clean environment holding VALID_ENV, with the repo .env file switched off."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in [
        *VALID_ENV,
        "DATABASE_MIGRATOR_URL",
        "KMS_KEY_ID",
        "LLM_MODE",
        "CORS_ORIGINS",
        "AWS_REGION",
        "S3_ENDPOINT_URL",
    ]:
        monkeypatch.delenv(name, raising=False)
    for name, value in VALID_ENV.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def _start_error() -> str:
    with pytest.raises(SystemExit) as exc:
        load_settings()
    message = str(exc.value.code)
    assert "refusing to start" in message
    return message


def test_valid_environment_loads(env: pytest.MonkeyPatch) -> None:
    s = load_settings()
    assert s.s3_bucket == "cashflow-test"
    assert s.database_url.get_secret_value().startswith("postgresql+asyncpg://cashflow_app:")


def test_secrets_never_appear_in_repr(env: pytest.MonkeyPatch) -> None:
    text = repr(load_settings())
    assert "app-secret-123" not in text
    assert "s3-secret-456" not in text


def test_missing_secrets_stop_the_start_and_name_every_one(
    env: pytest.MonkeyPatch,
) -> None:
    env.delenv("DATABASE_URL")
    env.delenv("S3_SECRET_KEY")
    message = _start_error()
    assert "DATABASE_URL" in message
    assert "S3_SECRET_KEY" in message


def test_empty_value_counts_as_missing(
    env: pytest.MonkeyPatch,
) -> None:
    env.setenv("S3_ACCESS_KEY", "")  # what `S3_ACCESS_KEY=` in .env produces
    assert "S3_ACCESS_KEY" in _start_error()


def test_error_message_never_contains_a_secret_value(
    env: pytest.MonkeyPatch,
) -> None:
    env.setenv("DATABASE_URL", "postgresql+asyncpg://postgres:super-secret-789@localhost/cashflow")
    message = _start_error()
    assert "super-secret-789" not in message
    assert "cashflow_app" in message  # it says what to use instead


@pytest.mark.parametrize("role", ["postgres", "cashflow_migrator"])
def test_app_refuses_privileged_database_roles(role: str) -> None:
    with pytest.raises(ValueError, match="row-level security"):
        make_settings(database_url=f"postgresql+asyncpg://{role}:pw@localhost:5433/cashflow")


def test_prod_needs_kms_and_rejects_the_local_key() -> None:
    with pytest.raises(ValueError) as exc:
        make_settings(app_env="prod", llm_mode="live")
    assert "LOCAL_MASTER_KEY must not be set in prod" in str(exc.value)
    assert "KMS_KEY_ID is required in prod" in str(exc.value)


def test_prod_with_kms_is_valid() -> None:
    s = make_settings(
        app_env="prod", llm_mode="live", local_master_key=None, kms_key_id="k-1",
        s3_access_key=None, s3_secret_key=None,
    )  # fmt: skip
    assert s.kms_key_id == "k-1"


def test_cors_origins_come_from_a_comma_list(env: pytest.MonkeyPatch) -> None:
    env.setenv("CORS_ORIGINS", "http://localhost:5173, https://app.example.com")
    assert load_settings().cors_origins == ["http://localhost:5173", "https://app.example.com"]


def test_cashflow_home_moves_the_repo_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """6.1: in the image the package is in site-packages; CASHFLOW_HOME says where `.env`,
    `var/` and the mounted dev extras live. Unset (laptop, CI): the checkout."""
    from pathlib import Path

    from cashflow import config

    monkeypatch.setenv("CASHFLOW_HOME", "/app")
    assert config._repo_root() == Path("/app")
    monkeypatch.delenv("CASHFLOW_HOME")
    assert (config._repo_root() / "backend" / "pyproject.toml").is_file()


# ------------------------------------------------------------------ 6.6: S3 via Pod Identity
def test_s3_keys_are_optional_on_aws() -> None:
    s = make_settings(s3_access_key=None, s3_secret_key=None)
    assert s.s3_access_key is None and s.s3_secret_key is None


@pytest.mark.parametrize("missing", ["s3_access_key", "s3_secret_key"])
def test_one_s3_key_without_the_other_is_refused(missing: str) -> None:
    with pytest.raises(ValueError, match="set both"):
        make_settings(**{missing: None})


def test_rustfs_needs_its_key_pair() -> None:
    with pytest.raises(ValueError, match="S3_ENDPOINT_URL is set"):
        make_settings(
            s3_endpoint_url="http://localhost:9000", s3_access_key=None, s3_secret_key=None
        )


def test_prod_refuses_static_s3_keys() -> None:
    with pytest.raises(ValueError, match="must not be set in prod"):
        make_settings(app_env="prod", llm_mode="live", local_master_key=None, kms_key_id="k-1")


def test_prod_without_s3_keys_is_valid() -> None:
    s = make_settings(
        app_env="prod", llm_mode="live", local_master_key=None, kms_key_id="k-1",
        s3_access_key=None, s3_secret_key=None,
    )  # fmt: skip
    assert s.s3_access_key is None


def test_test_mode_may_use_the_real_kms_instead_of_the_local_key() -> None:
    """The 6.6 seed Job: APP_ENV=test + LLM_MODE=replay, sealing with the cloud's key."""
    assert make_settings(local_master_key=None, kms_key_id="k-1").kms_key_id == "k-1"
    with pytest.raises(ValueError, match="LOCAL_MASTER_KEY is required outside prod"):
        make_settings(local_master_key=None)


def test_aws_region_comes_from_the_environment(env: pytest.MonkeyPatch) -> None:
    env.setenv("AWS_REGION", "eu-north-1")
    assert load_settings().aws_region == "eu-north-1"
