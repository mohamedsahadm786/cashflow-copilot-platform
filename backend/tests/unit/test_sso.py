"""Phase 2.7: the OIDC checks (each one tried as an attack), PKCE, the sealed login cookie,
and who an Entra or Google token says the user is. Offline: a fake provider (tests/fake_idp)."""

from __future__ import annotations

import base64
import time
import uuid
from typing import Any

import httpx2
import pytest

from cashflow.auth import oidc, sso_flow
from cashflow.auth.oidc import OidcClient, OidcError
from cashflow.auth.sso import (
    GOOGLE_ISSUER,
    SsoConfig,
    SsoRefusedError,
    domain_allowed,
    identity_from,
)
from cashflow.db.enums import SsoProvider
from tests.fake_idp import CLIENT_ID, CLIENT_SECRET, FakeIdp, new_key

TID = "6f1c2d6e-1111-4000-8000-00000000a11e"
ENTRA_ISSUER = f"https://login.microsoftonline.com/{TID}/v2.0"
TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-00000000a11e")
ENTRA = SsoConfig(TENANT, SsoProvider.ENTRA, ENTRA_ISSUER, ("rimalcrest.example",))
GOOGLE = SsoConfig(TENANT, SsoProvider.GOOGLE, GOOGLE_ISSUER, ("rimalcrest.example",))
NONCE = "nonce-from-our-cookie"


# ------------------------------------------------------------------ PKCE, random values


def test_pkce_matches_the_rfc_7636_test_vector() -> None:
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"  # RFC 7636 Appendix B
    assert oidc.pkce_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_state_nonce_and_verifier_are_32_random_bytes() -> None:
    values = {oidc.random_value() for _ in range(100)}
    assert len(values) == 100
    assert all(len(v) == 43 for v in values)  # RFC 7636: 43 to 128 characters


def test_the_authorization_url_asks_for_code_with_s256() -> None:
    meta = oidc.ProviderMetadata(
        ENTRA_ISSUER, "https://idp/authorize", "https://idp/t", "https://idp/k"
    )
    url = oidc.authorization_url(
        meta, CLIENT_ID, "https://app/cb", "st", "nn", "ch", {"hd": "x.ae"}
    )
    assert url.startswith("https://idp/authorize?response_type=code&")
    for part in (
        "code_challenge=ch",
        "code_challenge_method=S256",
        "state=st",
        "nonce=nn",
        "scope=openid+email+profile",
        "hd=x.ae",
    ):
        assert part in url


# ------------------------------------------------------------------ the sealed login cookie


def test_the_login_cookie_round_trips_and_resists_tampering() -> None:
    key = base64.b64decode(base64.b64encode(b"k" * 32))
    sealed = sso_flow.seal(key, {"s": "state-1", "v": "verifier-1"})
    assert sso_flow.unseal(key, sealed)["v"] == "verifier-1"
    flipped = sealed[:-2] + ("A" if sealed[-2] != "A" else "B") + sealed[-1]
    with pytest.raises(sso_flow.FlowError, match="tampered"):
        sso_flow.unseal(key, flipped)
    with pytest.raises(sso_flow.FlowError, match="tampered"):
        sso_flow.unseal(b"x" * 32, sealed)  # another key
    with pytest.raises(sso_flow.FlowError, match="expired"):
        sso_flow.unseal(key, sealed, now=time.time() + sso_flow.FLOW_TTL_S + 1)
    with pytest.raises(ValueError, match="32 bytes"):
        sso_flow.load_key(base64.b64encode(b"short").decode())


# ------------------------------------------------------------------ who is it


def test_entra_identifies_by_oid_in_the_customers_directory() -> None:
    who = identity_from(
        ENTRA, {"tid": TID, "oid": "oid-1", "preferred_username": "Priya@Rimalcrest.example"}
    )
    assert (who.issuer, who.subject, who.email) == (
        ENTRA_ISSUER,
        "oid-1",
        "priya@rimalcrest.example",
    )


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"tid": str(uuid.uuid4()), "oid": "oid-1"}, "entra_other_directory"),
        ({"oid": "oid-1"}, "entra_other_directory"),
        ({"tid": TID}, "entra_no_oid"),
    ],
)
def test_entra_refuses_other_directories(claims: dict[str, Any], reason: str) -> None:
    with pytest.raises(SsoRefusedError) as caught:
        identity_from(ENTRA, claims)
    assert caught.value.reason == reason


def test_google_identifies_by_sub_in_the_workspace_domain() -> None:
    claims = {
        "iss": "accounts.google.com",
        "sub": "1098",
        "hd": "rimalcrest.example",
        "email": "priya@rimalcrest.example",
        "email_verified": True,
    }
    who = identity_from(GOOGLE, claims)
    assert (who.issuer, who.subject) == (GOOGLE_ISSUER, "1098")  # both issuer forms → one


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        (
            {"sub": "1", "email": "someone@gmail.com", "email_verified": True},
            "google_not_workspace_domain",
        ),  # a personal account has no hd
        (
            {"sub": "1", "hd": "other.example", "email_verified": True},
            "google_not_workspace_domain",
        ),
        (
            {"sub": "1", "hd": "rimalcrest.example", "email_verified": False},
            "google_email_not_verified",
        ),
        (
            {"sub": "1", "hd": "rimalcrest.example", "email_verified": "true"},
            "google_email_not_verified",
        ),  # only the JSON boolean counts
    ],
)
def test_google_refuses_personal_or_unverified_accounts(
    claims: dict[str, Any], reason: str
) -> None:
    with pytest.raises(SsoRefusedError) as caught:
        identity_from(GOOGLE, claims)
    assert caught.value.reason == reason


def test_the_email_domain_must_be_allowed() -> None:
    assert domain_allowed(ENTRA, "priya@rimalcrest.example")
    assert not domain_allowed(ENTRA, "priya@rimalcrest.example.evil.com")
    assert not domain_allowed(ENTRA, None)


def test_config_points_at_the_customers_own_directory() -> None:
    assert ENTRA.discovery_url == f"{ENTRA_ISSUER}/.well-known/openid-configuration"
    assert ENTRA.directory_id == TID
    assert GOOGLE.issuers == {GOOGLE_ISSUER, "accounts.google.com"}


# ------------------------------------------------------------------ the ID token checks


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def idp() -> FakeIdp:
    return FakeIdp(ENTRA_ISSUER)


@pytest.fixture
async def client(idp: FakeIdp) -> OidcClient:
    c = OidcClient(httpx2.AsyncClient(transport=idp.transport()), clock=Clock())
    await c.metadata(idp.discovery_url)
    return c


async def _verify(client: OidcClient, idp: FakeIdp, token: str) -> dict[str, Any]:
    return await client.verify_id_token(idp.discovery_url, token, CLIENT_ID, NONCE, {idp.issuer})


async def test_a_good_token_passes(client: OidcClient, idp: FakeIdp) -> None:
    claims = await _verify(client, idp, idp.id_token(NONCE, tid=TID, oid="oid-1"))
    assert claims["oid"] == "oid-1"


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"aud": "another-app"}, "InvalidAudienceError"),
        ({"iss": "https://login.microsoftonline.com/other/v2.0"}, "not expected"),
        ({"exp": int(time.time()) - 60}, "ExpiredSignatureError"),
        ({"iat": int(time.time()) + 3600}, "ImmatureSignatureError"),
        ({"nonce": "a-replayed-token"}, "nonce mismatch"),
        ({"azp": "another-app"}, "azp is another client"),
    ],
)
async def test_each_claim_check_refuses(
    client: OidcClient, idp: FakeIdp, change: dict[str, Any], why: str
) -> None:
    with pytest.raises(OidcError, match=why):
        await _verify(client, idp, idp.id_token(NONCE, **change))


async def test_a_token_without_nonce_is_refused(client: OidcClient, idp: FakeIdp) -> None:
    now = int(time.time())
    token = idp.sign({"iss": idp.issuer, "aud": CLIENT_ID, "sub": "s", "iat": now, "exp": now + 60})
    with pytest.raises(OidcError, match="MissingRequiredClaimError"):
        await _verify(client, idp, token)


async def test_signature_algorithm_and_key_are_ours_to_choose(
    client: OidcClient, idp: FakeIdp
) -> None:
    good = idp.id_token(NONCE)
    head, body, _ = good.split(".")
    none_header = base64.urlsafe_b64encode(b'{"alg":"none","kid":"key-1"}').rstrip(b"=").decode()
    with pytest.raises(OidcError, match="algorithm 'none' refused"):
        await _verify(client, idp, f"{none_header}.{body}.")
    with pytest.raises(OidcError, match="refused"):  # a body changed after signing
        other_body = base64.urlsafe_b64encode(b'{"sub":"admin"}').rstrip(b"=").decode()
        await _verify(client, idp, f"{head}.{other_body}.{good.split('.')[2]}")
    impostor = idp.sign(  # right kid, wrong private key
        {
            "iss": idp.issuer,
            "aud": CLIENT_ID,
            "sub": "s",
            "iat": int(time.time()),
            "exp": int(time.time()) + 60,
            "nonce": NONCE,
        },
        key=new_key(),
    )
    with pytest.raises(OidcError, match="InvalidSignatureError"):
        await _verify(client, idp, impostor)


async def test_a_rolled_key_is_fetched_but_at_most_every_five_minutes(
    client: OidcClient, idp: FakeIdp
) -> None:
    clock = client.clock
    assert isinstance(clock, Clock)
    rolled = new_key()
    token = idp.sign(
        {
            "iss": idp.issuer,
            "aud": CLIENT_ID,
            "sub": "s",
            "iat": int(time.time()),
            "exp": int(time.time()) + 60,
            "nonce": NONCE,
        },
        key=rolled,
        kid="key-2",
    )
    idp.extra_keys["key-2"] = rolled  # the provider rolled its key
    with pytest.raises(OidcError, match="unknown signing key"):  # < 5 min since the last fetch
        await _verify(client, idp, token)
    assert idp.fetches["jwks"] == 1
    clock.now += oidc.KID_REFRESH_MIN_S
    assert (await _verify(client, idp, token))["sub"] == "s"
    assert idp.fetches["jwks"] == 2
    with pytest.raises(OidcError, match="unknown signing key"):  # a made-up kid
        await _verify(client, idp, idp.sign({"sub": "x"}, kid="key-9"))
    assert idp.fetches["jwks"] == 2  # ...can't make us hammer the provider


async def test_metadata_is_cached_for_24_hours(client: OidcClient, idp: FakeIdp) -> None:
    clock = client.clock
    assert isinstance(clock, Clock)
    await client.metadata(idp.discovery_url)
    assert idp.fetches["discovery"] == 1
    clock.now += oidc.METADATA_TTL_S
    await client.metadata(idp.discovery_url)
    assert idp.fetches["discovery"] == 2


async def test_non_https_endpoints_are_refused() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "issuer": "x",
                "authorization_endpoint": "http://evil/a",
                "token_endpoint": "https://t",
                "jwks_uri": "https://k",
            },
        )

    c = OidcClient(httpx2.AsyncClient(transport=httpx2.MockTransport(handle)))
    with pytest.raises(OidcError, match="non-HTTPS"):
        await c.metadata("https://idp/.well-known/openid-configuration")


async def test_the_code_exchange_sends_the_verifier_and_reports_only_the_error_code(
    client: OidcClient, idp: FakeIdp
) -> None:
    meta = await client.metadata(idp.discovery_url)
    verifier = oidc.random_value()
    authorize = oidc.authorization_url(
        meta, CLIENT_ID, "https://app/cb", "st", NONCE, oidc.pkce_challenge(verifier)
    )
    code, _ = idp.authorize(authorize, {"oid": "oid-1"})
    with pytest.raises(OidcError, match="400 invalid_grant"):  # wrong verifier: PKCE fails
        await client.exchange_code(meta, CLIENT_ID, CLIENT_SECRET, code, "https://app/cb", "x" * 43)
    code, _ = idp.authorize(authorize, {"oid": "oid-1"})
    token = await client.exchange_code(
        meta, CLIENT_ID, CLIENT_SECRET, code, "https://app/cb", verifier
    )
    assert (await _verify(client, idp, token))["oid"] == "oid-1"
    with pytest.raises(OidcError, match="invalid_grant"):  # a code works once
        await client.exchange_code(meta, CLIENT_ID, CLIENT_SECRET, code, "https://app/cb", verifier)


# ------------------------------------------------------------------ the operator tool (2.7b)


def test_an_entra_config_names_one_customer_directory() -> None:
    from cashflow.auth.sso_admin import issuer_for

    assert issuer_for(SsoProvider.ENTRA, TID.upper()) == ENTRA_ISSUER
    assert issuer_for(SsoProvider.GOOGLE, None) == GOOGLE_ISSUER
    for bad in (None, "common", "organizations", "not-a-guid"):
        with pytest.raises(ValueError, match="directory"):
            issuer_for(SsoProvider.ENTRA, bad)


def test_email_domains_are_cleaned_and_checked() -> None:
    from cashflow.auth.sso_admin import clean_domains

    assert clean_domains([" Rimalcrest.example", "rimalcrest.example", "b.ae "]) == [
        "b.ae",
        "rimalcrest.example",
    ]
    for bad in ([], [" "], ["no-dot"], ["evil.com/x"], ["@x.com"]):
        with pytest.raises(ValueError, match="domain"):
            clean_domains(bad)
