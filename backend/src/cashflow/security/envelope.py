"""Envelope encryption for connection secrets (docs/BLUEPRINT.md section 5.1).

    seal:  a fresh random data key (AES-256) encrypts the secret (AES-GCM);
           the KMS encrypts ("wraps") the data key; both ciphertexts are stored.
    open:  the KMS unwraps the data key; the secret is decrypted in memory only.

Why two keys: the master key never leaves the KMS and never touches the data, and each
secret has its own data key. Rotating the master key means re-wrapping small data keys,
not re-encrypting every secret.

Both layers use the same **context** (the tenant id and the connection kind) as AES-GCM
associated data: a ciphertext copied into another tenant's row fails to decrypt, and any
changed byte fails too (GCM authenticates everything).

`LocalKms` (laptop and tests) plays AWS KMS with LOCAL_MASTER_KEY. `AwsKms` (6.6, ADR-042) is
the real one: KMS_KEY_ID names a symmetric customer-managed key, the data key is wrapped by
`kms:Encrypt` and unwrapped by `kms:Decrypt`, both bound to the same context through KMS's
**encryption context** (so a wrapped key moved to another tenant's row fails at KMS, and every
unwrap is in CloudTrail with the tenant and kind in it). Azure Key Vault: a later adapter.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cashflow.config import Settings

NONCE = 12  # bytes; GCM's standard nonce size


class DecryptionError(Exception):
    """Wrong key, wrong context or changed bytes. Never says which."""


class Kms(Protocol):
    key_id: str

    def wrap(self, data_key: bytes, context: bytes) -> bytes: ...

    def unwrap(self, wrapped: bytes, context: bytes) -> bytes: ...


def _encrypt(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE)  # random per message: never reuse a nonce with one key
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _decrypt(key: bytes, blob: bytes, aad: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(blob[:NONCE], blob[NONCE:], aad)
    except (InvalidTag, ValueError) as exc:
        raise DecryptionError("can't decrypt") from exc


class LocalKms:
    """A KMS stand-in: AES-256-GCM with a 32-byte master key from the environment."""

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != 32:
            raise ValueError("LOCAL_MASTER_KEY must be 32 bytes (base64)")
        self._key = master_key
        # Names the key without revealing it, so each row records which key wrapped it.
        self.key_id = "local:" + hashlib.sha256(master_key).hexdigest()[:16]

    def wrap(self, data_key: bytes, context: bytes) -> bytes:
        return _encrypt(self._key, data_key, context)

    def unwrap(self, wrapped: bytes, context: bytes) -> bytes:
        return _decrypt(self._key, wrapped, context)


class KmsClient(Protocol):
    """The two calls of boto3's KMS client we use (kept narrow: tests pass a stubbed client)."""

    def encrypt(self, **kwargs: Any) -> dict[str, Any]: ...

    def decrypt(self, **kwargs: Any) -> dict[str, Any]: ...


# KMS answers that mean "this ciphertext can't be opened by this caller with this context":
# a wrong context or changed bytes (InvalidCiphertextException), a key the caller may not use
# (AccessDeniedException) or one that is disabled / pending deletion. All look the same to the
# caller (DecryptionError never says which); throttling and outages are NOT mapped, so they
# stay retryable errors.
_DENIED = frozenset(
    {
        "InvalidCiphertextException",
        "IncorrectKeyException",
        "AccessDeniedException",
        "DisabledException",
        "KMSInvalidStateException",
        "NotFoundException",
    }
)


def _kms_context(context: bytes) -> dict[str, str]:
    """KMS encryption context: string to string. Ours is UTF-8 JSON (context_for); anything
    that isn't text goes in as base64, so every byte still binds the ciphertext."""
    try:
        value = context.decode("utf-8")
    except UnicodeDecodeError:
        value = "b64:" + base64.b64encode(context).decode("ascii")
    return {"cashflow": value}


class AwsKms:
    """AWS KMS with a symmetric customer-managed key (KMS_KEY_ID: key ARN, alias ARN or id).

    wrap   = kms:Encrypt  of the 32-byte data key with the encryption context
    unwrap = kms:Decrypt  with the same KeyId and context (KeyId given, so a ciphertext of
             another key is refused by KMS: IncorrectKeyException)
    The data key itself is made locally (AESGCM.generate_key), as before: one KMS call per seal
    and per open, never per byte."""

    def __init__(self, key_id: str, client: KmsClient) -> None:
        if not key_id:
            raise ValueError("KMS_KEY_ID is empty")
        self.key_id = key_id
        self._client = client

    def wrap(self, data_key: bytes, context: bytes) -> bytes:
        response = self._client.encrypt(
            KeyId=self.key_id, Plaintext=data_key, EncryptionContext=_kms_context(context)
        )
        return bytes(response["CiphertextBlob"])

    def unwrap(self, wrapped: bytes, context: bytes) -> bytes:
        from botocore.exceptions import ClientError

        try:
            response = self._client.decrypt(
                CiphertextBlob=wrapped, KeyId=self.key_id, EncryptionContext=_kms_context(context)
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in _DENIED:
                raise DecryptionError("can't decrypt") from exc
            raise
        return bytes(response["Plaintext"])


_ARN_REGION = re.compile(r"^arn:aws[a-z-]*:kms:([a-z0-9-]+):")


def kms_region(settings: Settings) -> str | None:
    """AWS_REGION, else the Region inside KMS_KEY_ID when it is an ARN, else None (boto3's
    own chain decides, e.g. AWS_DEFAULT_REGION)."""
    if settings.aws_region:
        return settings.aws_region
    match = _ARN_REGION.match(settings.kms_key_id or "")
    return match.group(1) if match else None


def kms_from_settings(settings: Settings) -> Kms:
    """LOCAL_MASTER_KEY (laptop, tests) -> LocalKms; else KMS_KEY_ID -> AwsKms with the pod's
    own credentials (EKS Pod Identity; no keys in the settings)."""
    if settings.local_master_key is not None:
        return LocalKms(base64.b64decode(settings.local_master_key.get_secret_value()))
    if settings.kms_key_id:
        import boto3
        from botocore.config import Config

        client = boto3.client(
            "kms",
            region_name=kms_region(settings),
            config=Config(
                connect_timeout=5, read_timeout=10, retries={"max_attempts": 3, "mode": "standard"}
            ),
        )
        return AwsKms(settings.kms_key_id, client)
    raise RuntimeError("no KMS: set LOCAL_MASTER_KEY (laptop) or KMS_KEY_ID (cloud)")


def context_for(tenant_id: object, kind: str) -> bytes:
    """The associated data both layers are bound to."""
    return json.dumps({"tenant_id": str(tenant_id), "kind": kind}, sort_keys=True).encode()


@dataclass(frozen=True, slots=True)
class Sealed:
    ciphertext: bytes
    wrapped_data_key: bytes
    kms_key_id: str


def seal(kms: Kms, secret: str, context: bytes) -> Sealed:
    data_key = AESGCM.generate_key(bit_length=256)
    return Sealed(
        ciphertext=_encrypt(data_key, secret.encode(), context),
        wrapped_data_key=kms.wrap(data_key, context),
        kms_key_id=kms.key_id,
    )


def open_sealed(kms: Kms, sealed: Sealed, context: bytes) -> str:
    if sealed.kms_key_id != kms.key_id:
        raise DecryptionError("can't decrypt")  # wrapped by another master key
    data_key = kms.unwrap(sealed.wrapped_data_key, context)
    return _decrypt(data_key, sealed.ciphertext, context).decode()
