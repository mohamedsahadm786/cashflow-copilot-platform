"""The database itself refuses impossible data, even if the application has a bug.

Runs in `cashflow_test` as the migrator, each test inside a transaction that is rolled back.
These tests are about constraints. Row-level security (phase 1.3) binds the migrator too
(FORCE), so every write first sets the tenant it belongs to; RLS itself is tested in
test_rls.py. Foreign-key checks ignore RLS, so the cross-tenant FK tests still prove the FK.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from cashflow.config import MigratorSettings

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def test_db_url() -> str:
    url = make_url(MigratorSettings().database_migrator_url.get_secret_value())  # type: ignore[call-arg]
    url = url.set(database=f"{url.database}_test")
    assert url.database and url.database.endswith("_test")
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.attributes["database_url"] = url.render_as_string(hide_password=False)
    cfg.attributes["skip_logging"] = True
    command.upgrade(cfg, "head")
    return url.render_as_string(hide_password=False)


@pytest.fixture
def db(test_db_url: str) -> Iterator[Connection]:
    engine = create_engine(test_db_url)
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            yield conn
        finally:
            tx.rollback()
    engine.dispose()


def _as_tenant(db: Connection, tenant: uuid.UUID) -> None:
    db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})


def _insert(db: Connection, table: str, **values: Any) -> uuid.UUID:
    if table == "tenants":
        values.setdefault("id", uuid.uuid4())
    _as_tenant(db, values["id"] if table == "tenants" else values["tenant_id"])
    cols = ", ".join(values)
    params = ", ".join(f":{k}" for k in values)
    row = db.execute(
        text(f"INSERT INTO {table} ({cols}) VALUES ({params}) RETURNING id"),  # noqa: S608
        values,
    ).one()
    return uuid.UUID(str(row[0]))


def _tenant(db: Connection, slug: str) -> uuid.UUID:
    return _insert(db, "tenants", slug=slug, name=slug.title())


def _customer(db: Connection, tenant: uuid.UUID, erp_id: str = "C1") -> uuid.UUID:
    return _insert(
        db,
        "customers",
        tenant_id=tenant,
        erp_id=erp_id,
        name="Al Noor Medical",
        name_normalised="al noor medical",
        payment_terms_days=30,
    )


def _invoice(
    db: Connection,
    tenant: uuid.UUID,
    customer: uuid.UUID,
    total: str = "1000.00",
    open_: str = "1000.00",
    number: str = "INV-2026-0001",
) -> uuid.UUID:
    return _insert(
        db,
        "invoices",
        tenant_id=tenant,
        customer_id=customer,
        erp_id=number,
        number=number,
        issue_date="2026-11-01",
        due_date="2026-12-01",
        total_amount=Decimal(total),
        open_amount=Decimal(open_),
    )


def _rejects(db: Connection, constraint: str, fn: Any, *args: Any, **kwargs: Any) -> None:
    """The insert fails, and it fails because of *this* constraint (not some other error)."""
    savepoint = db.begin_nested()
    with pytest.raises(IntegrityError) as exc:
        fn(db, *args, **kwargs)
    savepoint.rollback()
    assert constraint in str(exc.value.orig), str(exc.value.orig)


# ------------------------------------------------------------------ money
def test_valid_invoice_is_accepted(db: Connection) -> None:
    t = _tenant(db, "rimalcrest")
    _invoice(db, t, _customer(db, t))


def test_open_amount_cannot_go_negative(db: Connection) -> None:
    t = _tenant(db, "rimalcrest")
    _rejects(db, "ck_invoices_open_amount_range", _invoice, t, _customer(db, t), open_="-0.01")


def test_open_amount_cannot_exceed_the_total(db: Connection) -> None:
    t = _tenant(db, "rimalcrest")
    _rejects(db, "ck_invoices_open_amount_range", _invoice, t, _customer(db, t), open_="1000.01")


def test_an_update_cannot_break_the_invariant_either(db: Connection) -> None:
    t = _tenant(db, "rimalcrest")
    inv = _invoice(db, t, _customer(db, t))

    def overpay(db: Connection) -> None:
        db.execute(
            text("UPDATE invoices SET open_amount = open_amount - 1500 WHERE id = :id"),
            {"id": inv},
        )

    _rejects(db, "ck_invoices_open_amount_range", overpay)


def test_money_keeps_exact_cents(db: Connection) -> None:
    t = _tenant(db, "rimalcrest")
    inv = _invoice(db, t, _customer(db, t), total="0.30", open_="0.30")
    db.execute(
        text("UPDATE invoices SET open_amount = open_amount - 0.10 - 0.20 WHERE id = :id"),
        {"id": inv},
    )
    left = db.execute(text("SELECT open_amount FROM invoices WHERE id = :id"), {"id": inv})
    assert left.scalar_one() == Decimal("0.00")  # with float this would be 5.55e-17


# ------------------------------------------------------------------ tenant safety
def test_invoice_cannot_point_at_another_tenants_customer(db: Connection) -> None:
    a = _tenant(db, "rimalcrest")
    b = _tenant(db, "other-co")
    b_customer = _customer(db, b)
    _rejects(db, "fk_invoices_tenant_id_customer_id", _invoice, a, b_customer)


def test_customer_parent_must_be_in_the_same_tenant(db: Connection) -> None:
    a = _tenant(db, "rimalcrest")
    b = _tenant(db, "other-co")
    b_parent = _customer(db, b, "PARENT")
    _rejects(
        db,
        "fk_customers_tenant_id_parent_customer_id",
        _insert,
        "customers",
        tenant_id=a,
        erp_id="CHILD",
        name="Child",
        name_normalised="child",
        payment_terms_days=30,
        parent_customer_id=b_parent,
    )


# ------------------------------------------------------------------ business rules
def test_the_same_bank_file_is_stored_once(db: Connection) -> None:
    t = _tenant(db, "rimalcrest")
    statement = {
        "tenant_id": t,
        "file_name": "statement_2026-11-10.mt940",
        "file_sha256": "a" * 64,
        "object_key": "tenants/x/bank/a.mt940",
        "format": "mt940",
        "account_iban": "AE070331234567890123456",
        "statement_date": "2026-11-10",
        "opening_balance": Decimal("0"),
        "closing_balance": Decimal("0"),
        "line_count": 0,
    }
    _insert(db, "bank_statements", **statement)
    _rejects(
        db, "uq_bank_statements_tenant_id_file_sha256", _insert, "bank_statements", **statement
    )


def test_unknown_status_is_rejected(db: Connection) -> None:
    t = _tenant(db, "rimalcrest")
    inv = _invoice(db, t, _customer(db, t))

    def typo(db: Connection) -> None:
        db.execute(text("UPDATE invoices SET status = 'payed' WHERE id = :id"), {"id": inv})

    _rejects(db, "ck_invoices_invoice_status", typo)


def test_paid_invoice_has_nothing_open(db: Connection) -> None:
    t = _tenant(db, "rimalcrest")
    inv = _invoice(db, t, _customer(db, t))

    def mark_paid(db: Connection) -> None:
        db.execute(text("UPDATE invoices SET status = 'paid' WHERE id = :id"), {"id": inv})

    _rejects(db, "ck_invoices_paid_means_nothing_open", mark_paid)


def test_messages_have_no_amount_limit_and_money_actions_need_one(db: Connection) -> None:
    t = _tenant(db, "rimalcrest")

    def limit(db: Connection, action: str, amount: str | None) -> None:
        _as_tenant(db, t)
        db.execute(
            text(
                "INSERT INTO approval_limits (tenant_id, role, action_type, max_amount)"
                " VALUES (:t, 'analyst', :a, :m)"
            ),
            {"t": t, "a": action, "m": amount},
        )

    limit(db, "payment_allocation", "25000.00")
    limit(db, "outbound_message", None)
    _rejects(db, "ck_approval_limits_amount_matches_action", limit, "credit_note", None)
