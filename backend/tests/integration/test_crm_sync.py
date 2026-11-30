"""The CRM sync and the sales-hold rule against Postgres (phase 4.0, ADR-021).

The phase's proof: the demo org (corpus/crm/salesforce_seed.json in the fake Salesforce)
syncs 10 linked accounts, 35 contacts and 11 open deals, the prospect ignored; a second sync
changes nothing; a crash on page 2 is finished by the retry with no duplicates; the rule at the
corpus date opens exactly one hold (Abu Dhabi Hospitality, AED 245,000) with its task, audit row
and outbox event in one transaction, plus one "check the deal currency" task; every release
path; a CRM contact never reaches the sender gate or the send; no CRM = no schedule, no hold.

`today` is always passed (AS_OF = the corpus date): nothing here depends on the real date.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select, text
from temporalio.testing import ActivityEnvironment

from cashflow.config import REPO_ROOT
from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.connectors.fake import FakeErpConnector
from cashflow.connectors.mail.gmail import TokenCache
from cashflow.connectors.salesforce import crm_tool
from cashflow.connectors.salesforce.client import SalesforceClient
from cashflow.connectors.salesforce.connector import EXTERNAL_ID, SalesforceConnector
from cashflow.connectors.salesforce.fake import (
    FAKE_CLIENT_ID,
    FAKE_CLIENT_SECRET,
    FAKE_DOMAIN,
    FakeSalesforce,
    make_id,
)
from cashflow.crm.holds import (
    HoldReport,
    evaluate_sales_holds,
    is_on_sales_hold,
    release_sales_hold,
)
from cashflow.db.enums import ConnectionKind, ConnectionStatus
from cashflow.db.models.actions import OutboundMessage
from cashflow.db.models.crm import CrmContact
from cashflow.db.models.integrations import Connection
from cashflow.db.models.search import Dispute
from cashflow.disputes.credit import _recipient
from cashflow.mail.outbound import blocked_reason
from cashflow.mail.sender import sender_is_known
from cashflow.security.envelope import kms_from_settings
from cashflow.sync.connections import create_connection, read_secret
from cashflow.sync.crm import CrmSyncReport, reconcile_open_opportunities, run_crm_sync
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.crm_activities import CrmActivities
from cashflow.workflows.schedules import wanted_schedules
from cashflow.workflows.types import CrmSyncRef, TenantRef
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app

pytestmark = pytest.mark.integration

AS_OF = dt.date(2026, 11, 10)
TABLES = (
    "outbox",
    "sales_holds",
    "ar_tasks",
    "crm_opportunities",
    "crm_contacts",
    "customer_relationships",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "connections",
    "users",
)
SEED = json.loads((REPO_ROOT / "corpus/crm/salesforce_seed.json").read_text(encoding="utf-8"))
HOLD_OPP = make_id("006", "opp-hold")
ADH_ACCOUNT = make_id("001", "abudhabihospitality")
CRM_ONLY_ADH = next(
    c["email"]
    for c in SEED["contacts"]
    if c["account"] == "abudhabihospitality" and not c["in_erp"]
)
LINKED = sum(1 for a in SEED["accounts"] if a[SEED["external_id_field"]])
CONTACTS_LINKED = sum(1 for c in SEED["contacts"] if c["account"] != "prospect-desertpearl")
OPEN_LINKED = sum(
    1
    for o in SEED["opportunities"]
    if o["account"] != "prospect-desertpearl" and not o["stage"].startswith("Closed")
)


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


async def _no_sleep(_: float) -> None:
    return None


class Crm:
    def __init__(
        self, app: FastAPI, tenant_id: uuid.UUID, crm_id: uuid.UUID, org: FakeSalesforce
    ) -> None:
        self.app, self.tenant_id, self.crm_id, self.org = app, tenant_id, crm_id, org
        self.sm = app.state.sessionmaker

    def connector(self) -> SalesforceConnector:
        client = SalesforceClient(
            FAKE_DOMAIN,
            FAKE_CLIENT_ID,
            FAKE_CLIENT_SECRET,
            transport=self.org.transport(),
            tokens=TokenCache(),
            sleep=_no_sleep,
        )
        return SalesforceConnector(client, multi_currency=True, corporate_currency="AED")

    async def sync(self, **kwargs: Any) -> CrmSyncReport:
        sf = self.connector()
        try:
            return await run_crm_sync(self.sm, self.tenant_id, self.crm_id, sf, **kwargs)
        finally:
            await sf.aclose()

    async def holds(self, today: dt.date = AS_OF) -> HoldReport:
        return await evaluate_sales_holds(self.sm, self.tenant_id, today=today)

    async def count(self, sql: str, **params: object) -> int:
        async with tenant_transaction(self.sm, self.tenant_id) as s:
            return int((await s.execute(text(sql), params)).scalar_one())

    async def rows(self, sql: str, **params: object) -> list[Any]:
        async with tenant_transaction(self.sm, self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def customer(self, code: str) -> uuid.UUID:
        async with tenant_transaction(self.sm, self.tenant_id) as s:
            found: uuid.UUID = (
                await s.execute(text("SELECT id FROM customers WHERE code = :c"), {"c": code})
            ).scalar_one()
            return found

    def later(self, hours: int = 1) -> None:
        """The org's clock moves on: the next change gets a newer SystemModstamp."""
        at = dt.datetime.combine(AS_OF, dt.time(6, 0), tzinfo=dt.UTC) + dt.timedelta(hours=hours)
        self.org.clock = lambda: at


async def _tenant(
    app: FastAPI, *, crm_config: dict[str, Any] | None
) -> tuple[uuid.UUID, uuid.UUID | None]:
    """A tenant with the corpus ERP synced (customers carry their codes) and, unless
    `crm_config` is None, a Salesforce connection."""
    tid = uuid.uuid4()
    kms = kms_from_settings(app.state.settings)
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"crm-{tid.hex[:8]}"},
        )
        erp = await create_connection(
            s, kms, tenant_id=tid, kind=ConnectionKind.ODOO, display_name="Odoo",
            config={"url": "http://fake", "database": "x"}, secret="k",  # noqa: S106
        )  # fmt: skip
        crm = None
        if crm_config is not None:
            crm = await create_connection(
                s, kms, tenant_id=tid, kind=ConnectionKind.SALESFORCE, display_name="Salesforce",
                config=crm_config,
                secret=None if "url" in crm_config else FAKE_CLIENT_SECRET,
            )  # fmt: skip
    await run_erp_sync(app.state.sessionmaker, tid, erp.id, FakeErpConnector())
    return tid, None if crm is None else crm.id


REAL_CONFIG = {
    "domain": FAKE_DOMAIN,
    "client_id": FAKE_CLIENT_ID,
    "api_version": "v68.0",
    "multi_currency": True,
    "corporate_currency": "AED",
}


@pytest.fixture
async def crm() -> AsyncIterator[Crm]:
    async with running_app() as app:
        tid, cid = await _tenant(app, crm_config=REAL_CONFIG)
        assert cid is not None
        yield Crm(app, tid, cid, FakeSalesforce.from_seed(AS_OF, page_size=4))
        await drop_tenant(app, tid, TABLES)


# ================================================================== the sync
async def test_first_sync_then_nothing_changes(crm: Crm) -> None:
    first = await crm.sync()
    assert (first.accounts_linked, first.accounts_unlinked) == (LINKED, 1)  # the prospect
    assert first.contacts_written == CONTACTS_LINKED
    assert first.opportunities_written == OPEN_LINKED
    assert await crm.count("SELECT count(*) FROM customer_relationships") == LINKED
    assert await crm.count("SELECT count(*) FROM crm_contacts") == CONTACTS_LINKED
    assert await crm.count("SELECT count(*) FROM crm_opportunities") == OPEN_LINKED
    owner = await crm.rows(
        "SELECT r.owner_name, r.owner_email, r.rating FROM customer_relationships r"
        " JOIN customers c ON c.id = r.customer_id WHERE c.code = 'abudhabihospitality'"
    )
    assert [tuple(r) for r in owner] == [
        ("Rania Haddad", "rania.haddad@rimalcrest-distribution.example.com", "Hot")
    ]
    erp_events = await crm.count("SELECT count(*) FROM outbox")

    second = await crm.sync()
    assert second.changed == 0
    assert await crm.count("SELECT count(*) FROM outbox") == erp_events  # the sync sends none
    assert await crm.count("SELECT count(*) FROM audit_log WHERE action = 'crm.synced'") == 1
    assert {"accounts", "contacts", "opportunities"} <= set(second.cursor)


async def test_a_crash_on_page_2_is_finished_by_the_retry(crm: Crm) -> None:
    crm.org.fail_page = 2
    with pytest.raises(TransientConnectorError):
        await crm.sync(batch=4)
    committed = await crm.count("SELECT count(*) FROM customer_relationships")
    assert 0 < committed <= 4  # page 1 with its cursor; page 2 never arrived
    crm.org.fail_page = None
    await crm.sync(batch=4)
    assert await crm.count("SELECT count(*) FROM customer_relationships") == LINKED
    assert (
        await crm.count("SELECT count(DISTINCT crm_account_id) FROM customer_relationships")
        == LINKED
    )
    assert await crm.count("SELECT count(*) FROM crm_contacts") == CONTACTS_LINKED
    assert await crm.count("SELECT count(*) FROM crm_opportunities") == OPEN_LINKED


async def test_a_wrong_secret_marks_the_connection(crm: Crm) -> None:
    crm.org.client_secret = "rotated"  # noqa: S105
    with pytest.raises(PermanentConnectorError):
        await crm.sync()
    [row] = await crm.rows("SELECT status, last_error FROM connections WHERE id = :c", c=crm.crm_id)
    assert row.status == "error" and row.last_error == "salesforce token: HTTP 400 invalid_client"


async def test_a_spent_api_budget_stops_cleanly(crm: Crm) -> None:
    crm.org.api_used = 12_000
    report = await crm.sync()
    assert report.throttled
    [row] = await crm.rows("SELECT status FROM connections WHERE id = :c", c=crm.crm_id)
    assert row.status == "active"
    crm.org.api_used = 0
    assert (await crm.sync()).throttled is False


# ================================================================== the hold rule
async def test_the_demo_opens_exactly_one_hold(crm: Crm) -> None:
    await crm.sync()
    report = await crm.holds()
    assert (report.opened, report.currency_tasks_opened) == (1, 1)
    adh = await crm.customer("abudhabihospitality")
    [hold] = await crm.rows("SELECT * FROM sales_holds")
    assert (hold.customer_id, hold.status, hold.amount, hold.currency) == (
        adh, "active", Decimal("245000.00"), "AED",
    )  # fmt: skip
    assert hold.owner_name == "Rania Haddad" and hold.close_date == AS_OF + dt.timedelta(days=77)
    [event] = await crm.rows("SELECT * FROM outbox WHERE event_type LIKE 'sales_hold.%'")
    assert event.event_type == "sales_hold.opened" and event.aggregate_id == hold.id
    assert event.payload["amount"] == "245000.00"
    [task] = await crm.rows("SELECT * FROM ar_tasks WHERE details->>'reason' = 'sales_hold'")
    assert task.status == "open" and task.details["sales_hold_id"] == str(hold.id)
    assert "confirm with Rania Haddad" in task.title
    [currency] = await crm.rows(
        "SELECT * FROM ar_tasks WHERE details->>'reason' = 'check_deal_currency'"
    )
    assert currency.kind == "sales_hold" and "USD" in currency.title
    assert await crm.count("SELECT count(*) FROM audit_log WHERE action = 'sales_hold.opened'") == 1

    again = await crm.holds()  # idempotent
    assert (again.opened, again.kept, again.changed) == (0, 1, 0)
    assert await crm.count("SELECT count(*) FROM outbox WHERE event_type LIKE 'sales_hold.%'") == 1
    async with tenant_transaction(crm.sm, crm.tenant_id) as s:
        info = await is_on_sales_hold(s, crm.tenant_id, adh)
        assert info is not None and info.amount == Decimal("245000.00")
        assert await is_on_sales_hold(s, crm.tenant_id, await crm.customer("alnoormedical")) is None


async def _released(crm: Crm) -> Any:
    [hold] = await crm.rows("SELECT * FROM sales_holds ORDER BY opened_at LIMIT 1")
    return hold


async def test_a_won_deal_releases_its_hold(crm: Crm) -> None:
    await crm.sync()
    await crm.holds()
    crm.later()
    crm.org.update("Opportunity", HOLD_OPP, StageName="Closed Won")
    await crm.sync()
    assert (await crm.holds()).released == 1
    hold = await _released(crm)
    assert (hold.status, hold.release_reason, hold.released_by) == ("released", "deal_closed", None)
    [task] = await crm.rows("SELECT status FROM ar_tasks WHERE details->>'reason' = 'sales_hold'")
    assert task.status == "done"
    rows = await crm.rows(
        "SELECT event_type FROM outbox WHERE event_type LIKE 'sales_hold.%'"
        " ORDER BY occurred_at, id"
    )
    events = [r.event_type for r in rows]
    assert events == ["sales_hold.opened", "sales_hold.released"]


async def test_day_91_releases_and_the_window_is_inclusive(crm: Crm) -> None:
    await crm.sync()
    await crm.holds()
    assert (await crm.holds(AS_OF + dt.timedelta(days=77))).kept == 1  # the close day itself
    assert (await crm.holds(AS_OF + dt.timedelta(days=78))).released == 1
    assert (await _released(crm)).release_reason == "out_of_window"


async def test_a_deleted_deal_releases_its_hold(crm: Crm) -> None:
    await crm.sync()
    await crm.holds()
    crm.later()
    crm.org.delete("Opportunity", HOLD_OPP)  # the recycle bin: queryAll shows it
    await crm.sync()
    assert (await crm.holds()).released == 1
    assert (await _released(crm)).release_reason == "deal_deleted"


async def test_a_hard_delete_is_found_by_the_daily_check(crm: Crm) -> None:
    await crm.sync()
    await crm.holds()
    crm.org.delete("Opportunity", HOLD_OPP, hard=True)  # past the recycle bin
    assert (await crm.sync()).changed == 0  # incremental reads can't see it
    sf = crm.connector()
    try:
        assert await reconcile_open_opportunities(crm.sm, crm.tenant_id, crm.crm_id, sf) == 1
    finally:
        await sf.aclose()
    assert (await crm.holds()).released == 1
    assert (await _released(crm)).release_reason == "deal_deleted"


async def test_an_unlinked_account_releases_and_forgets(crm: Crm) -> None:
    await crm.sync()
    await crm.holds()
    crm.later()
    crm.org.update("Account", ADH_ACCOUNT, **{EXTERNAL_ID: None})
    report = await crm.sync()
    assert report.relationships_removed == 1
    adh = await crm.customer("abudhabihospitality")
    assert await crm.count("SELECT count(*) FROM crm_contacts WHERE customer_id = :c", c=adh) == 0
    assert (
        await crm.count(
            "SELECT count(*) FROM crm_opportunities"
            " WHERE crm_account_id = :a AND customer_id IS NULL",
            a=ADH_ACCOUNT,
        )
        == 2
    )
    assert (await crm.holds()).released == 1
    assert (await _released(crm)).release_reason == "unlinked"

    crm.later(2)  # linked again: the backfill brings its contacts and open deals back
    crm.org.update("Account", ADH_ACCOUNT, **{EXTERNAL_ID: "abudhabihospitality"})
    await crm.sync()
    assert await crm.count("SELECT count(*) FROM crm_contacts WHERE customer_id = :c", c=adh) == 4
    assert (await crm.holds()).opened == 1


async def test_a_higher_minimum_releases(crm: Crm) -> None:
    await crm.sync()
    await crm.holds()
    async with tenant_transaction(crm.sm, crm.tenant_id) as s:
        await s.execute(text("UPDATE tenants SET sales_hold_min_amount = 250000"))
    assert (await crm.holds()).released == 1
    assert (await _released(crm)).release_reason == "below_amount"


async def test_a_person_release_is_not_asked_again_until_the_deal_grows(crm: Crm) -> None:
    await crm.sync()
    await crm.holds()
    async with tenant_transaction(crm.sm, crm.tenant_id) as s:
        omar = (
            await s.execute(
                text(
                    "INSERT INTO users (tenant_id, email, display_name, role)"
                    " VALUES (:t, 'omar@example.ae', 'Omar', 'controller') RETURNING id"
                ),
                {"t": crm.tenant_id},
            )
        ).scalar_one()
        hold_id = (await s.execute(text("SELECT id FROM sales_holds"))).scalar_one()
        await release_sales_hold(
            s, tenant_id=crm.tenant_id, user_id=omar, hold_id=hold_id, comment="Rania: go ahead"
        )
    hold = await _released(crm)
    assert (hold.release_reason, hold.released_by, hold.comment) == (
        "by_person", omar, "Rania: go ahead",
    )  # fmt: skip
    again = await crm.holds()
    assert (again.opened, again.suppressed) == (0, 1)

    crm.later()
    crm.org.update("Opportunity", HOLD_OPP, Amount=300000.0)
    await crm.sync()
    assert (await crm.holds()).opened == 1  # a bigger deal than the person saw asks again


# ================================================================== the allowlist
async def test_a_crm_contact_never_reaches_the_sender_gate_or_the_send(crm: Crm) -> None:
    await crm.sync()
    adh = await crm.customer("abudhabihospitality")
    async with tenant_transaction(crm.sm, crm.tenant_id) as s:
        crm_contact = (
            await s.execute(select(CrmContact).where(CrmContact.email == CRM_ONLY_ADH))
        ).scalar_one()
        assert crm_contact.customer_id == adh
        assert (
            await s.execute(
                text("SELECT count(*) FROM contacts WHERE email = :e"), {"e": CRM_ONLY_ADH}
            )
        ).scalar_one() == 0
        # The sender gate: an action-class email from this address would wait for a person.
        assert await sender_is_known(s, CRM_ONLY_ADH) is False
        assert await sender_is_known(s, "hana.alblooshi@adhospitality.example.com") is True
        # The send: a message aimed at the CRM contact is blocked as not allowlisted.
        message = OutboundMessage(
            tenant_id=crm.tenant_id,
            to_contact_id=crm_contact.id,
            to_email=CRM_ONLY_ADH,
            dispute_id=uuid.uuid4(),
        )
        assert await blocked_reason(s, message) == "not_allowlisted"
        # The reply's recipient is chosen from `contacts` only.
        chosen, _ = await _recipient(s, Dispute(customer_id=adh, source_email_id=None))
        assert chosen is not None and chosen.email != CRM_ONLY_ADH


# ================================================================== CRM off
async def test_no_crm_means_no_schedule_and_no_hold() -> None:
    async with running_app() as app:
        tid, _ = await _tenant(app, crm_config=None)
        try:
            ids = [
                sid
                for sid, _ in await wanted_schedules(app.state.sessionmaker)
                if sid.startswith(str(tid))
            ]
            assert ids and not any(":crm-" in sid for sid in ids)  # the ERP sync is still there
            assert any(":erp-sync:" in sid for sid in ids)
            report = await evaluate_sales_holds(app.state.sessionmaker, tid, today=AS_OF)
            assert (report.opened, report.changed) == (0, 0)
        finally:
            await drop_tenant(app, tid, TABLES)


async def test_a_crm_connection_gets_its_two_schedules(crm: Crm) -> None:
    ids = {sid for sid, _ in await wanted_schedules(crm.sm) if sid.startswith(str(crm.tenant_id))}
    assert f"{crm.tenant_id}:sched:crm-sync:{crm.crm_id}" in ids
    assert f"{crm.tenant_id}:sched:crm-daily:{crm.crm_id}" in ids
    async with tenant_transaction(crm.sm, crm.tenant_id) as s:
        await s.execute(
            text("UPDATE connections SET status = 'disabled' WHERE id = :c"), {"c": crm.crm_id}
        )
    ids = {sid for sid, _ in await wanted_schedules(crm.sm) if sid.startswith(str(crm.tenant_id))}
    assert not any(":crm-" in sid for sid in ids)


async def test_another_tenant_sees_none_of_it(crm: Crm) -> None:
    await crm.sync()
    await crm.holds()
    other = uuid.uuid4()
    async with tenant_transaction(crm.sm, other) as s:
        for table in ("customer_relationships", "crm_contacts", "crm_opportunities", "sales_holds"):
            count = (await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()  # noqa: S608
            assert count == 0, table
        assert (
            await is_on_sales_hold(s, crm.tenant_id, await crm.customer("abudhabihospitality"))
            is None
        )


# ================================================================== the activities, the tools
async def test_the_activities_on_the_fake_corpus_org() -> None:
    async with running_app() as app:
        tid, cid = await _tenant(app, crm_config={"url": "fake://corpus"})
        assert cid is not None
        try:
            acts = CrmActivities(
                app.state.sessionmaker,
                kms_from_settings(app.state.settings),
                allow_fake=True,
                today=lambda: AS_OF,
            )
            env = ActivityEnvironment()
            summary = await env.run(acts.crm_sync, CrmSyncRef(str(tid), str(cid)))
            assert (summary.accounts_linked, summary.accounts_unlinked) == (LINKED, 1)
            holds = await env.run(acts.crm_evaluate_holds, TenantRef(str(tid)))
            assert (holds.opened, holds.currency_tasks) == (1, 1)
            assert await env.run(acts.crm_reconcile, CrmSyncRef(str(tid), str(cid))) == 0
            refused = CrmActivities(
                app.state.sessionmaker, kms_from_settings(app.state.settings), allow_fake=False
            )
            with pytest.raises(PermanentConnectorError):
                await env.run(refused.crm_sync, CrmSyncRef(str(tid), str(cid)))
        finally:
            await drop_tenant(app, tid, TABLES)


class _SingleCurrencyOrg(SalesforceConnector):
    """A single-currency org as the real one answers (4.0 live): no `DefaultCurrencyIsoCode`
    field exists, so the connector can't read the currency (INVALID_FIELD → None)."""

    async def detect_currency(self) -> tuple[bool, str | None]:
        return False, None


class _UsdOrg(SalesforceConnector):
    async def detect_currency(self) -> tuple[bool, str | None]:
        return False, "USD"


async def test_a_single_currency_org_takes_the_declared_currency() -> None:
    async with running_app() as app:
        tid, _ = await _tenant(app, crm_config=None)
        sm, kms = app.state.sessionmaker, kms_from_settings(app.state.settings)
        settings = app.state.settings.model_copy(
            update={
                "sf_client_id": FAKE_CLIENT_ID,
                "sf_client_secret": SecretStr(FAKE_CLIENT_SECRET),
            }
        )
        org = FakeSalesforce.from_seed(AS_OF, multi_currency=False)
        try:

            def client() -> SalesforceClient:
                return SalesforceClient(
                    FAKE_DOMAIN, FAKE_CLIENT_ID, FAKE_CLIENT_SECRET,
                    transport=org.transport(), tokens=TokenCache(),
                )  # fmt: skip

            async def stored(cid: uuid.UUID) -> dict[str, Any]:
                async with tenant_transaction(sm, tid) as s:
                    row = (
                        await s.execute(
                            text("SELECT config FROM connections WHERE id = :c"), {"c": cid}
                        )
                    ).one()
                    return dict(row.config)

            # Not declared: unknown, with the hint (every deal would become a currency task).
            cid, detail = await crm_tool.connect(
                sm, kms, settings, tid, FAKE_DOMAIN, connector=_SingleCurrencyOrg(client())
            )
            assert "one currency (unknown)" in detail and "CURRENCY=" in detail
            assert (await stored(cid))["corporate_currency"] is None

            # Declared: stored as AED, marked as declared (not read from the org).
            again, detail = await crm_tool.connect(
                sm, kms, settings, tid, FAKE_DOMAIN,
                connector=_SingleCurrencyOrg(client()), declared_currency=" aed ",
            )  # fmt: skip
            assert again == cid and "one currency (AED, declared)" in detail
            config = await stored(cid)
            assert (config["corporate_currency"], config["currency_source"]) == ("AED", "declared")

            # The org's own answer wins; a declaration that contradicts it is refused.
            with pytest.raises(crm_tool.CrmToolError, match="says its currency is USD"):
                await crm_tool.connect(
                    sm, kms, settings, tid, FAKE_DOMAIN,
                    connector=_UsdOrg(client()), declared_currency="AED",
                )  # fmt: skip
            with pytest.raises(crm_tool.CrmToolError, match="3-letter ISO code"):
                await crm_tool.connect(
                    sm, kms, settings, tid, FAKE_DOMAIN,
                    connector=_SingleCurrencyOrg(client()), declared_currency="dirham",
                )  # fmt: skip
            assert (await stored(cid))["corporate_currency"] == "AED"  # refusals stored nothing
        finally:
            await drop_tenant(app, tid, TABLES)


async def test_connect_stores_the_secret_sealed_and_disconnect_releases() -> None:
    async with running_app() as app:
        tid, _ = await _tenant(app, crm_config=None)
        sm, kms = app.state.sessionmaker, kms_from_settings(app.state.settings)
        settings = app.state.settings.model_copy(
            update={
                "sf_client_id": FAKE_CLIENT_ID,
                "sf_client_secret": SecretStr(FAKE_CLIENT_SECRET),
            }
        )
        org = FakeSalesforce.from_seed(AS_OF)
        try:

            def sf(**currency: Any) -> SalesforceConnector:
                client = SalesforceClient(
                    FAKE_DOMAIN, FAKE_CLIENT_ID, FAKE_CLIENT_SECRET,
                    transport=org.transport(), tokens=TokenCache(),
                )  # fmt: skip
                return SalesforceConnector(client, **currency)

            cid, detail = await crm_tool.connect(
                sm, kms, settings, tid, FAKE_DOMAIN, connector=sf()
            )
            assert "10 linked accounts" in detail and "multiple currencies" in detail
            again, _ = await crm_tool.connect(sm, kms, settings, tid, FAKE_DOMAIN, connector=sf())
            assert again == cid  # a reconnect updates the same row
            async with tenant_transaction(sm, tid) as s:
                row = (
                    await s.execute(text("SELECT * FROM connections WHERE id = :c"), {"c": cid})
                ).one()
                assert (
                    row.config["multi_currency"] is True
                    and row.config["corporate_currency"] == "AED"
                )
                assert FAKE_CLIENT_SECRET.encode() not in bytes(row.secret_ciphertext)
                assert FAKE_CLIENT_SECRET not in json.dumps(row.config)
                audit_text = json.dumps(
                    [
                        r.details
                        for r in (await s.execute(text("SELECT details FROM audit_log"))).all()
                    ]
                )
                assert FAKE_CLIENT_SECRET not in audit_text
                conn = (
                    await s.execute(select(Connection).where(Connection.id == cid))
                ).scalar_one()
                assert read_secret(kms, conn) == FAKE_CLIENT_SECRET

            org.client_secret = "rotated"  # noqa: S105  (a refused test call stores nothing new)
            with pytest.raises(crm_tool.CrmToolError):
                await crm_tool.connect(sm, kms, settings, tid, FAKE_DOMAIN, connector=sf())

            # A hold to release on disconnect (the fake corpus org, synced in-process).
            org.client_secret = FAKE_CLIENT_SECRET
            # Sync like production does: the connector carries the currency facts connect
            # stored (a bare connector knows no currency, so every deal would be a task).
            await run_crm_sync(sm, tid, cid, sf(multi_currency=True, corporate_currency="AED"))
            assert (await evaluate_sales_holds(sm, tid, today=AS_OF)).opened == 1
            assert await crm_tool.disconnect(sm, tid) == 1
            async with tenant_transaction(sm, tid) as s:
                c = (
                    await s.execute(text("SELECT * FROM connections WHERE id = :c"), {"c": cid})
                ).one()
                assert c.status == ConnectionStatus.DISABLED.value and c.secret_ciphertext is None
                hold = (await s.execute(text("SELECT * FROM sales_holds"))).one()
                assert (hold.status, hold.release_reason) == ("released", "crm_disconnected")
                open_tasks = (
                    await s.execute(
                        text(
                            "SELECT count(*) FROM ar_tasks"
                            " WHERE kind = 'sales_hold' AND status = 'open'"
                        )
                    )
                ).scalar_one()
                assert open_tasks == 0
        finally:
            await drop_tenant(app, tid, TABLES)
