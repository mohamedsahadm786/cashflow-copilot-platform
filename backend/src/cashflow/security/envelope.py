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

`LocalKms` (laptop and tests) plays AWS KMS / Azure Key Vault with LOCAL_MASTER_KEY. The
cloud adapters arrive with the cloud phase (6.x); until then a prod config refuses to start.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import dataclass
from typing import Protocol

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


def kms_from_settings(settings: Settings) -> Kms:
    if settings.local_master_key is not None:
        return LocalKms(base64.b64decode(settings.local_master_key.get_secret_value()))
    raise RuntimeError("no KMS: the AWS KMS / Azure Key Vault adapters arrive in phase 6.x")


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
