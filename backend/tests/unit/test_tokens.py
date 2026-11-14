"""Access tokens: what verifies, and every way a forged or stale token is refused."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import uuid
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from cashflow.auth.keys import (
    KeyLoadError,
    SigningKey,
    generate_key_files,
    load_signing_key,
    thumbprint,
)
from cashflow.auth.tokens import (
    ACCESS_TOKEN_TTL,
    AUDIENCE,
    InvalidTokenError,
    TokenIssuer,
    hash_refresh_token,
    new_refresh_token,
)
from cashflow.db.enums import Role
from tests.conftest import TEST_KEYS

ISS = "https://app.cashflow.local"
USER, TENANT = uuid.uuid4(), uuid.uuid4()


@pytest.fixture(scope="module")
def key() -> SigningKey:
    return load_signing_key(TEST_KEYS / "jwt.pem", TEST_KEYS / "jwt.pub")


@pytest.fixture
def issuer(key: SigningKey) -> TokenIssuer:
    return TokenIssuer(key, issuer=ISS)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _claims(**overrides: object) -> dict[str, object]:
    now = int(_now().timestamp())
    claims: dict[str, object] = {
        "iss": ISS,
        "aud": AUDIENCE,
        "sub": str(USER),
        "tid": str(TENANT),
        "role": "analyst",
        "iat": now,
        "exp": now + 900,
        "jti": "j1",
    }
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


def _sign(key: SigningKey, claims: dict[str, object], kid: str | None = None) -> str:
    return jwt.encode(claims, key.private_key, algorithm="ES256", headers={"kid": kid or key.kid})


# ------------------------------------------------------------------ the happy path
def test_round_trip(issuer: TokenIssuer) -> None:
    token = issuer.issue_access_token(user_id=USER, tenant_id=TENANT, role=Role.ANALYST, now=_now())
    claims = issuer.verify_access_token(token)
    assert (claims.user_id, claims.tenant_id, claims.role) == (USER, TENANT, Role.ANALYST)


def test_token_lives_15_minutes_and_names_its_key(issuer: TokenIssuer, key: SigningKey) -> None:
    now = _now()
    token = issuer.issue_access_token(user_id=USER, tenant_id=TENANT, role=Role.VIEWER, now=now)
    assert jwt.get_unverified_header(token) == {"alg": "ES256", "kid": key.kid, "typ": "JWT"}
    payload = jwt.decode(token, options={"verify_signature": False})
    assert payload["exp"] - payload["iat"] == ACCESS_TOKEN_TTL.total_seconds() == 900
    assert set(payload) == {"iss", "aud", "sub", "tid", "role", "iat", "exp", "jti"}


def test_every_token_has_its_own_id(issuer: TokenIssuer) -> None:
    now = _now()
    a, b = (
        issuer.issue_access_token(user_id=USER, tenant_id=TENANT, role=Role.VIEWER, now=now)
        for _ in range(2)
    )
    assert issuer.verify_access_token(a).jti != issuer.verify_access_token(b).jti


# ------------------------------------------------------------------ refusals
def test_expired_token_is_refused(issuer: TokenIssuer) -> None:
    long_ago = _now() - dt.timedelta(hours=1)
    token = issuer.issue_access_token(
        user_id=USER, tenant_id=TENANT, role=Role.ANALYST, now=long_ago
    )
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(token)


def test_small_clock_difference_is_tolerated(issuer: TokenIssuer, key: SigningKey) -> None:
    now = int(_now().timestamp())
    token = _sign(key, _claims(iat=now - 915, exp=now - 15))  # expired 15 s ago, leeway 30 s
    issuer.verify_access_token(token)


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "someone-else"},
        {"iss": "https://evil.example"},
        {"sub": None},
        {"tid": None},
        {"role": None},
        {"jti": None},
        {"exp": None},
        {"role": "platform_admin"},  # not a tenant role
        {"tid": "not-a-uuid"},
    ],
    ids=lambda o: next(iter(o.items()))[0] + "=" + str(next(iter(o.values()))),
)
def test_bad_claims_are_refused(
    issuer: TokenIssuer, key: SigningKey, overrides: dict[str, object]
) -> None:
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(_sign(key, _claims(**overrides)))


def test_unknown_kid_is_refused(issuer: TokenIssuer, key: SigningKey) -> None:
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(_sign(key, _claims(), kid="some-other-key"))


def test_token_signed_by_another_key_is_refused(issuer: TokenIssuer, key: SigningKey) -> None:
    other = ec.generate_private_key(ec.SECP256R1())
    forged = jwt.encode(_claims(), other, algorithm="ES256", headers={"kid": key.kid})
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(forged)


def test_alg_none_is_refused(issuer: TokenIssuer, key: SigningKey) -> None:
    def b64(obj: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    unsigned = f"{b64({'alg': 'none', 'kid': key.kid})}.{b64(_claims())}."
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(unsigned)


def test_hs256_signed_with_the_public_key_is_refused(issuer: TokenIssuer, key: SigningKey) -> None:
    """The classic key-confusion attack: use the *public* key as an HMAC secret."""
    public_pem = key.public_key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    header = base64.urlsafe_b64encode(
        json.dumps({"alg": "HS256", "typ": "JWT", "kid": key.kid}).encode()
    ).rstrip(b"=")
    payload = base64.urlsafe_b64encode(json.dumps(_claims()).encode()).rstrip(b"=")
    sig = hmac.new(public_pem, header + b"." + payload, hashlib.sha256).digest()
    forged = (header + b"." + payload + b"." + base64.urlsafe_b64encode(sig).rstrip(b"=")).decode()
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(forged)


def test_edited_payload_is_refused(issuer: TokenIssuer) -> None:
    token = issuer.issue_access_token(user_id=USER, tenant_id=TENANT, role=Role.VIEWER, now=_now())
    head, _, sig = token.split(".")
    other_tenant = base64.urlsafe_b64encode(
        json.dumps(_claims(tid=str(uuid.uuid4()), role="controller")).encode()
    ).rstrip(b"=")
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(f"{head}.{other_tenant.decode()}.{sig}")


@pytest.mark.parametrize("garbage", ["", "abc", "a.b.c", "Bearer x.y.z"])
def test_garbage_is_refused(issuer: TokenIssuer, garbage: str) -> None:
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(garbage)


# ------------------------------------------------------------------ JWKS and keys
def test_jwks_publishes_the_public_key_only(issuer: TokenIssuer, key: SigningKey) -> None:
    (jwk,) = issuer.jwks()["keys"]
    assert jwk["kid"] == key.kid == thumbprint(key.public_key)
    assert {"kty": "EC", "crv": "P-256", "use": "sig", "alg": "ES256"}.items() <= jwk.items()
    assert "d" not in jwk  # the private part
    # Another process can verify with nothing but the published JWK.
    public = jwt.PyJWK(jwk).key
    token = issuer.issue_access_token(user_id=USER, tenant_id=TENANT, role=Role.VIEWER, now=_now())
    jwt.decode(token, public, algorithms=["ES256"], audience=AUDIENCE)


def test_generate_never_overwrites(tmp_path: Path) -> None:
    priv, pub = tmp_path / "k.pem", tmp_path / "k.pub"
    assert generate_key_files(priv, pub) is True
    before = priv.read_bytes()
    assert generate_key_files(priv, pub) is False
    assert priv.read_bytes() == before


def test_missing_keys_fail_with_a_hint(tmp_path: Path) -> None:
    with pytest.raises(KeyLoadError, match="make keys"):
        load_signing_key(tmp_path / "none.pem", tmp_path / "none.pub")


def test_mismatched_pair_is_refused(tmp_path: Path) -> None:
    generate_key_files(tmp_path / "a.pem", tmp_path / "a.pub")
    generate_key_files(tmp_path / "b.pem", tmp_path / "b.pub")
    with pytest.raises(KeyLoadError, match="does not belong"):
        load_signing_key(tmp_path / "a.pem", tmp_path / "b.pub")


def test_non_p256_key_is_refused(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP384R1())
    (tmp_path / "k.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (tmp_path / "k.pub").write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    with pytest.raises(KeyLoadError, match="P-256"):
        load_signing_key(tmp_path / "k.pem", tmp_path / "k.pub")


# ------------------------------------------------------------------ refresh tokens
def test_refresh_tokens_are_random_and_only_hashes_are_stored() -> None:
    tokens = {new_refresh_token() for _ in range(100)}
    assert len(tokens) == 100
    token, token_hash = next(iter(tokens))
    assert len(token) >= 43  # 32 random bytes, base64url
    assert token_hash == hash_refresh_token(token) and len(token_hash) == 64
    assert token not in token_hash
