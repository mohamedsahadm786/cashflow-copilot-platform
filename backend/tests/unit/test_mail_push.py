"""The Gmail push checks (phase 3.1a): the Google-signed token and the Pub/Sub body.

Tokens are signed by the fake provider of the SSO tests (`tests/fake_idp.py`) playing Google;
its key set is served where the verifier fetches Google's.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from typing import Any

import httpx2
import jwt
import pytest
from fastapi.testclient import TestClient

from cashflow.config import Settings
from cashflow.mail.push import GmailPush, PushAuthError, PushFormatError, PushVerifier, parse_push
from cashflow.main import create_app
from tests.conftest import make_settings
from tests.fake_idp import FakeIdp, new_key

AUDIENCE = "https://api.cashflow.example/webhooks/gmail"
PUSHER = "gmail-push@cashflow-demo.iam.gserviceaccount.com"
GOOGLE = FakeIdp("https://accounts.google.com")


def claims(**changes: Any) -> dict[str, Any]:
    now = int(time.time())
    return {
        "iss": "https://accounts.google.com",
        "aud": AUDIENCE,
        "azp": "1234567890",
        "sub": "1234567890",
        "email": PUSHER,
        "email_verified": True,
        "iat": now,
        "exp": now + 3600,
    } | changes


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def verifier(idp: FakeIdp = GOOGLE, clock: Clock | None = None) -> PushVerifier:
    return PushVerifier(
        httpx2.AsyncClient(transport=idp.transport()),
        audience=AUDIENCE,
        service_account=PUSHER,
        certs_url=f"{idp.issuer}/keys",
        clock=clock or Clock(),
    )


async def test_a_good_push_token_passes() -> None:
    assert (await verifier().verify(GOOGLE.sign(claims())))["email"] == PUSHER
    # Google writes the issuer both ways.
    await verifier().verify(GOOGLE.sign(claims(iss="accounts.google.com")))


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"aud": "https://someone-else.example/push"}, "InvalidAudienceError"),
        ({"email": "attacker@evil-project.iam.gserviceaccount.com"}, "another service account"),
        ({"email_verified": False}, "not verified"),
        ({"iss": "https://evil.example"}, "not Google"),
        ({"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200}, "ExpiredSignature"),
    ],
)
async def test_a_wrong_claim_is_refused(change: dict[str, Any], why: str) -> None:
    with pytest.raises(PushAuthError, match=why):
        await verifier().verify(GOOGLE.sign(claims(**change)))


async def test_a_token_without_email_is_refused() -> None:
    body = claims()
    del body["email"]
    with pytest.raises(PushAuthError, match="MissingRequiredClaim"):
        await verifier().verify(GOOGLE.sign(body))


async def test_alg_none_is_refused() -> None:
    token = jwt.encode(claims(), "", algorithm="none", headers={"kid": GOOGLE.kid})
    with pytest.raises(PushAuthError, match="algorithm 'none' refused"):
        await verifier().verify(token)


async def test_hs256_with_the_public_key_is_refused() -> None:
    token = jwt.encode(claims(), "x" * 32, algorithm="HS256", headers={"kid": GOOGLE.kid})
    with pytest.raises(PushAuthError, match="HS256"):
        await verifier().verify(token)


async def test_a_token_signed_by_another_key_is_refused() -> None:
    forged = GOOGLE.sign(claims(), key=new_key())  # right kid, wrong key
    with pytest.raises(PushAuthError, match="InvalidSignature"):
        await verifier().verify(forged)


async def test_garbage_is_refused() -> None:
    with pytest.raises(PushAuthError, match="not a JWT"):
        await verifier().verify("not-a-token")


async def test_keys_are_cached_and_an_unknown_kid_refetches_at_most_every_5_minutes() -> None:
    idp = FakeIdp("https://accounts.google.com")
    clock = Clock()
    v = verifier(idp, clock)
    await v.verify(idp.sign(claims()))
    await v.verify(idp.sign(claims()))
    assert idp.fetches["jwks"] == 1  # cached
    rolled = new_key()
    idp.extra_keys["key-2"] = rolled
    with pytest.raises(PushAuthError, match="unknown signing key"):
        await v.verify(idp.sign(claims(), key=rolled, kid="key-2"))  # too soon to refetch
    clock.now += 301
    await v.verify(idp.sign(claims(), key=rolled, kid="key-2"))  # the rolled key, fetched
    assert idp.fetches["jwks"] == 2


# ------------------------------------------------------------------ the body


def push_body(
    address: str = "AR@rimalcrest-distribution.example.com",
    history_id: object = 9876543210,
    message_id: str = "2070443601311540",
) -> bytes:
    data = json.dumps({"emailAddress": address, "historyId": history_id}).encode()
    return json.dumps(
        {
            "message": {
                "data": base64.b64encode(data).decode(),
                "messageId": message_id,
                "publishTime": "2026-11-25T09:00:00.000Z",
            },
            "subscription": "projects/cashflow-demo/subscriptions/gmail-push",
        }
    ).encode()


def test_a_push_body_is_read() -> None:
    assert parse_push(push_body()) == GmailPush(
        "ar@rimalcrest-distribution.example.com", "9876543210", "2070443601311540"
    )
    assert parse_push(push_body(history_id="42")).history_id == "42"


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b'{"message": {}}',
        b'{"message": {"data": "%%%not base64", "messageId": "1"}}',
        push_body(history_id="12; DROP"),
        push_body(address="nobody"),
        json.dumps(
            {"message": {"data": base64.b64encode(b"[1,2]").decode(), "messageId": "1"}}
        ).encode(),
    ],
)
def test_a_malformed_body_is_refused(body: bytes) -> None:
    with pytest.raises(PushFormatError):
        parse_push(body)


# ------------------------------------------------------------------ the route, no database


def _client(settings: Settings, *, with_verifier: bool) -> TestClient:
    app = create_app(settings)
    app.state.push_verifier = verifier() if with_verifier else None
    return TestClient(app)


def test_the_route_is_404_when_gmail_push_is_not_configured() -> None:
    client = _client(make_settings(), with_verifier=False)
    response = client.post("/webhooks/gmail", content=push_body())
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"


@pytest.mark.parametrize(
    "header",
    [None, "Basic abc", "Bearer ", "Bearer not-a-token", f"Bearer {uuid.uuid4()}"],
)
def test_no_or_a_bad_token_is_401(header: str | None) -> None:
    settings = make_settings(gmail_push_audience=AUDIENCE, gmail_push_service_account=PUSHER)
    client = _client(settings, with_verifier=True)
    headers = {"Authorization": header} if header else {}
    response = client.post("/webhooks/gmail", content=push_body(), headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == 'Bearer error="invalid_token"'


def test_a_good_token_with_a_malformed_body_is_400() -> None:
    settings = make_settings(gmail_push_audience=AUDIENCE, gmail_push_service_account=PUSHER)
    client = _client(settings, with_verifier=True)
    response = client.post(
        "/webhooks/gmail",
        content=b'{"message": "nope"}',
        headers={"Authorization": f"Bearer {GOOGLE.sign(claims())}"},
    )
    assert response.status_code == 400
