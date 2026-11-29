"""The Salesforce client and connector (phase 4.0) against the in-process fake org.

Client: the client credentials token (cached, never in a message), a bad secret, an expired
token (one fresh token, once), retries on 429 / 5xx only (with the sleep injected), paging by
`nextRecordsUrl`, `Sforce-Limit-Info` and the 80 % budget stop, error codes without bodies.
Connector: the seed's mapping (linked / unlinked, owners, currencies), first sync = open deals
of linked accounts, incremental = changed and deleted rows, the SOQL guards.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.connectors.mail.gmail import TokenCache
from cashflow.connectors.salesforce.client import (
    ApiBudgetLow,
    SalesforceApiError,
    SalesforceClient,
    clean_domain,
    limit_usage,
)
from cashflow.connectors.salesforce.connector import (
    SalesforceConnector,
    soql_datetime,
    soql_ids,
)
from cashflow.connectors.salesforce.fake import (
    FAKE_CLIENT_ID,
    FAKE_CLIENT_SECRET,
    FAKE_DOMAIN,
    FakeSalesforce,
)

AS_OF = dt.date(2026, 11, 10)


class Sleeps:
    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def client(
    org: FakeSalesforce, *, secret: str = FAKE_CLIENT_SECRET, sleep: Sleeps | None = None
) -> SalesforceClient:
    return SalesforceClient(
        FAKE_DOMAIN,
        FAKE_CLIENT_ID,
        secret,
        transport=org.transport(),
        tokens=TokenCache(),
        sleep=sleep or Sleeps(),
    )


def seeded(**kwargs: object) -> FakeSalesforce:
    return FakeSalesforce.from_seed(AS_OF, **kwargs)  # type: ignore[arg-type]


# ================================================================== the client
async def test_one_token_serves_many_calls_and_is_never_in_a_message() -> None:
    org = seeded()
    c = client(org)
    assert await c.count("SELECT COUNT() FROM Account") == 11
    assert await c.count("SELECT COUNT() FROM Contact") == 36
    assert org.requests.count("POST /services/oauth2/token") == 1
    token = next(iter(org.tokens))
    org.fail_next = [400]
    with pytest.raises(SalesforceApiError) as err:
        await c.count("SELECT COUNT() FROM Account")
    assert token not in str(err.value) and FAKE_CLIENT_SECRET not in str(err.value)
    await c.aclose()


async def test_a_wrong_secret_is_permanent() -> None:
    c = client(seeded(), secret="wrong-secret")  # noqa: S106
    with pytest.raises(PermanentConnectorError) as err:
        await c.count("SELECT COUNT() FROM Account")
    assert str(err.value) == "salesforce token: HTTP 400 invalid_client"
    assert "wrong-secret" not in str(err.value)


async def test_an_expired_token_is_replaced_once() -> None:
    org = seeded()
    c = client(org)
    await c.count("SELECT COUNT() FROM Account")
    org.expire_tokens()
    assert await c.count("SELECT COUNT() FROM Account") == 11
    assert org.requests.count("POST /services/oauth2/token") == 2


async def test_429_and_5xx_are_retried_then_transient() -> None:
    org, sleeps = seeded(), Sleeps()
    c = client(org, sleep=sleeps)
    org.fail_next = [429, 503]
    assert await c.count("SELECT COUNT() FROM Account") == 11
    assert sleeps.waits == [0.5, 1.0]
    org.fail_next = [500, 500, 500]
    with pytest.raises(TransientConnectorError) as err:
        await c.count("SELECT COUNT() FROM Account")
    assert "HTTP 500" in str(err.value) and not isinstance(err.value, PermanentConnectorError)


async def test_other_4xx_are_permanent_with_the_error_code_only() -> None:
    org = seeded(multi_currency=False)
    with pytest.raises(SalesforceApiError) as err:
        await client(org).count("SELECT COUNT() FROM Opportunity WHERE CurrencyIsoCode != null")
    assert err.value.error_code == "INVALID_FIELD"
    assert str(err.value) == "salesforce query: HTTP 400 INVALID_FIELD"  # never the message


async def test_pages_follow_next_records_url() -> None:
    org = seeded(page_size=4)
    c = client(org)
    pages = [p async for p in c.query_pages("SELECT Id FROM Contact ORDER BY SystemModstamp, Id")]
    assert [len(p) for p in pages] == [4] * 9  # 36 contacts
    assert len({r["Id"] for p in pages for r in p}) == 36


async def test_the_budget_stops_the_next_call_at_80_percent() -> None:
    org = seeded()
    org.api_used = 11_999  # the fake counts this call too: 12,000 / 15,000 = 80 %
    c = client(org)
    await c.count("SELECT COUNT() FROM Account")
    assert c.usage is not None and c.usage.used == 12_000
    with pytest.raises(ApiBudgetLow):
        await c.count("SELECT COUNT() FROM Account")
    assert org.api_used == 12_000  # refused before it was sent


def test_limit_header() -> None:
    usage = limit_usage("api-usage=25/15000")
    assert usage is not None and (usage.used, usage.limit) == (25, 15000)
    assert limit_usage("per-app-api-usage=1/10(appName=x)") is None
    both = limit_usage("api-usage=18/15000, per-app-api-usage=17/250(appName=x)")
    assert both is not None and (both.used, both.limit) == (18, 15000)
    assert limit_usage(None) is None


@pytest.mark.parametrize(
    ("given", "clean"),
    [
        ("acme.my.salesforce.com", "acme.my.salesforce.com"),
        ("https://Acme-Dev-Ed.develop.my.salesforce.com/", "acme-dev-ed.develop.my.salesforce.com"),
        ("acme--uat.sandbox.my.salesforce.com", "acme--uat.sandbox.my.salesforce.com"),
    ],
)
def test_domains(given: str, clean: str) -> None:
    assert clean_domain(given) == clean


@pytest.mark.parametrize(
    "bad",
    [
        "login.salesforce.com",
        "evil.com",
        "acme.my.salesforce.com.evil.com",
        "a b.my.salesforce.com",
    ],
)
def test_bad_domains(bad: str) -> None:
    with pytest.raises(PermanentConnectorError):
        clean_domain(bad)


def test_soql_literals() -> None:
    at = dt.datetime(2026, 11, 10, 12, 30, 5, 123456, tzinfo=dt.timezone(dt.timedelta(hours=4)))
    assert soql_datetime(at) == "2026-11-10T08:30:05.123Z"
    assert soql_ids(["001000000000001AAA"]) == "('001000000000001AAA')"
    with pytest.raises(PermanentConnectorError):
        soql_ids(["001' OR Name != '"])  # nothing breaks out of the quotes


# ================================================================== the connector
async def test_accounts_map_with_their_link_and_owner() -> None:
    sf = SalesforceConnector(client(seeded()), multi_currency=True)
    accounts = [a async for a in sf.fetch_accounts(None)]
    assert len(accounts) == 11
    linked = {a.customer_code for a in accounts if a.customer_code}
    assert len(linked) == 10
    prospect = next(a for a in accounts if a.customer_code is None)
    assert prospect.name == "Desert Pearl Events LLC" and prospect.account_type == "Prospect"
    adh = next(a for a in accounts if a.customer_code == "abudhabihospitality")
    assert (adh.owner_name, adh.owner_email, adh.rating) == (
        "Rania Haddad",
        "rania.haddad@rimalcrest-distribution.example.com",
        "Hot",
    )
    assert adh.updated_at.tzinfo is dt.UTC


async def test_the_first_sync_reads_open_deals_of_linked_accounts_only() -> None:
    sf = SalesforceConnector(client(seeded()), multi_currency=True)
    deals = [o async for o in sf.fetch_opportunities(None)]
    assert len(deals) == 11  # 15 - 3 closed - the prospect's
    assert not any(o.is_closed for o in deals)
    usd = next(o for o in deals if o.currency == "USD")
    assert usd.amount == Decimal("60000.00")
    contacts = [c async for c in sf.fetch_contacts(None)]
    assert len(contacts) == 35  # not the prospect's
    assert all(c.email == (c.email or "").lower() for c in contacts)


async def test_a_single_currency_org_uses_its_currency() -> None:
    org = seeded(multi_currency=False)
    sf = SalesforceConnector(client(org))
    assert await sf.detect_currency() == (False, "AED")
    sf = SalesforceConnector(client(org), multi_currency=False, corporate_currency="AED")
    assert {o.currency async for o in sf.fetch_opportunities(None)} == {"AED"}


async def test_incremental_reads_see_changes_and_deletions() -> None:
    org = seeded()
    later = dt.datetime(2026, 11, 11, 9, 0, tzinfo=dt.UTC)
    org.clock = lambda: later
    sf = SalesforceConnector(client(org), multi_currency=True)
    deals = {o.name: o.crm_id async for o in sf.fetch_opportunities(None)}
    org.update(
        "Opportunity", deals["Grand Corniche hotel refit: bulk supply"], StageName="Closed Won"
    )
    org.delete("Opportunity", deals["Banquet linen replacement"])
    changed = [o async for o in sf.fetch_opportunities(later)]
    assert {(o.name, o.is_won, o.deleted) for o in changed} == {
        ("Grand Corniche hotel refit: bulk supply", True, False),
        ("Banquet linen replacement", False, True),
    }
    assert len(await sf.open_opportunity_ids()) == 9


async def test_backfill_reads_every_open_deal_of_given_accounts() -> None:
    sf = SalesforceConnector(client(seeded()), multi_currency=True)
    accounts = [a async for a in sf.fetch_accounts(None)]
    adh = next(a.crm_id for a in accounts if a.customer_code == "abudhabihospitality")
    names = {o.name async for o in sf.fetch_opportunities(None, [adh])}
    assert names == {"Grand Corniche hotel refit: bulk supply", "Banquet linen replacement"}


async def test_check_names_the_version_and_the_usage() -> None:
    check = await SalesforceConnector(client(seeded())).check()
    assert check.ok and check.detail.startswith("Salesforce v68.0, 10 linked accounts, API usage")


async def test_a_missing_external_id_field_is_permanent() -> None:
    org = seeded()
    org.field_exists = False
    with pytest.raises(SalesforceApiError) as err:
        await SalesforceConnector(client(org)).check()
    assert err.value.error_code == "INVALID_FIELD"
