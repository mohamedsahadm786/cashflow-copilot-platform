"""`make sf-seed` (phase 4.0) against the fake org, and the demo seed's cases under the rule.

The seed: plan only without `--yes` (no browser, no settings read); the PKCE code exchange;
an empty org gets the External ID field, field access, 11 accounts, 36 contacts and 15 deals;
a second run creates nothing; dates are moved by whole weeks to the UAE today.
The cases: through the real connector and the rule at the corpus date, exactly one hold
(Abu Dhabi Hospitality's AED 245,000 deal), one currency task, and the others none.
"""

from __future__ import annotations

import argparse
import datetime as dt
from typing import Any

import pytest

from cashflow.auth.oidc import pkce_challenge
from cashflow.connectors.mail.gmail import TokenCache
from cashflow.connectors.salesforce import seed as sf_seed
from cashflow.connectors.salesforce.client import SalesforceClient
from cashflow.connectors.salesforce.connector import SalesforceConnector
from cashflow.connectors.salesforce.fake import (
    FAKE_CLIENT_ID,
    FAKE_CLIENT_SECRET,
    FAKE_DOMAIN,
    FakeSalesforce,
)
from cashflow.crm.holds import DealFacts, HoldSettings, Verdict, judge

AS_OF = dt.date(2026, 11, 10)


async def test_without_yes_only_the_plan_is_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def never(*_: object, **__: object) -> None:
        raise AssertionError("must not log in or read settings without --yes")

    monkeypatch.setattr(sf_seed, "login", never)
    monkeypatch.setattr(sf_seed, "load_settings", never)
    code = await sf_seed._main(argparse.Namespace(domain="acme.my.salesforce.com", yes=False))
    out = capsys.readouterr().out
    assert code == 0
    assert "Nothing written" in out and "hold" in out and "opportunities  15" in out


def test_the_plan_moves_dates_by_whole_weeks() -> None:
    p = sf_seed.plan(dt.date(2026, 12, 1))
    assert p.shift_days == 21
    hold = next(o for o in p.seed["opportunities"] if o["case"] == "hold")
    assert p.close_date(hold) == dt.date(2027, 2, 16)  # 2027-01-26 + 3 weeks


async def test_the_pkce_code_exchange() -> None:
    org = FakeSalesforce()
    verifier = "v" * 43
    code = org.issue_code(pkce_challenge(verifier), sf_seed.REDIRECT_URI)
    instance, token = await sf_seed.exchange(
        FAKE_DOMAIN, FAKE_CLIENT_ID, None, code, verifier, transport=org.transport()
    )
    assert instance == f"https://{FAKE_DOMAIN}" and token in org.tokens
    with pytest.raises(sf_seed.SeedError):  # a code is used once
        await sf_seed.exchange(
            FAKE_DOMAIN, FAKE_CLIENT_ID, None, code, verifier, transport=org.transport()
        )


async def test_an_empty_org_is_seeded_once() -> None:
    org = FakeSalesforce(multi_currency=True)
    org.field_exists = False
    org.tokens.add("admin-token")
    api = sf_seed.AdminApi(f"https://{FAKE_DOMAIN}", "admin-token", transport=org.transport())
    p = sf_seed.plan(AS_OF)
    first = await sf_seed.run_seed(api, p)
    assert first.field_created and first.field_access == [
        "System Administrator",
        "Cashflow_CRM_Read",
    ]
    assert first.created == {"Account": 11, "Contact": 36, "Opportunity": 15}
    assert first.warnings == []
    second = await sf_seed.run_seed(api, p)
    assert not second.field_created
    assert second.created == {"Account": 0, "Contact": 0, "Opportunity": 0}
    assert second.updated == {"Account": 11, "Contact": 36, "Opportunity": 15}
    await api.aclose()
    # What the sync's integration user then reads: 10 linked accounts.
    c = SalesforceClient(
        FAKE_DOMAIN,
        FAKE_CLIENT_ID,
        FAKE_CLIENT_SECRET,
        transport=org.transport(),
        tokens=TokenCache(),
    )
    assert "10 linked accounts" in (await SalesforceConnector(c).check()).detail


async def test_a_single_currency_org_is_warned_about() -> None:
    org = FakeSalesforce(multi_currency=False, corporate_currency="USD")
    org.tokens.add("t")
    api = sf_seed.AdminApi(f"https://{FAKE_DOMAIN}", "t", transport=org.transport())
    report = await sf_seed.run_seed(api, sf_seed.plan(AS_OF))
    assert any("not AED" in w for w in report.warnings)
    assert any("not_aed case can't be shown" in w for w in report.warnings)


@pytest.mark.parametrize("organization", [None, {"DefaultCurrencyIsoCode": None}])
async def test_a_single_currency_org_whose_currency_the_api_hides_is_told_to_declare_it(
    organization: dict[str, Any] | None,
) -> None:
    """Demo 4 finding 7: not "unknown, not AED" but what to do."""
    org = FakeSalesforce(multi_currency=False)
    if organization is None:
        org.records["Organization"].clear()  # the query answers no row
    else:
        org.records["Organization"]["00D000000000001AAA"].update(organization)
    org.tokens.add("t")
    api = sf_seed.AdminApi(f"https://{FAKE_DOMAIN}", "t", transport=org.transport())
    report = await sf_seed.run_seed(api, sf_seed.plan(AS_OF))
    assert report.currency is None
    assert any(
        w.startswith("this org has one currency and the API can't report it: connect with"
                     " CURRENCY=AED") for w in report.warnings
    )  # fmt: skip
    assert not any("not AED" in w for w in report.warnings)


def test_soql_text_quotes() -> None:
    assert sf_seed.soql_text("O'Brien \\ x") == "'O\\'Brien \\\\ x'"


async def test_the_demo_cases_under_the_rule() -> None:
    org = FakeSalesforce.from_seed(AS_OF)
    c = SalesforceClient(
        FAKE_DOMAIN,
        FAKE_CLIENT_ID,
        FAKE_CLIENT_SECRET,
        transport=org.transport(),
        tokens=TokenCache(),
    )
    sf = SalesforceConnector(c, multi_currency=True)
    linked = {a.crm_id for a in [a async for a in sf.fetch_accounts(None)] if a.customer_code}
    verdicts: dict[Verdict, list[str]] = {v: [] for v in Verdict}
    for o in [o async for o in sf.fetch_opportunities(None)]:
        facts = DealFacts(
            o.amount, o.currency, o.close_date, o.is_closed, o.account_crm_id in linked
        )
        verdicts[judge(facts, HoldSettings(), AS_OF)[0]].append(o.name)
    assert verdicts[Verdict.HOLD] == ["Grand Corniche hotel refit: bulk supply"]
    assert verdicts[Verdict.CURRENCY_TASK] == ["JAFZA warehouse racking (USD contract)"]
    assert len(verdicts[Verdict.NONE]) == 9
