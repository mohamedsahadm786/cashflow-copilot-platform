"""The sender gate's rule without a database (phase 3.8; the database half, under RLS, is
`tests/integration/test_mailbox.py`): which classes are gated, and what counts as the same
address."""

from __future__ import annotations

import pytest

from cashflow.mail import sender


@pytest.mark.parametrize(
    ("classification", "gated"),
    [
        ("dispute", True),
        ("remittance", True),
        ("promise_to_pay", True),
        ("query", False),  # no action starts: a person answers it
        ("other", False),
        ("spam", False),
        (None, False),
    ],
)
def test_only_the_three_action_classes_are_gated(classification: str | None, gated: bool) -> None:
    assert sender.needs_no_gate(classification) is not gated


def test_an_address_is_compared_trimmed_and_in_lower_case() -> None:
    assert sender.normalise_address(" Priya.Nair@TechMart-UAE.example.com ") == (
        "priya.nair@techmart-uae.example.com"
    )
    assert sender.normalise_address(None) == ""


def test_a_look_alike_domain_is_a_different_address() -> None:
    real = sender.normalise_address("priya.nair@techmart-uae.example.com")
    for fake in (
        "priya.nair@techmart-uae-payments.example.net",
        "priya.nair@techrnart-uae.example.com",
        "priya.nair@techmart-uae.example.com.evil.example",
    ):
        assert sender.normalise_address(fake) != real
