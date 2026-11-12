"""Migrations against the real Postgres, in the throwaway `cashflow_test` database.

1. upgrade head → downgrade base → upgrade head works (every downgrade() really undoes).
2. After `upgrade head` the database matches the models exactly (nothing forgotten in a
   migration, nothing changed in a model without a migration).
3. After `downgrade base` nothing of ours is left behind.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Engine, create_engine, inspect
from sqlalchemy.engine import make_url

from cashflow.config import MigratorSettings
from cashflow.db.base import Base

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def test_db_url() -> str:
    url = make_url(MigratorSettings().database_migrator_url.get_secret_value())  # type: ignore[call-arg]
    url = url.set(database=f"{url.database}_test")
    assert url.database and url.database.endswith("_test"), "refusing to touch a non-test DB"
    return url.render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def alembic_cfg(test_db_url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.attributes["database_url"] = test_db_url
    cfg.attributes["skip_logging"] = True
    return cfg


@pytest.fixture(scope="module")
def engine(test_db_url: str) -> Iterator[Engine]:
    eng = create_engine(test_db_url)
    yield eng
    eng.dispose()


def _our_tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) - {"alembic_version"}


def test_upgrade_downgrade_upgrade(alembic_cfg: Config, engine: Engine) -> None:
    command.downgrade(alembic_cfg, "base")  # start clean, whatever a past run left
    command.upgrade(alembic_cfg, "head")
    assert _our_tables(engine) == set(Base.metadata.tables)

    command.downgrade(alembic_cfg, "base")
    assert _our_tables(engine) == set(), "downgrade() left tables behind"

    command.upgrade(alembic_cfg, "head")
    assert _our_tables(engine) == set(Base.metadata.tables)


def test_database_matches_the_models(alembic_cfg: Config, engine: Engine) -> None:
    command.upgrade(alembic_cfg, "head")
    with engine.connect() as conn:
        diff = compare_metadata(
            MigrationContext.configure(
                conn, opts={"compare_type": True, "compare_server_default": True}
            ),
            Base.metadata,
        )
    assert diff == [], f"models and migrations disagree; run `make db-revision`: {diff}"
