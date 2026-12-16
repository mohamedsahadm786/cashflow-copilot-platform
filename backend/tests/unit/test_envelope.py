"""Envelope encryption of connection secrets: what opens, and everything that must not."""

from __future__ import annotations

import base64
import dataclasses
import os
import uuid
from typing import Any

import pytest
from botocore.stub import ANY, Stubber

from cashflow.security.envelope import (
    AwsKms,
    DecryptionError,
    LocalKms,
    _kms_context,
    context_for,
    kms_from_settings,
    kms_region,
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


# ------------------------------------------------------------------ AWS KMS (6.6, ADR-042)
KEY_ARN = "arn:aws:kms:eu-north-1:000000000000:key/00000000-0000-4000-8000-000000000001"


def _stubbed_kms() -> tuple[Any, Stubber]:
    import boto3

    # Dummy credentials: the Stubber answers every call; nothing leaves the process.
    client = boto3.client(
        "kms",
        region_name="eu-north-1",
        aws_access_key_id="x",
        aws_secret_access_key="y",  # noqa: S106
    )
    return client, Stubber(client)


def test_aws_kms_wraps_and_unwraps_with_the_encryption_context() -> None:
    client, stub = _stubbed_kms()
    context = {"cashflow": CTX.decode()}
    stub.add_response(
        "encrypt",
        {"CiphertextBlob": b"wrapped-by-kms", "KeyId": KEY_ARN},
        {"KeyId": KEY_ARN, "Plaintext": ANY, "EncryptionContext": context},
    )
    with stub:
        kms = AwsKms(KEY_ARN, client)
        sealed = seal(kms, SECRET, CTX)
    assert sealed.kms_key_id == KEY_ARN
    assert sealed.wrapped_data_key == b"wrapped-by-kms"
    stub.assert_no_pending_responses()

    # Unwrap: the data key comes back from KMS (the plaintext sealed above is AES-GCM under
    # a key we only know through the stub, so check the call shape with a fresh seal).
    data_key = bytes(range(32))
    client2, stub2 = _stubbed_kms()
    stub2.add_response(
        "decrypt",
        {"Plaintext": data_key, "KeyId": KEY_ARN},
        {"CiphertextBlob": b"wrapped", "KeyId": KEY_ARN, "EncryptionContext": context},
    )
    with stub2:
        assert AwsKms(KEY_ARN, client2).unwrap(b"wrapped", CTX) == data_key
    stub2.assert_no_pending_responses()


class _FakeKmsClient:
    """KMS's contract in memory: Decrypt returns the plaintext only for the same key and the
    same encryption context Encrypt was given (else InvalidCiphertextException, as KMS)."""

    def __init__(self) -> None:
        self.blobs: dict[bytes, tuple[str, dict[str, str], bytes]] = {}

    def encrypt(self, **kw: Any) -> dict[str, Any]:
        blob = os.urandom(16)
        self.blobs[blob] = (kw["KeyId"], kw["EncryptionContext"], kw["Plaintext"])
        return {"CiphertextBlob": blob, "KeyId": kw["KeyId"]}

    def decrypt(self, **kw: Any) -> dict[str, Any]:
        from botocore.exceptions import ClientError

        key, context, plain = self.blobs.get(kw["CiphertextBlob"], ("", {}, b""))
        if key != kw["KeyId"] or context != kw["EncryptionContext"]:
            error = {"Error": {"Code": "InvalidCiphertextException", "Message": ""}}
            raise ClientError(error, "Decrypt")  # type: ignore[arg-type]
        return {"Plaintext": plain, "KeyId": key}


def test_aws_kms_round_trip_and_wrong_context_through_seal_and_open() -> None:
    kms = AwsKms(KEY_ARN, _FakeKmsClient())
    sealed = seal(kms, SECRET, CTX)
    assert open_sealed(kms, sealed, CTX) == SECRET
    # The wrapped key copied into another tenant's row: KMS refuses the other context.
    with pytest.raises(DecryptionError):
        open_sealed(kms, sealed, context_for(uuid.uuid4(), "odoo"))


@pytest.mark.parametrize(
    "code", ["InvalidCiphertextException", "AccessDeniedException", "IncorrectKeyException"]
)
def test_aws_kms_refusals_are_decryption_errors(code: str) -> None:
    """A wrong context (KMS: InvalidCiphertextException), a key we may not use, another key."""
    client, stub = _stubbed_kms()
    stub.add_client_error("decrypt", service_error_code=code, http_status_code=400)
    with stub, pytest.raises(DecryptionError):
        AwsKms(KEY_ARN, client).unwrap(b"wrapped", context_for(uuid.uuid4(), "odoo"))


def test_aws_kms_outages_stay_retryable() -> None:
    from botocore.exceptions import ClientError

    client, stub = _stubbed_kms()
    stub.add_client_error("decrypt", service_error_code="ThrottlingException", http_status_code=400)
    with stub, pytest.raises(ClientError):
        AwsKms(KEY_ARN, client).unwrap(b"wrapped", CTX)


def test_aws_kms_refuses_a_secret_wrapped_by_another_key() -> None:
    client, _ = _stubbed_kms()
    other = dataclasses.replace(
        seal(KMS, SECRET, CTX), kms_key_id="arn:aws:kms:eu-north-1:0:key/other"
    )
    with pytest.raises(DecryptionError):
        open_sealed(AwsKms(KEY_ARN, client), other, CTX)  # no KMS call: refused before


def test_kms_context_is_text_or_base64() -> None:
    assert _kms_context(b'{"a": 1}') == {"cashflow": '{"a": 1}'}
    assert _kms_context(b"\xff\xfe") == {
        "cashflow": "b64:" + base64.b64encode(b"\xff\xfe").decode()
    }


def test_kms_from_settings_picks_aws_kms_with_the_arn_region() -> None:
    kms = kms_from_settings(make_settings(local_master_key=None, kms_key_id=KEY_ARN))
    assert isinstance(kms, AwsKms)
    assert kms.key_id == KEY_ARN
    assert kms._client.meta.region_name == "eu-north-1"  # type: ignore[attr-defined]
    s = make_settings(local_master_key=None, kms_key_id="alias/x", aws_region="me-central-1")
    assert kms_region(s) == "me-central-1"
    assert kms_region(make_settings(local_master_key=None, kms_key_id="alias/x")) is None


def test_kms_from_settings_prefers_the_local_key() -> None:
    assert isinstance(kms_from_settings(make_settings(kms_key_id=KEY_ARN)), LocalKms)
