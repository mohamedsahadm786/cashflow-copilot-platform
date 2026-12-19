"""P1-08 (19 Dec 2026 live test): pasted tokens and keys are trimmed before validation.

The platform setup token copied from the AWS console carried a hidden trailing space and was
refused. These use the real request models of the routes.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cashflow.api.connections import OdooBody, SalesforceBody
from cashflow.api.invites import TokenBody as InviteToken
from cashflow.api.password_reset import TokenBody as ResetToken
from cashflow.api.platform import SetupBody

TOKEN = "LDFT5F_abcdefghijklmnopqrstuvwxyzOYStDT-TORY"  # noqa: S105 (a fake test token)
PASTE_TAIL = " \t\n"  # what a copy from a console table can drag along


def test_the_setup_token_from_the_console_with_a_trailing_space_is_accepted() -> None:
    body = SetupBody.model_validate(
        {"token": TOKEN + PASTE_TAIL, "email": "a@b.co", "display_name": "S", "password": "p"}
    )
    assert body.token.get_secret_value() == TOKEN


def test_connection_fields_are_trimmed_but_still_validated() -> None:
    odoo = OdooBody.model_validate(
        {
            "url": " https://erp.example.com ",
            "database": " rimalcrest" + PASTE_TAIL,
            "api_key": "  xxxxxxxxxxxx" + PASTE_TAIL,
        }
    )
    assert odoo.url == "https://erp.example.com"
    assert odoo.database == "rimalcrest"
    assert odoo.api_key.get_secret_value() == "xxxxxxxxxxxx"
    sf = SalesforceBody.model_validate(
        {
            "domain": " org.my.salesforce.com ",
            "client_id": " 3MVG9abcdefg ",
            "client_secret": "\tsecret12345" + PASTE_TAIL,
        }
    )
    assert (sf.domain, sf.client_id, sf.client_secret.get_secret_value()) == (
        "org.my.salesforce.com",
        "3MVG9abcdefg",
        "secret12345",
    )


@pytest.mark.parametrize("model", [InviteToken, ResetToken])
def test_invite_and_reset_tokens_are_trimmed(model: type[InviteToken] | type[ResetToken]) -> None:
    assert model.model_validate({"token": f"  {TOKEN}{PASTE_TAIL}"}).token == TOKEN


def test_whitespace_only_is_still_refused() -> None:
    with pytest.raises(ValidationError):
        OdooBody.model_validate(
            {"url": "https://erp.example.com", "database": "db", "api_key": " " * 12}
        )
    with pytest.raises(ValidationError):
        InviteToken.model_validate({"token": " " * 30})
