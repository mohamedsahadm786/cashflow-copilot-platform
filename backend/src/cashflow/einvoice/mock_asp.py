"""The mock ASP (phase 4.3; BLUEPRINT 2.3; **dev and test only**): an in-process ASGI app that
plays the tenant's Accredited Service Provider (corner 2 of the 5-corner model).

    POST /documents   a PINT AE invoice (application/xml)   → 202 {"document_id": "doc_…"}

It reads the invoice with the same parser and checks (a real ASP runs the full official
schematron), then queues the MLS messages a real network would send back: an **AB**
(received), then the final **AP** or **RE** (with a reason code from the MLS list and the
ASP's words). `deliver()` sends the queue to our webhook, one signed request each
(Standard Webhooks headers, signed with **every** active secret, as a sender does during a
rotation). What it answers is set per mock (`Outcome`): AB then AP; AB then RE "BV, buyer
TRN mismatch"; an RE first; AP before AB (out of order); the same message twice...

Nothing here runs in production: `MockAspProvider` is only built for `mock://asp`
connections, which `make einvoice-submit` refuses when `APP_ENV=prod`.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx2
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from cashflow.einvoice import pint_ae, signing
from cashflow.einvoice.mls import build_mls_xml
from cashflow.einvoice.provider import ProviderRefused

EVENT_TYPE = "einvoice.mls"


@dataclass(frozen=True, slots=True)
class Outcome:
    """What the mock answers: the codes in the order sent, and the reason of an RE."""

    codes: tuple[str, ...] = ("AB", "AP")
    reason_code: str | None = None
    reason_text: str | None = None

    @classmethod
    def accept(cls) -> Outcome:
        return cls(("AB", "AP"))

    @classmethod
    def reject(cls, reason_text: str, reason_code: str = "BV") -> Outcome:
        return cls(("AB", "RE"), reason_code, reason_text)


@dataclass(frozen=True, slots=True)
class Queued:
    webhook_id: str
    body: bytes


def webhook_body(document_id: str, mls_xml: bytes, at: dt.datetime) -> bytes:
    """The JSON a webhook carries (Standard Webhooks' `{type, timestamp, data}`)."""
    return json.dumps(
        {
            "type": EVENT_TYPE,
            "timestamp": at.astimezone(dt.UTC).isoformat().replace("+00:00", "Z"),
            "data": {"document_id": document_id, "mls_xml": mls_xml.decode("utf-8")},
        },
        separators=(",", ":"),
    ).encode()


@dataclass
class MockAsp:
    """`webhook_url`: our endpoint (`…/webhooks/einvoice/{connection id}`); `secrets`: the
    connection's active secrets; `http`: how to reach our API (a real URL, or the app in
    process through `httpx2.ASGITransport`)."""

    webhook_url: str
    secrets: list[str]
    http: httpx2.AsyncClient
    outcome: Outcome = field(default_factory=Outcome.accept)
    clock: Callable[[], float] = time.time
    queue: list[Queued] = field(default_factory=list)
    received: dict[str, bytes] = field(default_factory=dict)  # document id → the XML

    def __post_init__(self) -> None:
        self.app = FastAPI(title="Mock ASP (dev only)", docs_url=None, redoc_url=None)

        @self.app.post("/documents", status_code=202)
        async def receive(request: Request) -> JSONResponse:
            data = await request.body()
            try:
                doc = pint_ae.check(data)
            except pint_ae.InvalidEInvoice as exc:
                return JSONResponse({"error": "invalid", "reasons": str(exc)}, status_code=422)
            document_id = f"doc_{uuid.uuid4().hex}"
            self.received[document_id] = data
            self._queue(document_id, doc.number or document_id)
            return JSONResponse({"document_id": document_id}, status_code=202)

    def _queue(self, document_id: str, number: str) -> None:
        now = dt.datetime.fromtimestamp(self.clock(), dt.UTC)
        for n, code in enumerate(self.outcome.codes, start=1):
            mls = build_mls_xml(
                mls_id=f"MLS-{number}-{document_id[-6:]}-{n}",
                issue_date=now.date(),
                code=code,
                document_ref=document_id,
                reason_code=self.outcome.reason_code if code == "RE" else None,
                reason_text=self.outcome.reason_text if code == "RE" else None,
            )
            body = webhook_body(document_id, mls, now)
            self.queue.append(Queued(f"msg_{uuid.uuid4().hex}", body))

    async def send(self, item: Queued) -> int:
        stamp = int(self.clock())
        response = await self.http.post(
            self.webhook_url,
            content=item.body,
            headers={"content-type": "application/json"}
            | signing.headers(self.secrets, item.webhook_id, stamp, item.body),
        )
        return response.status_code

    async def deliver(self) -> list[int]:
        """Send every queued message once, in order; the queue keeps what failed (non-2xx),
        as a sender keeps retrying. Returns each status code."""
        codes, left = [], []
        for item in self.queue:
            code = await self.send(item)
            codes.append(code)
            if not 200 <= code < 300:
                left.append(item)
        self.queue = left
        return codes


class MockAspProvider:
    """`EInvoiceProvider` over the mock (in process, no network)."""

    def __init__(self, asp: MockAsp) -> None:
        self._asp = asp
        self._client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(asp.app), base_url="http://mock-asp"
        )

    async def submit(self, xml: bytes, *, document_number: str) -> str:
        response = await self._client.post(
            "/documents", content=xml, headers={"content-type": "application/xml"}
        )
        if response.status_code != 202:
            raise ProviderRefused(f"{document_number}: {response.json().get('reasons')}")
        return str(response.json()["document_id"])

    async def aclose(self) -> None:
        await self._client.aclose()
