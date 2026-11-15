"""Envelope encryption of connection secrets: what opens, and everything that must not."""

from __future__ import annotations

import base64
import dataclasses
import uuid

import pytest

from cashflow.security.envelope import (
    DecryptionError,
    LocalKms,
    context_for,
    kms_from_settings,
    open_sealed,
    seal,
)
from tests.conftest import make_settings

KMS = LocalKms(bytes(range(32)))
TENANT = uuid.uuid4()
CTX = context_for(TENANT, "odoo")
SECRET = "plain-text-to-seal"  # noqa: S105  (obviously fake; a random-looking one trips gitleaks)


def test_round_trip_and_no_plain_text_stored() -> None:
    sealed = seal(KMS, SECRET, CTX)
    assert open_sealed(KMS, sealed, CTX) == SECRET
    assert SECRET.encode() not in sealed.ciphertext + sealed.wrapped_data_key
    assert sealed.kms_key_id == KMS.key_id and "0001" not in sealed.kms_key_id


def test_every_seal_is_different() -> None:
    a, b = seal(KMS, SECRET, CTX), seal(KMS, SECRET, CTX)
    assert a.ciphertext != b.ciphertext  # fresh data key and nonce each time
    assert a.wrapped_data_key != b.wrapped_data_key


def test_copied_into_another_tenant_it_does_not_open() -> None:
    sealed = seal(KMS, SECRET, CTX)
    with pytest.raises(DecryptionError):
        open_sealed(KMS, sealed, context_for(uuid.uuid4(), "odoo"))
    with pytest.raises(DecryptionError):
        open_sealed(KMS, sealed, context_for(TENANT, "salesforce"))


@pytest.mark.parametrize("part", ["ciphertext", "wrapped_data_key"])
def test_one_changed_byte_is_refused(part: str) -> None:
    sealed = seal(KMS, SECRET, CTX)
    blob = bytearray(getattr(sealed, part))
    blob[-1] ^= 1
    broken = (
        dataclasses.replace(sealed, ciphertext=bytes(blob))
        if part == "ciphertext"
        else dataclasses.replace(sealed, wrapped_data_key=bytes(blob))
    )
    with pytest.raises(DecryptionError):
        open_sealed(KMS, broken, CTX)


def test_another_master_key_cannot_open() -> None:
    sealed = seal(KMS, SECRET, CTX)
    with pytest.raises(DecryptionError):
        open_sealed(LocalKms(bytes(32)), sealed, CTX)


def test_kms_from_settings() -> None:
    kms = kms_from_settings(make_settings())
    assert isinstance(kms, LocalKms)
    with pytest.raises(ValueError, match="32 bytes"):
        LocalKms(base64.b64decode("c2hvcnQ="))
