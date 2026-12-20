"""Every model follows docs/BLUEPRINT.md section 4.4. Runs without a database.

These tests read `Base.metadata`, so a new model is checked the moment it's imported in
`cashflow/db/models/__init__.py`. When one fails, the message says which table and why.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import (
    DateTime,
    Enum,
    Float,
    ForeignKeyConstraint,
    Numeric,
    Table,
    UniqueConstraint,
)

import cashflow.db.models  # noqa: F401
from cashflow.db.base import Base

# Tables that are not owned by one tenant. Each entry needs a reason.
GLOBAL_TABLES = {
    "tenants": "its own id is the tenant",
    # 6.6c (ADR-043): our staff and what happens outside every tenant; no tenant data.
    "platform_users": "our own staff, never a tenant's people",
    "platform_refresh_tokens": "our staff's sessions",
    "platform_audit_log": "events outside every tenant (staff login, company created)",
    "mcp_clients": "OAuth clients registered before any tenant is known (RFC 7591)",
    # 6.6d: staff password resets and the platform's own sending mailbox; no tenant data.
    "platform_password_resets": "our staff's password-reset links",
    "platform_mailbox": "the platform's own sending mailbox (gmail.send), not a tenant's",
    # P3-22a (ADR-045): our staff's second factor; no tenant data.
    "platform_user_mfa": "our staff's TOTP secrets (sealed), never a tenant's people",
    "platform_mfa_recovery_codes": "our staff's MFA recovery codes (hashes only)",
}
# Status-like columns that are deliberately NOT a CHECK list. Each entry needs a reason.
UNCONSTRAINED = {
    ("outbox", "event_type"): "open set; validated by the event envelope schemas (section 10)",
    ("outbox", "aggregate_type"): "open set; follows event_type",
    ("audit_log", "subject_type"): "anything can be audited; an open set by design",
    ("platform_audit_log", "subject_type"): "as audit_log.subject_type",
    ("customer_relationships", "account_type"): "a copy of a CRM picklist the tenant can extend",
}
# Event-like tables record when the thing happened instead of a separate created_at.
CREATION_TIME = ("created_at", "occurred_at", "processed_at", "received_at")
MONEY_NAME = re.compile(r"(amount|balance|price|total|tolerance)$")
CONSTRAINED_NAME = re.compile(
    r"^(status|kind|role|format|direction|decision|tier|.*_type|.*_tier)$"
)
SNAKE_CASE = re.compile(r"^[a-z][a-z0-9_]*$")

ALL_TABLES = list(Base.metadata.sorted_tables)
TENANT_TABLES = [t for t in ALL_TABLES if t.name not in GLOBAL_TABLES]


def _ids(tables: list[Table]) -> list[str]:
    return [t.name for t in tables]


def _leading_column_sets(table: Table) -> list[tuple[str, ...]]:
    """Column lists of every index, unique constraint and the primary key."""
    sets = [tuple(c.name for c in table.primary_key.columns)]
    sets += [tuple(c.name for c in ix.columns) for ix in table.indexes]
    sets += [
        tuple(c.name for c in uq.columns)
        for uq in table.constraints
        if isinstance(uq, UniqueConstraint)
    ]
    return sets


@pytest.mark.parametrize("table", TENANT_TABLES, ids=_ids(TENANT_TABLES))
def test_business_table_has_tenant_id(table: Table) -> None:
    assert "tenant_id" in table.c, f"{table.name}: every business table needs tenant_id"
    col = table.c.tenant_id
    assert not col.nullable, f"{table.name}.tenant_id must be NOT NULL"
    targets = {fk.target_fullname for fk in col.foreign_keys}
    assert "tenants.id" in targets, f"{table.name}.tenant_id must reference tenants.id"


@pytest.mark.parametrize("table", TENANT_TABLES, ids=_ids(TENANT_TABLES))
def test_rows_can_be_composite_fk_targets(table: Table) -> None:
    if "id" not in table.c:
        pytest.skip("no surrogate id (natural composite key)")
    assert ("tenant_id", "id") in _leading_column_sets(table), (
        f'{table.name}: add UniqueConstraint("tenant_id", "id") so other tables can '
        "reference (tenant_id, id)"
    )


@pytest.mark.parametrize("table", TENANT_TABLES, ids=_ids(TENANT_TABLES))
def test_links_between_tenant_tables_are_composite(table: Table) -> None:
    for fk in table.foreign_key_constraints:
        assert isinstance(fk, ForeignKeyConstraint)
        if fk.referred_table.name in GLOBAL_TABLES:
            continue
        pairs = [(e.parent.name, e.column.name) for e in fk.elements]
        assert ("tenant_id", "tenant_id") in pairs, (
            f"{table.name}: the FK {[p for p, _ in pairs]} → {fk.referred_table.name} must "
            "include tenant_id, or a row could point at another tenant's row"
        )


@pytest.mark.parametrize("table", ALL_TABLES, ids=_ids(ALL_TABLES))
def test_every_foreign_key_is_indexed(table: Table) -> None:
    covered = _leading_column_sets(table)
    for fk in table.foreign_key_constraints:
        cols = tuple(fk.column_keys)
        assert any(s[: len(cols)] == cols for s in covered), (
            f"{table.name}: no index starts with {cols}. Unindexed FKs make deletes on the "
            "parent and joins slow (Postgres doesn't index FKs by itself)"
        )


@pytest.mark.parametrize("table", ALL_TABLES, ids=_ids(ALL_TABLES))
def test_money_is_exact_numeric(table: Table) -> None:
    for col in table.c:
        assert not isinstance(col.type, Float), f"{table.name}.{col.name}: never float"
        if MONEY_NAME.search(col.name):
            assert isinstance(col.type, Numeric), f"{table.name}.{col.name} must be NUMERIC"
            assert col.type.scale == 2, f"{table.name}.{col.name}: money has 2 decimals"


@pytest.mark.parametrize("table", ALL_TABLES, ids=_ids(ALL_TABLES))
def test_times_are_timezone_aware(table: Table) -> None:
    for col in table.c:
        if isinstance(col.type, DateTime):
            assert col.type.timezone, f"{table.name}.{col.name} must be timestamptz"


@pytest.mark.parametrize("table", ALL_TABLES, ids=_ids(ALL_TABLES))
def test_status_like_columns_are_constrained(table: Table) -> None:
    for col in table.c:
        if CONSTRAINED_NAME.match(col.name) and (table.name, col.name) not in UNCONSTRAINED:
            assert isinstance(col.type, Enum) and not col.type.native_enum, (
                f"{table.name}.{col.name}: use db_enum(...) so the database rejects "
                "unknown values (a CHECK constraint)"
            )


@pytest.mark.parametrize("table", ALL_TABLES, ids=_ids(ALL_TABLES))
def test_names_are_snake_case(table: Table) -> None:
    assert SNAKE_CASE.match(table.name), table.name
    for col in table.c:
        assert SNAKE_CASE.match(col.name), f"{table.name}.{col.name}"


@pytest.mark.parametrize("table", ALL_TABLES, ids=_ids(ALL_TABLES))
def test_every_table_records_when_rows_were_created(table: Table) -> None:
    assert any(name in table.c for name in CREATION_TIME), f"{table.name}: add CreatedAt"
