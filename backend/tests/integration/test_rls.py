"""Tenant isolation, proven against Postgres as the application role (docs/BLUEPRINT.md 4.2).

Every test connects as `cashflow_app` (no BYPASSRLS) to `cashflow_test`, creates two fresh
tenants A and B with one customer and one invoice each, and removes them afterwards.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from cashflow.config import MigratorSettings, load_settings
from cashflow.db import models  # noqa: F401  (registers every table on Base.metadata)
from cashflow.db.base import Base
from cashflow.observability import context as log_context
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]


@dataclass
class Tenant:
    id: uuid.UUID
    slug: str
    customer_id: uuid.UUID
    invoice_number: str
    invoice_id: uuid.UUID


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    url = make_url(MigratorSettings().database_migrator_url.get_secret_value())  # type: ignore[call-arg]
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.attributes["database_url"] = url.set(database=f"{url.database}_test").render_as_string(
        hide_password=False
    )
    cfg.attributes["skip_logging"] = True
    command.upgrade(cfg, "head")


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    url = make_url(load_settings().database_url.get_secret_value())
    url = url.set(database=f"{url.database}_test")
    assert url.username == "cashflow_app", "these tests must run as the app role"
    # One connection only: the pool-leak test needs to reuse the same physical connection.
    eng = create_async_engine(url, pool_size=1, max_overflow=0)
    yield eng
    await eng.dispose()


@pytest.fixture
def sm(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _create_tenant(
    sm: async_sessionmaker[AsyncSession], slug: str, status: str = "active"
) -> Tenant:
    tid = uuid.uuid4()
    number = f"INV-{slug}"
    async with tenant_transaction(sm, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name, status) VALUES (:id, :slug, :slug, :st)"),
            {"id": tid, "slug": slug, "st": status},
        )
        cid = (
            await s.execute(
                text(
                    "INSERT INTO customers (tenant_id, erp_id, name, name_normalised,"
                    " payment_terms_days) VALUES (:t, 'C1', 'Cust', 'cust', 30) RETURNING id"
                ),
                {"t": tid},
            )
        ).scalar_one()
        iid = (
            await s.execute(
                text(
                    "INSERT INTO invoices (tenant_id, customer_id, erp_id, number, issue_date,"
                    " due_date, total_amount, open_amount) VALUES (:t, :c, :n, :n,"
                    " '2026-11-01', '2026-12-01', 500, 500) RETURNING id"
                ),
                {"t": tid, "c": cid, "n": number},
            )
        ).scalar_one()
    return Tenant(tid, slug, cid, number, iid)


async def _delete_tenant(sm: async_sessionmaker[AsyncSession], t: Tenant) -> None:
    async with tenant_transaction(sm, t.id) as s:
        for table in ("invoices", "customers"):
            await s.execute(text(f"DELETE FROM {table}"))  # noqa: S608  (RLS scopes it)
        await s.execute(text("DELETE FROM tenants"))


@pytest.fixture
async def two_tenants(
    sm: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[Tenant, Tenant]]:
    suffix = uuid.uuid4().hex[:8]
    a = await _create_tenant(sm, f"a-{suffix}")
    b = await _create_tenant(sm, f"b-{suffix}")
    yield a, b
    await _delete_tenant(sm, a)
    await _delete_tenant(sm, b)


async def _count(s: AsyncSession, table: str) -> int:
    return int((await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one())  # noqa: S608


# ------------------------------------------------------------------ the four core proofs
async def test_no_tenant_set_sees_zero_rows(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    async with sm() as s, s.begin():
        for table in ("tenants", "customers", "invoices"):
            assert await _count(s, table) == 0, f"{table} visible without a tenant"


async def test_each_tenant_sees_only_its_own_rows(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    for me, other in (two_tenants, two_tenants[::-1]):
        async with tenant_transaction(sm, me.id) as s:
            numbers = (await s.execute(text("SELECT number FROM invoices"))).scalars().all()
            assert numbers == [me.invoice_number]
            slugs = (await s.execute(text("SELECT slug FROM tenants"))).scalars().all()
            assert slugs == [me.slug]
            # Asking for the other tenant's invoice by id finds nothing.
            row = await s.execute(
                text("SELECT 1 FROM invoices WHERE id = :id"), {"id": other.invoice_id}
            )
            assert row.first() is None


async def test_cannot_write_a_row_into_another_tenant(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = two_tenants
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_transaction(sm, a.id) as s:
            await s.execute(
                text(
                    "INSERT INTO customers (tenant_id, erp_id, name, name_normalised,"
                    " payment_terms_days) VALUES (:b, 'X', 'X', 'x', 30)"
                ),
                {"b": b.id},
            )


async def test_cannot_move_a_row_to_another_tenant(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = two_tenants
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_transaction(sm, a.id) as s:
            await s.execute(
                text("UPDATE invoices SET tenant_id = :b WHERE id = :id"),
                {"b": b.id, "id": a.invoice_id},
            )


async def test_cannot_change_or_delete_another_tenants_rows(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = two_tenants
    async with tenant_transaction(sm, a.id) as s:
        upd = await s.execute(
            text("UPDATE invoices SET open_amount = 0 WHERE id = :id"), {"id": b.invoice_id}
        )
        dele = await s.execute(text("DELETE FROM invoices WHERE id = :id"), {"id": b.invoice_id})
        assert (upd.rowcount, dele.rowcount) == (0, 0)  # type: ignore[attr-defined]
    async with tenant_transaction(sm, b.id) as s:
        amount = (await s.execute(text("SELECT open_amount FROM invoices"))).scalar_one()
        assert amount == Decimal("500.00")


# ------------------------------------------------------------------ no leaks, fail closed
async def test_tenant_does_not_leak_through_the_connection_pool(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    a, _ = two_tenants
    async with tenant_transaction(sm, a.id) as s:
        pid_a = (await s.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        assert await _count(s, "invoices") == 1
    async with sm() as s, s.begin():  # the very same pooled connection, no tenant set
        assert (await s.execute(text("SELECT pg_backend_pid()"))).scalar_one() == pid_a
        setting = await s.execute(text("SELECT current_setting('app.tenant_id', true)"))
        assert setting.scalar_one() in (None, "")  # '' after a local set: hence NULLIF
        assert await _count(s, "invoices") == 0


async def test_committing_inside_the_block_fails_closed(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    a, _ = two_tenants
    async with sm() as s:
        async with s.begin():
            await s.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(a.id)})
            assert await _count(s, "invoices") == 1
        # A new transaction on the same session: the local setting is gone.
        async with s.begin():
            assert await _count(s, "invoices") == 0


# ------------------------------------------------------------------ the app can't opt out
async def test_app_role_cannot_switch_rls_off(sm: async_sessionmaker[AsyncSession]) -> None:
    with pytest.raises(DBAPIError, match="must be owner"):
        async with sm() as s, s.begin():
            await s.execute(text("ALTER TABLE invoices DISABLE ROW LEVEL SECURITY"))
    # row_security = off doesn't bypass for a non-BYPASSRLS role: the query errors instead.
    with pytest.raises(DBAPIError, match="row-level security"):
        async with sm() as s, s.begin():
            await s.execute(text("SET LOCAL row_security = off"))
            await _count(s, "invoices")


async def test_every_tenant_table_has_rls_forced_and_a_policy(
    sm: async_sessionmaker[AsyncSession],
) -> None:
    """Generic: any table with a tenant_id column (plus tenants) must be protected.

    A future migration that adds a table and forgets RLS fails here.
    """
    async with sm() as s, s.begin():
        rows = (
            await s.execute(
                text(
                    """
                    SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                           EXISTS (SELECT 1 FROM pg_policies p
                                   WHERE p.schemaname = 'public' AND p.tablename = c.relname
                                     AND p.policyname = 'tenant_isolation'
                                     AND p.qual LIKE '%app.tenant_id%'
                                     AND p.with_check LIKE '%app.tenant_id%') AS has_policy
                    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind = 'r'
                      AND (c.relname = 'tenants' OR EXISTS (
                            SELECT 1 FROM information_schema.columns col
                            WHERE col.table_schema = 'public' AND col.table_name = c.relname
                              AND col.column_name = 'tenant_id'))
                    ORDER BY c.relname
                    """
                )
            )
        ).all()
    # Every model with tenant_id, plus tenants: derived, so a new table is checked by itself.
    expected = {
        t.name for t in Base.metadata.tables.values() if "tenant_id" in t.c or t.name == "tenants"
    }
    assert {r.relname for r in rows} == expected
    unprotected = [r.relname for r in rows if not (r[1] and r[2] and r.has_policy)]
    assert unprotected == [], f"tables without forced RLS + tenant_isolation: {unprotected}"


# ------------------------------------------------------------------ cross-tenant lookup
async def test_platform_lookup_lists_active_tenants_only(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = two_tenants
    suspended = await _create_tenant(sm, f"s-{uuid.uuid4().hex[:8]}", status="suspended")
    try:
        found = {t.slug: t.tenant_id for t in await list_active_tenants(sm)}
        assert found[a.slug] == a.id
        assert found[b.slug] == b.id
        assert suspended.slug not in found
    finally:
        await _delete_tenant(sm, suspended)


async def test_lookup_function_is_narrow_and_hardened(
    sm: async_sessionmaker[AsyncSession],
) -> None:
    async with sm() as s, s.begin():
        fn = (
            await s.execute(
                text(
                    "SELECT p.prosecdef, p.proconfig, pg_get_userbyid(p.proowner) AS owner,"
                    " pg_get_function_result(p.oid) AS result"
                    " FROM pg_proc p WHERE p.proname = 'platform_list_active_tenants'"
                )
            )
        ).one()
    assert fn.prosecdef  # SECURITY DEFINER
    assert fn.owner == "cashflow_lookup"
    assert fn.proconfig == ["search_path=pg_catalog, public"]
    assert fn.result == "TABLE(tenant_id uuid, slug text)"  # only these two columns


@pytest.mark.parametrize(
    ("name", "result"),
    [
        ("auth_find_invite", "TABLE(invite_id uuid, tenant_id uuid)"),
        ("auth_find_password_reset", "TABLE(reset_id uuid, tenant_id uuid)"),  # 6.6d (0031)
        (
            "platform_list_tenants",
            "TABLE(tenant_id uuid, slug text, name text, status text, residency_tier text,"
            " base_currency text, created_at timestamp with time zone)",
        ),
    ],
)
async def test_onboarding_lookups_are_narrow_and_hardened(
    sm: async_sessionmaker[AsyncSession], name: str, result: str
) -> None:
    """6.6c (0030): the invitation lookup returns an id and a tenant; the platform console's
    companies list returns who the companies are, never what they hold."""
    async with sm() as s, s.begin():
        fn = (
            await s.execute(
                text(
                    "SELECT p.prosecdef, p.proconfig, pg_get_userbyid(p.proowner) AS owner,"
                    " pg_get_function_result(p.oid) AS result"
                    " FROM pg_proc p WHERE p.proname = :n"
                ),
                {"n": name},
            )
        ).one()
    assert fn.prosecdef
    assert fn.owner == "cashflow_lookup"
    assert fn.proconfig == ["search_path=pg_catalog, public"]
    assert fn.result == result


async def test_the_companies_list_sees_every_tenant_but_no_rows_of_theirs(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    """The platform console's list, with NO tenant set: both companies appear (through the
    lookup role's policy), while the app role in the same transaction sees no invoice."""
    a, b = two_tenants
    async with sm() as s, s.begin():
        slugs = {r.slug for r in await s.execute(text("SELECT slug FROM platform_list_tenants()"))}
        invoices = await _count(s, "invoices")
    assert {a.slug, b.slug} <= slugs
    assert invoices == 0


# Every table a cashflow_lookup function reads or writes (derived in migration 0029 from the
# function bodies) and the one command its `lookup_definer` policy covers.
LOOKUP_POLICIES = {
    "connections": "SELECT",
    "event_deliveries": "ALL",
    "mcp_auth_codes": "SELECT",
    "mcp_refresh_tokens": "SELECT",
    "outbox": "ALL",
    "password_resets": "SELECT",  # 6.6d: auth_find_password_reset (migration 0031)
    "refresh_tokens": "SELECT",
    "sso_identities": "SELECT",
    "tenant_sso_config": "SELECT",
    "tenants": "SELECT",
    "user_invites": "SELECT",  # 6.6c: auth_find_invite (migration 0030)
    "users": "SELECT",
}


async def test_lookup_role_has_no_bypassrls_and_cannot_log_in(
    sm: async_sessionmaker[AsyncSession],
) -> None:
    """The same model as RDS, where the bootstrap admin can't grant BYPASSRLS (0029)."""
    async with sm() as s, s.begin():
        role = (
            await s.execute(
                text(
                    "SELECT rolbypassrls, rolcanlogin, rolsuper FROM pg_roles"
                    " WHERE rolname = 'cashflow_lookup'"
                )
            )
        ).one()
    assert role.rolbypassrls is False, (
        "cashflow_lookup still has BYPASSRLS: run deploy/compose/postgres/create-lookup-role.sh"
    )
    assert role.rolcanlogin is False
    assert role.rolsuper is False


async def test_lookup_policies_cover_exactly_the_tables_the_role_is_granted(
    sm: async_sessionmaker[AsyncSession],
) -> None:
    """A future lookup on a new table needs a GRANT; without its policy it would see 0 rows."""
    async with sm() as s, s.begin():
        granted = set(
            (
                await s.execute(
                    text(
                        """
                        SELECT c.relname FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0
                        CROSS JOIN LATERAL aclexplode(a.attacl) AS x
                        WHERE n.nspname = 'public' AND x.grantee = 'cashflow_lookup'::regrole
                        UNION
                        SELECT c.relname FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        CROSS JOIN LATERAL aclexplode(c.relacl) AS x
                        WHERE n.nspname = 'public' AND c.relkind = 'r'
                          AND x.grantee = 'cashflow_lookup'::regrole
                        """
                    )
                )
            ).scalars()
        )
        policies = {
            r.tablename: (r.cmd, r.permissive, r.qual, r.with_check)
            for r in (
                await s.execute(
                    text(
                        "SELECT tablename, cmd, permissive, qual, with_check FROM pg_policies"
                        " WHERE schemaname = 'public' AND policyname = 'lookup_definer'"
                        " AND roles = ARRAY['cashflow_lookup']::name[]"
                    )
                )
            ).all()
        }
    assert granted == set(LOOKUP_POLICIES)
    assert set(policies) == set(LOOKUP_POLICIES)
    for table, cmd in LOOKUP_POLICIES.items():
        want_check = "true" if cmd == "ALL" else None
        assert policies[table] == (cmd, "PERMISSIVE", "true", want_check), table


async def test_login_lookup_finds_a_user_the_app_role_cannot_see(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    """Through the lookup_definer policies, not BYPASSRLS: the function sees across tenants,
    the app role in the same transaction (no tenant) sees nothing."""
    a, b = two_tenants
    email = f"lookup-{uuid.uuid4().hex[:8]}@example.ae"
    for t in (a, b):  # the same email in both tenants: the slug picks one
        async with tenant_transaction(sm, t.id) as s:
            await s.execute(
                text(
                    "INSERT INTO users (tenant_id, email, display_name, role)"
                    " VALUES (:t, :e, 'Lookup', 'analyst')"
                ),
                {"t": t.id, "e": email},
            )
    try:
        async with sm() as s, s.begin():
            found = (
                await s.execute(
                    text("SELECT user_id, tenant_id FROM auth_find_local_user(:t, :e)"),
                    {"t": a.slug.upper(), "e": email.upper()},
                )
            ).all()
            assert [r.tenant_id for r in found] == [a.id]
            assert await _count(s, "users") == 0
            assert await _count(s, "tenants") == 0
    finally:
        for t in (a, b):
            async with tenant_transaction(sm, t.id) as s:
                await s.execute(text("DELETE FROM approval_limits"))
                await s.execute(text("DELETE FROM users"))


# ------------------------------------------------------------------ the Python guard rails
async def test_tenant_id_must_be_a_uuid_not_a_string(
    sm: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(TypeError, match=r"uuid\.UUID"):
        async with tenant_transaction(sm, "not-a-uuid"):  # type: ignore[arg-type]
            pass


async def test_log_lines_inside_the_block_carry_the_tenant(
    sm: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    a, _ = two_tenants
    async with tenant_transaction(sm, a.id):
        assert log_context.current()["tenant_id"] == str(a.id)
    assert "tenant_id" not in log_context.current()
