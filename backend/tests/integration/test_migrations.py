"""Migrations against the real Postgres, in the throwaway `cashflow_test` database.

1. upgrade head → downgrade base → upgrade head works (every downgrade() really undoes).
2. After `upgrade head` the database matches the models exactly (nothing forgotten in a
   migration, nothing changed in a model without a migration).
3. After `downgrade base` nothing of ours is left behind.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Engine, create_engine, inspect, text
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


def test_0004_downgrade_moves_rows_back_in_every_tenant(
    alembic_cfg: Config, engine: Engine
) -> None:
    """Regression (BUILD_LOG #014): under FORCE RLS the owner's data fix saw no tenant's rows
    and silently changed nothing, so the old CHECK then refused the table."""
    command.upgrade(alembic_cfg, "head")
    tid = uuid.uuid4()
    with engine.begin() as c:
        c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tid)})
        c.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:t, :s, 'x')"),
            {"t": tid, "s": f"m-{tid.hex[:8]}"},
        )
        cust = c.execute(
            text(
                "INSERT INTO customers (tenant_id, erp_id, name, name_normalised,"
                " payment_terms_days) VALUES (:t, 'c', 'C', 'c', 30) RETURNING id"
            ),
            {"t": tid},
        ).scalar_one()
        inv = c.execute(
            text(
                "INSERT INTO invoices (tenant_id, customer_id, erp_id, number, issue_date,"
                " due_date, total_amount, open_amount) VALUES (:t, :c, 'i', 'I-1',"
                " '2026-10-01', '2026-11-01', 500000, 500000) RETURNING id"
            ),
            {"t": tid, "c": cust},
        ).scalar_one()
        st = c.execute(
            text(
                "INSERT INTO bank_statements (tenant_id, file_name, file_sha256, object_key,"
                " format, account_iban, statement_date, opening_balance, closing_balance,"
                " line_count) VALUES (:t, 'f', :h, 'k', 'mt940', 'AE070331234567890123456',"
                " '2026-11-10', 0, 0, 1)"
                " RETURNING id"
            ),
            {"t": tid, "h": tid.hex * 2},
        ).scalar_one()
        line = c.execute(
            text(
                "INSERT INTO bank_lines (tenant_id, statement_id, line_no, value_date, amount,"
                " direction, status, unapplied_amount) VALUES (:t, :s, 1, '2026-11-10', 500000,"
                " 'credit', 'review', 500000) RETURNING id"
            ),
            {"t": tid, "s": st},
        ).scalar_one()
        c.execute(
            text(
                "INSERT INTO payment_allocations (tenant_id, bank_line_id, invoice_id, proposal_id,"
                " amount, confidence, method, reason, status) VALUES (:t, :l, :i, :p, 500000, 0.9,"
                " 'manual', 'x', 'needs_manual_action')"
            ),
            {"t": tid, "l": line, "i": inv, "p": uuid.uuid4()},
        )
    try:
        _downgrade_and_check(alembic_cfg, engine, tid)
    finally:  # leave the test database at head and clean, even when the check fails
        command.upgrade(alembic_cfg, "head")
        with engine.begin() as c:
            c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tid)})
            for table in (
                "payment_allocations",
                "bank_lines",
                "bank_statements",
                "invoices",
                "customers",
                "tenants",
            ):
                c.execute(text(f"DELETE FROM {table}"))  # noqa: S608  (fixed names; RLS scopes it)


def _downgrade_and_check(alembic_cfg: Config, engine: Engine, tid: uuid.UUID) -> None:
    command.downgrade(alembic_cfg, "0003")  # no tenant set: the fix must still reach the row
    with engine.begin() as c:
        c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tid)})
        status = c.execute(text("SELECT status FROM payment_allocations")).scalar_one()
        assert status == "pending_review"
        force = c.execute(
            text("SELECT relforcerowsecurity FROM pg_class WHERE relname = 'payment_allocations'")
        ).scalar_one()
        assert force is True  # switched back on in the same migration
