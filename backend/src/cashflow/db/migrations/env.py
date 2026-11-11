"""Alembic environment: runs migrations as `cashflow_migrator` (never the app role).

Where the database URL comes from, first match wins:
1. `config.attributes["database_url"]`: set by tests (tests/integration/test_migrations.py).
2. `-x db=test` on the command line: the migrator URL pointed at `cashflow_test`.
3. DATABASE_MIGRATOR_URL from the environment or the repo-root .env (MigratorSettings).
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import make_url

import cashflow.db.models  # noqa: F401  (registers every model on Base.metadata)
from cashflow.config import MigratorSettings
from cashflow.db.base import Base

config = context.config
if config.config_file_name is not None and not config.attributes.get("skip_logging"):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def database_url() -> str:
    if url := config.attributes.get("database_url"):
        return str(url)
    url = make_url(MigratorSettings().database_migrator_url.get_secret_value())  # type: ignore[call-arg]
    if context.get_x_argument(as_dictionary=True).get("db") == "test":
        url = url.set(database=f"{url.database}_test")
    return url.render_as_string(hide_password=False)


def run_migrations_offline() -> None:
    """`alembic upgrade head --sql`: print the SQL instead of running it (for review)."""
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
            # Postgres can run DDL inside a transaction: a failed migration leaves nothing
            # half-done.
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
