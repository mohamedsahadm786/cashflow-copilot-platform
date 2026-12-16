"""The EKS seed Job's entry point (6.6 amendment): what it needs before touching anything, and
when Salesforce counts as configured. The steps themselves are the tested building blocks
(demo_seed, seed, crm_tool, schedules)."""

from __future__ import annotations

import pytest

from cashflow.demo import cloud_seed


def test_a_missing_secret_stops_the_job_before_anything(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key in cloud_seed.REQUIRED:
        monkeypatch.setenv(key, "x")
    monkeypatch.delenv("ODOO_API_KEY")
    assert cloud_seed.main() == 2
    assert "ODOO_API_KEY" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (
            {"SF_CLIENT_ID": "id", "SF_CLIENT_SECRET": "s", "SF_DOMAIN": "x.my.salesforce.com"},
            ("x.my.salesforce.com", "AED"),
        ),
        ({"SF_CLIENT_ID": "id", "SF_CLIENT_SECRET": "s"}, None),
        ({"SF_CLIENT_ID": "id", "SF_CLIENT_SECRET": " ", "SF_DOMAIN": "x.my.salesforce.com"}, None),
        ({}, None),
    ],
)
def test_salesforce_only_with_a_complete_login(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, str], expected: tuple[str, str] | None
) -> None:
    for key in cloud_seed.SALESFORCE:
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CRM_CURRENCY", "AED")
    assert cloud_seed.salesforce_login() == expected
