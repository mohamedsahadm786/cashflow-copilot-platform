"""An in-process fake Salesforce org (phase 4.0): the tests' org, and the laptop's `fake://corpus`.

It answers through an `httpx2.MockTransport` exactly the calls our code makes:
- `POST /services/oauth2/token`: `client_credentials` (a wrong id or secret → 400
  `invalid_client`, as Salesforce does) and `authorization_code` with PKCE S256 (the seed tool);
- `GET /services/data/vNN.0/query|queryAll?q=` and the `nextRecordsUrl` pages (`page_size`);
  an expired token → 401 `INVALID_SESSION_ID`; a field the org doesn't have → 400
  `INVALID_FIELD`;
- the seed tool's writes: Tooling `CustomField`, `FieldPermissions`, Account upsert by External
  ID, `POST` / `PATCH` of Account, Contact and Opportunity;
- `Sforce-Limit-Info: api-usage=<used>/<limit>` on every data answer.

Its SOQL is the small subset our code writes (`SELECT … FROM … WHERE a AND b … ORDER BY …
LIMIT n`, conditions `=`, `!=`, `>=`, `IN (…)`, `null` / `true` / `false` / dateTimes / quoted
strings, parent fields like `Account.X` and `Owner.Name`, `COUNT()`): anything else is a 400,
so a query the connector starts writing differently fails a test instead of passing silently.

Failure injection for the tests: `fail_next` (statuses served before the next data answers:
429 / 500 ...), `fail_page` (serve this page number of every query with a 500), `expire_tokens()`.

`from_seed(today)` loads `corpus/crm/salesforce_seed.json` with its dates moved by the whole
weeks between its `as_of_date` and `today` (the demo works on any day: generate_crm.py).
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx2

from cashflow.config import REPO_ROOT

SEED_FILE = REPO_ROOT / "corpus" / "crm" / "salesforce_seed.json"
EXTERNAL_ID = "Cashflow_Customer_Code__c"
DAILY_LIMIT = 15_000  # a Developer Edition org's allocation
FAKE_DOMAIN = "fake-corpus.my.salesforce.com"
FAKE_CLIENT_ID = "fake-corpus-client"
FAKE_CLIENT_SECRET = "fake-corpus-secret"  # noqa: S105  (the in-memory fake's, not a secret)
OBJECTS = ("Account", "Contact", "Opportunity", "Organization", "PermissionSet", "FieldPermissions")
CLOSED = {"Closed Won": True, "Closed Lost": False}  # stage → is_won

_SELECT = re.compile(
    r"^SELECT (?P<fields>.+?) FROM (?P<obj>\w+)(?: WHERE (?P<where>.+?))?"
    r"(?: ORDER BY (?P<order>[\w, ]+?))?(?: LIMIT (?P<limit>\d+))?$",
    re.S,
)
_COND = re.compile(r"^(?P<field>[\w.]+) (?P<op>=|!=|>=|IN) (?P<value>.+)$")
_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def sf_time(at: dt.datetime) -> str:
    utc = at.astimezone(dt.UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}+0000"


def make_id(prefix: str, key: str) -> str:
    """A stable 18-character Salesforce-looking id (`001` accounts, `003` contacts ...)."""
    digest = hashlib.sha256(key.encode()).hexdigest().upper()
    return (prefix + digest)[:18]


def whole_weeks(as_of: dt.date, today: dt.date) -> int:
    """Days to move the seed: the whole number of weeks closest to `today - as_of`."""
    return round((today - as_of).days / 7) * 7


class SoqlError(Exception):
    pass


def _value(raw: str) -> Any:
    raw = raw.strip()
    if raw == "null":
        return None
    if raw in ("true", "false"):
        return raw == "true"
    if _DATETIME.match(raw):
        return dt.datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.UTC)
    if raw.startswith("'") and raw.endswith("'"):
        return raw[1:-1].replace("\\'", "'")
    if raw.startswith("(") and raw.endswith(")"):
        return [_value(v) for v in raw[1:-1].split(",")]
    raise SoqlError(f"value {raw!r}")


def _split_and(where: str) -> list[str]:
    """Our queries never put " AND " inside a quoted value (record ids, codes, names)."""
    return [p.strip() for p in where.split(" AND ") if p.strip()]


@dataclass
class FakeSalesforce:
    client_id: str = FAKE_CLIENT_ID
    client_secret: str = FAKE_CLIENT_SECRET
    page_size: int = 2000
    multi_currency: bool = False
    corporate_currency: str = "AED"
    daily_limit: int = DAILY_LIMIT
    api_used: int = 0
    clock: Callable[[], dt.datetime] = field(
        default=lambda: dt.datetime.now(dt.UTC).replace(microsecond=0)
    )
    users: dict[str, dict[str, Any]] = field(default_factory=dict)
    records: dict[str, dict[str, dict[str, Any]]] = field(
        default_factory=lambda: {o: {} for o in OBJECTS}
    )
    field_exists: bool = True  # the External ID field on Account
    fail_next: list[int] = field(default_factory=list)
    fail_page: int | None = None
    tokens: set[str] = field(default_factory=set)
    requests: list[str] = field(default_factory=list)  # "GET /services/..." for assertions
    _codes: dict[str, tuple[str, str]] = field(default_factory=dict)  # code → challenge, uri
    _cursors: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.records["Organization"]["00D000000000001AAA"] = {
            "Id": "00D000000000001AAA",
            "DefaultCurrencyIsoCode": self.corporate_currency,
        }
        for key, name, profile in (
            ("admin", "X00ex000000001", "System Administrator"),
            ("cashflow", "Cashflow_CRM_Read", None),
        ):
            pid = make_id("0PS", key)
            self.records["PermissionSet"][pid] = {
                "Id": pid,
                "Name": name,
                "IsOwnedByProfile": profile is not None,
                "Profile": {"Name": profile} if profile else None,
            }

    # ---------------------------------------------------------------- building the org
    def add_user(self, key: str, name: str, email: str) -> str:
        uid = make_id("005", key)
        self.users[uid] = {"Id": uid, "Name": name, "Email": email}
        return uid

    def _stamp(self, row: dict[str, Any], at: dt.datetime | None = None) -> None:
        row["SystemModstamp"] = sf_time(at or self.clock())

    def add_account(
        self,
        key: str,
        name: str,
        *,
        code: str | None,
        owner_id: str | None = None,
        rating: str | None = None,
        account_type: str | None = None,
        at: dt.datetime | None = None,
    ) -> str:
        aid = make_id("001", key)
        row = {
            "Id": aid,
            "Name": name,
            "OwnerId": owner_id,
            "Rating": rating,
            "Type": account_type,
            EXTERNAL_ID: code,
            "IsDeleted": False,
        }
        self._stamp(row, at)
        self.records["Account"][aid] = row
        return aid

    def add_contact(
        self,
        key: str,
        account_id: str,
        name: str,
        email: str | None,
        title: str | None = None,
        at: dt.datetime | None = None,
    ) -> str:
        cid = make_id("003", key)
        row = {
            "Id": cid,
            "AccountId": account_id,
            "Name": name,
            "Email": email,
            "Title": title,
            "IsDeleted": False,
        }
        self._stamp(row, at)
        self.records["Contact"][cid] = row
        return cid

    def add_opportunity(
        self,
        key: str,
        account_id: str,
        name: str,
        amount: str | None,
        stage: str,
        close_date: dt.date,
        *,
        currency: str | None = None,
        at: dt.datetime | None = None,
    ) -> str:
        oid = make_id("006", key)
        row: dict[str, Any] = {
            "Id": oid,
            "AccountId": account_id,
            "Name": name,
            "Amount": None if amount is None else float(Decimal(amount)),
            "StageName": stage,
            "CloseDate": close_date.isoformat(),
            "IsDeleted": False,
            "CurrencyIsoCode": currency or self.corporate_currency,
        }
        self._derive_stage(row)
        self._stamp(row, at)
        self.records["Opportunity"][oid] = row
        return oid

    @staticmethod
    def _derive_stage(row: dict[str, Any]) -> None:
        stage = str(row.get("StageName") or "")
        row["IsClosed"] = stage in CLOSED
        row["IsWon"] = CLOSED.get(stage, False)

    def update(self, obj: str, record_id: str, **values: Any) -> None:
        """A change in the org: the values, a new SystemModstamp (and derived stage flags)."""
        row = self.records[obj][record_id]
        row.update(values)
        if obj == "Opportunity":
            self._derive_stage(row)
        self._stamp(row)

    def delete(self, obj: str, record_id: str, *, hard: bool = False) -> None:
        """Into the recycle bin (queryAll still shows it, IsDeleted), or gone for good."""
        if hard:
            del self.records[obj][record_id]
            return
        self.update(obj, record_id, IsDeleted=True)

    def expire_tokens(self) -> None:
        self.tokens.clear()

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    def issue_code(self, challenge: str, redirect_uri: str) -> str:
        """The admin's consent in the browser (seed tool): an authorization code."""
        code = secrets.token_urlsafe(16)
        self._codes[code] = (challenge, redirect_uri)
        return code

    # ---------------------------------------------------------------- the HTTP side
    def handle(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        self.requests.append(f"{request.method} {path}")
        if path == "/services/oauth2/token":
            return self._token(request)
        if not path.startswith("/services/data/v"):
            return httpx2.Response(404)
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if token not in self.tokens:
            return self._answer(401, [{"errorCode": "INVALID_SESSION_ID", "message": "expired"}])
        if self.fail_next:
            return self._answer(self.fail_next.pop(0), [{"errorCode": "SERVER_UNAVAILABLE"}])
        self.api_used += 1
        rest = path.split("/", 4)[4]  # after /services/data/vNN.0/
        try:
            return self._data(request, rest)
        except SoqlError as exc:
            return self._answer(400, [{"errorCode": "MALFORMED_QUERY", "message": str(exc)}])

    def _answer(self, status: int, body: Any = None) -> httpx2.Response:
        headers = {"Sforce-Limit-Info": f"api-usage={self.api_used}/{self.daily_limit}"}
        if body is None:
            return httpx2.Response(status, headers=headers)
        return httpx2.Response(status, json=body, headers=headers)

    def _token(self, request: httpx2.Request) -> httpx2.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        grant = form.get("grant_type")
        if form.get("client_id") != self.client_id:
            return httpx2.Response(400, json={"error": "invalid_client_id"})
        if grant == "client_credentials":
            if not secrets.compare_digest(form.get("client_secret", ""), self.client_secret):
                return httpx2.Response(
                    400,
                    json={"error": "invalid_client", "error_description": "invalid credentials"},
                )
        elif grant == "authorization_code":
            found = self._codes.pop(form.get("code", ""), None)
            verifier = form.get("code_verifier", "")
            digest = hashlib.sha256(verifier.encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if found is None or found != (challenge, form.get("redirect_uri")):
                return httpx2.Response(400, json={"error": "invalid_grant"})
        else:
            return httpx2.Response(400, json={"error": "unsupported_grant_type"})
        token = secrets.token_urlsafe(24)
        self.tokens.add(token)
        return httpx2.Response(
            200,
            json={
                "access_token": token,
                "instance_url": f"https://{request.url.host}",
                "token_type": "Bearer",
                "issued_at": str(int(self.clock().timestamp() * 1000)),
            },
        )

    def _data(self, request: httpx2.Request, rest: str) -> httpx2.Response:
        method = request.method
        if method == "GET" and rest in ("query", "queryAll", "tooling/query"):
            soql = request.url.params.get("q", "")
            return self._query(
                soql, include_deleted=rest == "queryAll", tooling=rest == "tooling/query"
            )
        if method == "GET" and rest.startswith("query/"):
            return self._page(rest.removeprefix("query/"))
        body = json.loads(request.content) if request.content else {}
        if method == "POST" and rest == "tooling/sobjects/CustomField":
            self.field_exists = True
            return self._answer(201, {"id": make_id("00N", "field"), "success": True})
        parts = rest.split("/")
        if parts[0] != "sobjects" or len(parts) < 2 or parts[1] not in OBJECTS:
            return self._answer(404, [{"errorCode": "NOT_FOUND"}])
        obj = parts[1]
        if method == "PATCH" and len(parts) == 4 and parts[2] == EXTERNAL_ID and obj == "Account":
            return self._upsert_account(parts[3], body)
        if method == "POST" and len(parts) == 2:
            return self._create(obj, body)
        if method == "PATCH" and len(parts) == 3 and parts[2] in self.records[obj]:
            self.update(obj, parts[2], **body)
            return self._answer(204)
        return self._answer(404, [{"errorCode": "NOT_FOUND"}])

    def _create(self, obj: str, body: dict[str, Any]) -> httpx2.Response:
        prefix = {"Account": "001", "Contact": "003", "Opportunity": "006"}.get(obj, "0Ps")
        rid = make_id(prefix, f"{obj}-{len(self.records[obj])}-{json.dumps(body, sort_keys=True)}")
        row = {"Id": rid, "IsDeleted": False, **body}
        if obj == "Contact":
            row["Name"] = " ".join(
                p
                for p in (body.get("Salutation"), body.get("FirstName"), body.get("LastName"))
                if p
            )
        if obj == "Opportunity":
            row.setdefault("CurrencyIsoCode", self.corporate_currency)
            self._derive_stage(row)
        self._stamp(row)
        self.records[obj][rid] = row
        return self._answer(201, {"id": rid, "success": True, "errors": []})

    def _upsert_account(self, code: str, body: dict[str, Any]) -> httpx2.Response:
        if not self.field_exists:
            return self._answer(404, [{"errorCode": "NOT_FOUND"}])
        for rid, row in self.records["Account"].items():
            if row.get(EXTERNAL_ID) == code:
                self.update("Account", rid, **body)
                return self._answer(200, {"id": rid, "success": True, "created": False})
        rid = make_id("001", f"upsert-{code}")
        row = {"Id": rid, "IsDeleted": False, EXTERNAL_ID: code, "OwnerId": None, **body}
        self._stamp(row)
        self.records["Account"][rid] = row
        return self._answer(201, {"id": rid, "success": True, "created": True})

    # ---------------------------------------------------------------- SOQL
    def _get(self, row: dict[str, Any], path: str) -> Any:
        head, _, tail = path.partition(".")
        if not tail:
            return row.get(head)
        parent = self._parent(row, head)
        return None if parent is None else self._get(parent, tail)

    def _parent(self, row: dict[str, Any], head: str) -> dict[str, Any] | None:
        if head == "Owner":
            return self.users.get(row.get("OwnerId") or "")
        if head == "Account":
            return self.records["Account"].get(row.get("AccountId") or "")
        embedded = row.get(head)  # e.g. PermissionSet.Profile
        return embedded if isinstance(embedded, dict) else None

    def _known(self, obj: str, name: str) -> bool:
        if name == "CurrencyIsoCode" and obj == "Opportunity" and not self.multi_currency:
            return False
        return self.field_exists or not name.endswith(EXTERNAL_ID)

    def _query(self, soql: str, *, include_deleted: bool, tooling: bool) -> httpx2.Response:
        m = _SELECT.match(" ".join(soql.split()))
        if m is None:
            raise SoqlError("not a query this fake understands")
        obj, fields = m["obj"], [f.strip() for f in m["fields"].split(",")]
        if tooling:
            found = [{"Id": make_id("00N", "field")}] if self.field_exists else []
            return self._answer(200, {"totalSize": len(found), "done": True, "records": found})
        if obj not in OBJECTS:
            raise SoqlError(f"object {obj}")
        conditions = _split_and(m["where"]) if m["where"] else []
        names = [f for f in fields if f != "COUNT()"] + [c.split(" ")[0] for c in conditions]
        for name in names:
            if not self._known(obj, name):
                return self._answer(400, [{"errorCode": "INVALID_FIELD", "message": name}])
        rows = [
            r
            for r in self.records[obj].values()
            if (include_deleted or not r.get("IsDeleted"))
            and all(self._matches(r, c) for c in conditions)
        ]
        rows.sort(key=lambda r: (r.get("SystemModstamp", ""), r["Id"]))
        if m["limit"]:
            rows = rows[: int(m["limit"])]
        if fields == ["COUNT()"]:
            return self._answer(200, {"totalSize": len(rows), "done": True, "records": []})
        shaped = [self._shape(obj, r, fields) for r in rows]
        locator = secrets.token_hex(6)
        self._cursors[locator] = shaped
        return self._page(f"{locator}-0")

    def _page(self, ref: str) -> httpx2.Response:
        locator, _, start_s = ref.rpartition("-")
        rows = self._cursors.get(locator)
        if rows is None or not start_s.isdecimal():
            return self._answer(400, [{"errorCode": "INVALID_QUERY_LOCATOR"}])
        start = int(start_s)
        number = start // self.page_size + 1
        if self.fail_page is not None and number == self.fail_page:
            return self._answer(500, [{"errorCode": "SERVER_UNAVAILABLE"}])
        page = rows[start : start + self.page_size]
        end = start + len(page)
        body: dict[str, Any] = {"totalSize": len(rows), "done": end >= len(rows), "records": page}
        if end < len(rows):
            body["nextRecordsUrl"] = f"/services/data/v68.0/query/{locator}-{end}"
        return self._answer(200, body)

    def _matches(self, row: dict[str, Any], condition: str) -> bool:
        m = _COND.match(condition)
        if m is None:
            raise SoqlError(f"condition {condition!r}")
        got, want = self._get(row, m["field"]), _value(m["value"])
        if isinstance(want, dt.datetime):
            got = dt.datetime.strptime(got, "%Y-%m-%dT%H:%M:%S.%f%z") if got else None
        match m["op"]:
            case "=":
                return bool(got == want)
            case "!=":
                return bool(got != want)
            case ">=":
                return got is not None and got >= want
            case _:
                return got in want

    def _shape(self, obj: str, row: dict[str, Any], fields: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {"attributes": {"type": obj}}
        for f in fields:
            head, _, tail = f.partition(".")
            if not tail:
                out[head] = row.get(head)
                continue
            value = self._get(row, f)
            parent = self._parent(row, head)
            if parent is None:
                out[head] = None
            else:
                out.setdefault(head, {"attributes": {"type": head}})[tail] = value
        return out

    # ---------------------------------------------------------------- the corpus seed
    @classmethod
    def from_seed(
        cls,
        today: dt.date,
        *,
        seed_file: Path = SEED_FILE,
        multi_currency: bool = True,
        **kwargs: Any,
    ) -> FakeSalesforce:
        """The demo org of corpus/crm/salesforce_seed.json, every date moved by whole weeks
        to `today`. SystemModstamps are fixed (06:00 UTC on the moved as-of day), so two fakes
        built on the same day hold identical data (the dev worker builds one per run)."""
        seed = json.loads(seed_file.read_text(encoding="utf-8"))
        as_of = dt.date.fromisoformat(seed["as_of_date"])
        shift = dt.timedelta(days=whole_weeks(as_of, today))
        loaded = dt.datetime.combine(as_of + shift, dt.time(6, 0), tzinfo=dt.UTC)
        org = cls(multi_currency=multi_currency, clock=lambda: loaded, **kwargs)
        ids: dict[str, str] = {}
        for a in seed["accounts"]:
            owner = org.add_user(a["owner"]["email"], a["owner"]["name"], a["owner"]["email"])
            ids[a["key"]] = org.add_account(
                a["key"],
                a["name"],
                code=a[seed["external_id_field"]],
                owner_id=owner,
                rating=a["rating"],
                account_type=a["type"],
            )
        for c in seed["contacts"]:
            name = " ".join(p for p in (c["salutation"], c["first_name"], c["last_name"]) if p)
            org.add_contact(c["key"], ids[c["account"]], name, c["email"], c["title"])
        for o in seed["opportunities"]:
            org.add_opportunity(
                o["key"],
                ids[o["account"]],
                o["name"],
                o["amount"],
                o["stage"],
                dt.date.fromisoformat(o["close_date"]) + shift,
                currency=o["currency"],
            )
        return org
