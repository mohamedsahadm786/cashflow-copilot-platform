"""ES256 signing keys for access tokens (docs/BLUEPRINT.md section 12.1).

ES256 = ECDSA on the P-256 curve with SHA-256. The private key signs tokens; the public key
(published at `/.well-known/jwks.json`) verifies them, so other processes (`mcp`, workers)
can check a token without ever holding the private key.

Each key is named by its `kid`: the RFC 7638 thumbprint of the public key. Every token
carries the `kid` in its header, so after a key rotation the verifier knows which key to use.

Laptop: `make keys` writes `var/keys/jwt.pem` + `var/keys/jwt.pub` (git-ignored).
Cloud: the same two files are mounted from Secrets Manager / Key Vault.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from cashflow.config import REPO_ROOT


class KeyLoadError(Exception):
    """The key files are missing, unreadable or not P-256."""


@dataclass(frozen=True, slots=True)
class SigningKey:
    kid: str
    private_key: ec.EllipticCurvePrivateKey
    public_key: ec.EllipticCurvePublicKey


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def public_jwk(public_key: ec.EllipticCurvePublicKey) -> dict[str, str]:
    """The public key as a JWK (RFC 7517), without `kid`/`use`/`alg`."""
    numbers = public_key.public_numbers()
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64url(numbers.x.to_bytes(32, "big")),
        "y": _b64url(numbers.y.to_bytes(32, "big")),
    }


def thumbprint(public_key: ec.EllipticCurvePublicKey) -> str:
    """RFC 7638: SHA-256 of the required JWK members, sorted, with no whitespace."""
    canonical = json.dumps(public_jwk(public_key), sort_keys=True, separators=(",", ":"))
    return _b64url(hashlib.sha256(canonical.encode()).digest())


def resolve(path: Path) -> Path:
    """Relative paths in settings are relative to the repo root, wherever the process runs."""
    return path if path.is_absolute() else REPO_ROOT / path


def generate_key_files(private_path: Path, public_path: Path) -> bool:
    """Create a new P-256 key pair. Returns False (and changes nothing) if one exists."""
    private_path, public_path = resolve(private_path), resolve(public_path)
    if private_path.exists() or public_path.exists():
        return False
    private_path.parent.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    private_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    private_path.chmod(0o600)  # owner-only on Linux/macOS; ignored on Windows
    public_path.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return True


def load_signing_key(private_path: Path, public_path: Path) -> SigningKey:
    """Load and check the pair: both P-256, and the public key belongs to the private key."""
    private_path, public_path = resolve(private_path), resolve(public_path)
    try:
        private = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
        public = serialization.load_pem_public_key(public_path.read_bytes())
    except (OSError, ValueError) as exc:
        raise KeyLoadError(
            f"can't load the JWT keys ({private_path}, {public_path}): "
            f"{type(exc).__name__}. On the laptop, run `make keys`; in a container, mount the "
            "key files and set JWT_PRIVATE_KEY_PATH / JWT_PUBLIC_KEY_PATH"
        ) from exc
    if not (
        isinstance(private, ec.EllipticCurvePrivateKey)
        and isinstance(public, ec.EllipticCurvePublicKey)
        and isinstance(private.curve, ec.SECP256R1)
        and isinstance(public.curve, ec.SECP256R1)
    ):
        raise KeyLoadError("the JWT keys must be EC P-256 (ES256)")
    if private.public_key().public_numbers() != public.public_numbers():
        raise KeyLoadError("the JWT public key does not belong to the private key")
    return SigningKey(kid=thumbprint(public), private_key=private, public_key=public)


def main() -> None:
    """`make keys`: create the laptop key pair once."""
    from cashflow.config import load_settings

    settings = load_settings()
    created = generate_key_files(settings.jwt_private_key_path, settings.jwt_public_key_path)
    key = load_signing_key(settings.jwt_private_key_path, settings.jwt_public_key_path)
    state = "created" if created else "already there"
    sys.stdout.write(f"JWT keys {state}: kid {key.kid}\n")


if __name__ == "__main__":
    main()
