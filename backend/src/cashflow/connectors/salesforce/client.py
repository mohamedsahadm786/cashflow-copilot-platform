"""A small client for the Salesforce REST API (phase 4.0, ADR-021 amendment). No SDK: httpx2.

    POST https://<my-domain>.my.salesforce.com/services/oauth2/token
         grant_type=client_credentials, client_id, client_secret
         → {"access_token", "instance_url", "token_type": "Bearer", ...}
    GET  {instance_url}/services/data/v68.0/query?q=<SOQL>      (queryAll: deleted rows too)
         → {"totalSize", "done", "records": [...], "nextRecordsUrl": "/services/data/..."}

**Auth = the OAuth 2.0 client credentials flow** of an External Client App whose "Run As"
user is a read-only integration user (docs/runbooks/salesforce.md). The answer has no refresh
token and no `expires_in`, so the access token is kept **in process memory only** (`TokenCache`,
by a SHA-256 of domain + client id + secret) for `TOKEN_TTL_S`, well inside the org's session
timeout (2 hours by default), and a 401 drops it and asks again once. It is never logged,
stored or put into a message.

**Errors** become our two connector errors. Retried here, a few times with backoff (and
`Retry-After`, capped), only on 429 and 5xx and on timeouts / refused connections; then
`TransientConnectorError` (Temporal retries the activity later). Everything else 4xx is
permanent. Messages carry the HTTP status and Salesforce's `errorCode` only, never a body:
an error message can quote record data.

**API limits.** Every answer carries `Sforce-Limit-Info: api-usage=<used>/<limit>` (the org's
rolling 24-hour allocation: 15,000 in a Developer Edition). Once the org has used
`budget_share` (80 %) of it, the next call raises `ApiBudgetLow` instead of being sent: the
sync stops cleanly with its committed pages and tries again next time, leaving the tenant's
other integrations the rest. `REQUEST_LIMIT_EXCEEDED` (403) is the same signal.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx2

from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.connectors.mail.gmail import TokenCache

API_VERSION = "v68.0"  # Winter '27 (Oct 2026); pinned, never "latest"
TIMEOUT = httpx2.Timeout(30.0, connect=5.0)
RETRYABLE = frozenset({429, 500, 502, 503, 504})
MAX_ATTEMPTS = 3  # per call; Temporal retries the activity on top
BACKOFF_S = 0.5  # 0.5 s, 1 s between attempts
RETRY_AFTER_CAP_S = 30.0
TOKEN_TTL_S = 30 * 60
API_BUDGET_SHARE = 0.8
# "api-usage=18/15000, per-app-api-usage=17/250(appName=x)": the org's, not the app's.
LIMIT_INFO = re.compile(r"(?:^|[\s,])api-usage=(\d+)/(\d+)")
# My Domain hosts: <name>.my.salesforce.com; Developer Edition and sandboxes add a part
# (<name>-dev-ed.develop.my.salesforce.com, <name>--sbx.sandbox.my.salesforce.com).
DOMAIN = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?(?:\.(?:develop|sandbox|scratch))?\.my\.salesforce\.com$"
)
_SAFE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

TOKENS = TokenCache()  # the process's one cache, shared by every Salesforce client


class ApiBudgetLow(TransientConnectorError):
    """The org has used most of its daily API allocation: stop, try again later."""


class SalesforceApiError(PermanentConnectorError):
    """A permanent answer, with Salesforce's error code (e.g. INVALID_FIELD) to branch on."""

    def __init__(self, message: str, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True, slots=True)
class ApiUsage:
    used: int
    limit: int

    @property
    def share(self) -> float:
        return self.used / self.limit if self.limit else 1.0


def clean_domain(domain: str) -> str:
    """`https://x.my.salesforce.com/` or `X.my.salesforce.com` → `x.my.salesforce.com`."""
    host = domain.strip().lower().removeprefix("https://").rstrip("/")
    if not DOMAIN.match(host):
        raise PermanentConnectorError(
            "DOMAIN must be the org's My Domain, e.g. acme-dev-ed.develop.my.salesforce.com"
        )
    return host


def limit_usage(header: str | None) -> ApiUsage | None:
    found = LIMIT_INFO.search(header or "")
    return ApiUsage(int(found[1]), int(found[2])) if found else None


def error_code(response: httpx2.Response) -> str:
    """Salesforce's error code only: `[{"errorCode": ...}]` (REST) or `{"error": ...}`
    (OAuth). Never `message` / `error_description`: they can quote data."""
    try:
        body = response.json()
    except ValueError:
        return ""
    code: Any = None
    if isinstance(body, list) and body and isinstance(body[0], dict):
        code = body[0].get("errorCode")
    elif isinstance(body, dict):
        code = body.get("errorCode") or body.get("error")
    return str(code) if isinstance(code, str) and _SAFE.match(code) else ""


class SalesforceClient:
    def __init__(
        self,
        domain: str,
        client_id: str,
        client_secret: str,
        *,
        api_version: str = API_VERSION,
        transport: httpx2.AsyncBaseTransport | None = None,
        tokens: TokenCache = TOKENS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        budget_share: float = API_BUDGET_SHARE,
    ) -> None:
        self.domain = clean_domain(domain)
        self.api_version = api_version
        self._client_id, self._secret = client_id, client_secret
        self._tokens, self._sleep, self._share = tokens, sleep, budget_share
        self._key = hashlib.sha256(
            f"{self.domain}\n{client_id}\n{client_secret}".encode()
        ).hexdigest()
        self._instance = f"https://{self.domain}"
        self._http = httpx2.AsyncClient(timeout=TIMEOUT, transport=transport)
        self.usage: ApiUsage | None = None
        self.calls = 0  # data API calls sent (each counts against the org's allocation)

    async def aclose(self) -> None:
        await self._http.aclose()

    @property
    def data_path(self) -> str:
        return f"/services/data/{self.api_version}"

    # ---------------------------------------------------------------- the token
    async def _token(self) -> str:
        cached = self._tokens.get(self._key)
        if cached is not None:
            return cached
        form = {
            "grant_type": "client_credentials",
            "client_id": self._client_id,
            "client_secret": self._secret,
        }
        response = await self._send(
            "token", "POST", f"https://{self.domain}/services/oauth2/token", data=form
        )
        if response.status_code != 200:
            code = error_code(response)
            # invalid_client (a wrong id or secret) / invalid_grant (no Run As user): permanent.
            raise PermanentConnectorError(
                f"salesforce token: HTTP {response.status_code} {code}".rstrip()
            )
        body = _json(response, "token")
        token, instance = body.get("access_token"), body.get("instance_url")
        if not isinstance(token, str) or not token:
            raise PermanentConnectorError("salesforce token: no access token in the answer")
        if isinstance(instance, str):
            host = urlsplit(instance).hostname or ""
            if urlsplit(instance).scheme != "https" or not host.endswith(".salesforce.com"):
                raise PermanentConnectorError("salesforce token: unexpected instance_url")
            self._instance = f"https://{host}"
        self._tokens.put(self._key, token, TOKEN_TTL_S)
        return token

    # ---------------------------------------------------------------- one call
    async def _send(self, what: str, method: str, url: str, **kwargs: Any) -> httpx2.Response:
        """One HTTP exchange with the retries of the module docstring. Returns the last
        response (2xx or not retryable); raises Transient once the attempts are spent."""
        for attempt in range(MAX_ATTEMPTS):
            last = attempt == MAX_ATTEMPTS - 1
            try:
                response = await self._http.request(method, url, **kwargs)
            except httpx2.TimeoutException as exc:
                if last:
                    raise TransientConnectorError(f"salesforce {what}: timed out") from exc
                await self._sleep(BACKOFF_S * 2**attempt)
                continue
            except httpx2.TransportError as exc:
                if last:
                    raise TransientConnectorError(
                        f"salesforce {what}: can't connect ({type(exc).__name__})"
                    ) from exc
                await self._sleep(BACKOFF_S * 2**attempt)
                continue
            if response.status_code not in RETRYABLE:
                return response
            if last:
                code = error_code(response)
                raise TransientConnectorError(
                    f"salesforce {what}: HTTP {response.status_code} {code}".rstrip()
                )
            await self._sleep(_retry_after(response) or BACKOFF_S * 2**attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: Any = None,
        what: str = "api",
    ) -> Any:
        """A data API call (`path` starts with /services/...). Returns the JSON body, or None
        for 204. Refuses to send once the org's usage passed the budget share."""
        if self.usage is not None and self.usage.share >= self._share:
            raise ApiBudgetLow(
                f"salesforce: the org used {self.usage.used} of {self.usage.limit} API calls "
                "today; stopping until it falls"
            )
        for retry_auth in (True, False):
            token = await self._token()
            self.calls += 1
            response = await self._send(
                what,
                method,
                f"{self._instance}{path}",
                params=params,
                json=json,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
            if (usage := limit_usage(response.headers.get("Sforce-Limit-Info"))) is not None:
                self.usage = usage
            if response.status_code == 401 and retry_auth:
                self._tokens.drop(self._key)  # expired or revoked: one fresh token, once
                continue
            break
        status, code = response.status_code, error_code(response)
        if status == 204:
            return None
        if 200 <= status < 300:
            return _json(response, what)
        if code == "REQUEST_LIMIT_EXCEEDED":
            raise ApiBudgetLow("salesforce: REQUEST_LIMIT_EXCEEDED")
        raise SalesforceApiError(f"salesforce {what}: HTTP {status} {code}".rstrip(), code)

    async def query_pages(
        self, soql: str, *, include_deleted: bool = False
    ) -> AsyncIterator[list[dict[str, Any]]]:
        """The records page by page (`nextRecordsUrl`); `include_deleted` = queryAll (the
        recycle bin too, with `IsDeleted = true`)."""
        resource = "queryAll" if include_deleted else "query"
        body = await self.request(
            "GET", f"{self.data_path}/{resource}", params={"q": soql}, what="query"
        )
        while True:
            yield list(body.get("records", []))
            next_url = body.get("nextRecordsUrl")
            if body.get("done", True) or not isinstance(next_url, str):
                return
            if not next_url.startswith("/services/data/"):
                raise PermanentConnectorError("salesforce query: unexpected nextRecordsUrl")
            body = await self.request("GET", next_url, what="query")

    async def count(self, soql: str) -> int:
        body = await self.request(
            "GET", f"{self.data_path}/query", params={"q": soql}, what="query"
        )
        return int(body.get("totalSize", 0))


def _retry_after(response: httpx2.Response) -> float | None:
    raw = response.headers.get("Retry-After", "")
    return min(float(raw), RETRY_AFTER_CAP_S) if raw.isdecimal() else None


def _json(response: httpx2.Response, what: str) -> Any:
    try:
        return response.json()
    except ValueError:
        raise PermanentConnectorError(f"salesforce {what}: the answer is not JSON") from None
