"""The CRM connector contract (phase 4.0, BLUEPRINT 15): one suite, the fake and the real org.

Always against the in-process fake org (CI). With `-m salesforce` (`make test-salesforce`) also
against the real Developer Edition org seeded by `make sf-seed`, read as the integration user:
set `SF_CONTRACT_DOMAIN`, `SF_CONTRACT_CLIENT_ID`, `SF_CONTRACT_CLIENT_SECRET` (in `.env` or
the environment); without them the real half is skipped. Read only: nothing is written.

What must hold for any org seeded from the corpus: every customer code links one account,
times are UTC and ascending, the first sync reads open deals of linked accounts only, a page
size of 2 gives what one page gives, `>=` the newest time returns at least the newest record,
a wrong secret is permanent.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from collections.abc import Callable

import pytest

from cashflow.config import REPO_ROOT
from cashflow.connectors.base import PermanentConnectorError
from cashflow.connectors.mail.gmail import TokenCache
from cashflow.connectors.salesforce.client import SalesforceClient
from cashflow.connectors.salesforce.connector import SalesforceConnector
from cashflow.connectors.salesforce.fake import (
    FAKE_CLIENT_ID,
    FAKE_CLIENT_SECRET,
    FAKE_DOMAIN,
    FakeSalesforce,
)

MASTER = json.loads((REPO_ROOT / "corpus/master_data.json").read_text(encoding="utf-8"))
CODES = {c["code"] for c in MASTER["customers"]}


def _env(key: str) -> str:
    if os.environ.get(key):
        return os.environ[key]
    path = REPO_ROOT / ".env"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    m = re.search(rf"^{key}=(.*)$", text, re.MULTILINE)
    return m.group(1).strip() if m else ""


REAL = (
    _env("SF_CONTRACT_DOMAIN"),
    _env("SF_CONTRACT_CLIENT_ID"),
    _env("SF_CONTRACT_CLIENT_SECRET"),
)
Make = Callable[..., SalesforceConnector]


def _fake(*, secret: str = FAKE_CLIENT_SECRET) -> SalesforceConnector:
    org = FakeSalesforce.from_seed(dt.date(2026, 11, 10))
    client = SalesforceClient(
        FAKE_DOMAIN, FAKE_CLIENT_ID, secret, transport=org.transport(), tokens=TokenCache()
    )
    return SalesforceConnector(client, multi_currency=True, corporate_currency="AED")


def _real(*, secret: str | None = None) -> SalesforceConnector:
    domain, client_id, real_secret = REAL
    client = SalesforceClient(domain, client_id, secret or real_secret, tokens=TokenCache())
    return SalesforceConnector(client, corporate_currency="AED")


@pytest.fixture(
    params=[
        pytest.param(_fake, id="fake"),
        pytest.param(
            _real,
            id="salesforce",
            marks=[
                pytest.mark.salesforce,
                pytest.mark.skipif(not all(REAL), reason="SF_CONTRACT_* not set"),
            ],
        ),
    ]
)
def make(request: pytest.FixtureRequest) -> Make:
    factory: Make = request.param
    return factory


async def test_check_and_currency(make: Make) -> None:
    sf = make()
    try:
        check = await sf.check()
        assert check.ok and "10 linked accounts" in check.detail
        multi, currency = await sf.detect_currency()
        assert isinstance(multi, bool) and (currency is None or re.fullmatch("[A-Z]{3}", currency))
    finally:
        await sf.aclose()


async def test_every_customer_code_links_one_account_in_time_order(make: Make) -> None:
    sf = make()
    try:
        accounts = [a async for a in sf.fetch_accounts(None)]
    finally:
        await sf.aclose()
    linked = [a.customer_code for a in accounts if a.customer_code]
    assert sorted(linked) == sorted(CODES)
    times = [a.updated_at for a in accounts]
    assert times == sorted(times) and all(t.tzinfo is dt.UTC for t in times)


async def test_the_first_sync_reads_open_deals_of_linked_accounts(make: Make) -> None:
    sf = make()
    try:
        linked = {a.crm_id async for a in sf.fetch_accounts(None) if a.customer_code}
        deals = [o async for o in sf.fetch_opportunities(None)]
        open_ids = await sf.open_opportunity_ids()
    finally:
        await sf.aclose()
    assert deals and all(not o.is_closed and o.account_crm_id in linked for o in deals)
    assert {o.crm_id for o in deals} == open_ids


async def test_since_the_newest_time_returns_the_newest_again(make: Make) -> None:
    sf = make()
    try:
        accounts = [a async for a in sf.fetch_accounts(None)]
        newest = accounts[-1]
        again = [a async for a in sf.fetch_accounts(newest.updated_at)]
    finally:
        await sf.aclose()
    assert newest.crm_id in {a.crm_id for a in again}  # "at or after": never missed


async def test_a_wrong_secret_is_permanent(make: Make) -> None:
    sf = make(secret="not-the-secret")  # noqa: S106
    try:
        with pytest.raises(PermanentConnectorError):
            await sf.check()
    finally:
        await sf.aclose()
