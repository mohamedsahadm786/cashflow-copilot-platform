"""Load the demo CRM into a real Salesforce org: a laptop tool (phase 4.0).

    make sf-seed DOMAIN=<my-domain>.my.salesforce.com            (prints the plan only)
    make sf-seed DOMAIN=<my-domain>.my.salesforce.com YES=1      (writes it)

What it writes (from `corpus/crm/salesforce_seed.json`, every date moved by the whole weeks
between its `as_of_date` and today in the UAE, so the demo's cases hold on the day you seed):
1. the External ID field `Account.Cashflow_Customer_Code__c` (Text 64, External ID, unique)
   through the Tooling API, if missing, and field access to it for the System Administrator
   profile (read + edit) and the integration permission set `Cashflow_CRM_Read` (read only).
   If the org refuses, the exact clicks are printed and the tool stops (nothing else can be
   linked without the field);
2. the 11 accounts: the 10 customers **upserted by the External ID** (`PATCH
   /sobjects/Account/Cashflow_Customer_Code__c/<code>`), the prospect by name;
3. their contacts (looked up by account + email) and the 15 opportunities (by account +
   name): created when missing, updated otherwise. Running it again changes nothing new
   except moving the dates to today.
A single-currency org can't hold the USD deal's currency: it is written in the org's
currency and the tool says the `not_aed` case can't be shown there.

**Login: OAuth 2.0 web-server flow with PKCE as the org's admin** (the *seeding* External
Client App, `SF_SEED_CLIENT_ID`, callback `http://localhost:8719/callback`): the browser
opens, the admin logs in and allows it, one callback is accepted (state checked, 5 minutes
at most), the code is exchanged with the PKCE verifier. The access token is used for this run
only: **never stored, never printed**. Without `--yes` the tool only prints the plan and
never opens the browser.

Account owners in the seed (three Rimalcrest salespeople) are not created: a Developer
Edition org has two Salesforce licences. Every seeded account is owned by the admin who runs
this; the fake org of the tests and `fake://corpus` has the three owners.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import json
import secrets
import sys
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2

from cashflow.auth.oidc import pkce_challenge, random_value
from cashflow.config import load_settings
from cashflow.connectors.base import ConnectorError
from cashflow.connectors.salesforce.client import API_VERSION, TIMEOUT, clean_domain, error_code
from cashflow.connectors.salesforce.fake import SEED_FILE, whole_weeks
from cashflow.crm.holds import uae_today

PORT = 8719
REDIRECT_URI = f"http://localhost:{PORT}/callback"
CALLBACK_TIMEOUT_S = 300.0
FIELD = "Cashflow_Customer_Code__c"
PERMISSION_SET = "Cashflow_CRM_Read"
CLICKS_FIELD = f"""
Create the field by hand (2 minutes), then run make sf-seed again:
  Setup (gear, top right) -> Object Manager -> Account -> Fields & Relationships -> New
  -> Data Type: Text -> Next
  -> Field Label: Cashflow Customer Code; Length: 64; Field Name: Cashflow_Customer_Code
     (Salesforce adds __c: {FIELD})
  -> tick "Unique" (case insensitive) and "External ID" -> Next
  -> Field-Level Security: Visible for "System Administrator" (and the integration user's
     profile) -> Next -> Save
  -> Setup -> Permission Sets -> {PERMISSION_SET} -> Object Settings -> Accounts -> Edit
     -> Field Permissions: Cashflow Customer Code: Read Access -> Save
"""


class SeedError(Exception):
    """The seed stopped; the message is for the operator (no token in it)."""


# ---------------------------------------------------------------- the plan
@dataclass(frozen=True)
class Plan:
    shift_days: int
    seed: dict[str, Any]

    def close_date(self, opportunity: dict[str, Any]) -> dt.date:
        return dt.date.fromisoformat(opportunity["close_date"]) + dt.timedelta(self.shift_days)


def plan(today: dt.date, seed_file: Path = SEED_FILE) -> Plan:
    seed = json.loads(seed_file.read_text(encoding="utf-8"))
    return Plan(whole_weeks(dt.date.fromisoformat(seed["as_of_date"]), today), seed)


def describe(p: Plan, today: dt.date) -> list[str]:
    s = p.seed
    lines = [
        f"today (UAE) {today}; seed dates moved by {p.shift_days} days ({p.shift_days // 7} weeks)",
        f"field   Account.{FIELD} (Text 64, External ID, unique) if missing + field access",
        f"accounts       {len(s['accounts'])} (10 customers upserted by {FIELD}, 1 prospect)",
        f"contacts       {len(s['contacts'])}",
        f"opportunities  {len(s['opportunities'])}:",
    ]
    for o in s["opportunities"]:
        if o["case"] != "none":
            lines.append(
                f"  {o['case']:9} {o['currency']} {float(o['amount']):>12,.2f}  "
                f"{o['stage']:22} closes {p.close_date(o)}  {o['name']}"
            )
    lines.append(f"  ... and {sum(o['case'] == 'none' for o in s['opportunities'])} others")
    return lines


# ---------------------------------------------------------------- the admin's API
def soql_text(value: str) -> str:
    """A quoted SOQL string literal."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


class AdminApi:
    """The admin's access token for one run: in memory only."""

    def __init__(
        self,
        instance_url: str,
        token: str,
        *,
        api_version: str = API_VERSION,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx2.AsyncClient(
            base_url=f"{instance_url.rstrip('/')}/services/data/{api_version}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=TIMEOUT,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def call(self, method: str, path: str, **kwargs: Any) -> tuple[int, Any]:
        """(status, body). Raises SeedError for a 401 (the login is gone) or a 5xx."""
        response = await self._http.request(method, path, **kwargs)
        if response.status_code == 401 or response.status_code >= 500:
            raise SeedError(f"{method} {path}: HTTP {response.status_code} {error_code(response)}")
        body = response.json() if response.content else None
        return response.status_code, body

    async def query(self, soql: str, *, tooling: bool = False) -> list[dict[str, Any]] | None:
        """The records, or None when the org refuses the query (e.g. INVALID_FIELD)."""
        status, body = await self.call(
            "GET", "/tooling/query" if tooling else "/query", params={"q": soql}
        )
        return list(body.get("records", [])) if status == 200 else None

    async def first_id(self, soql: str) -> str | None:
        rows = await self.query(soql)
        return str(rows[0]["Id"]) if rows else None


@dataclass
class SeedReport:
    field_created: bool = False
    field_access: list[str] = field(default_factory=list)
    created: dict[str, int] = field(
        default_factory=lambda: {"Account": 0, "Contact": 0, "Opportunity": 0}
    )
    updated: dict[str, int] = field(
        default_factory=lambda: {"Account": 0, "Contact": 0, "Opportunity": 0}
    )
    multi_currency: bool = False
    currency: str | None = None
    warnings: list[str] = field(default_factory=list)


async def _write(
    api: AdminApi, obj: str, record_id: str | None, body: dict[str, Any], report: SeedReport
) -> str:
    if record_id is None:
        status, answer = await api.call("POST", f"/sobjects/{obj}", json=body)
        if status != 201:
            raise SeedError(f"create {obj}: HTTP {status} {_code(answer)}")
        report.created[obj] += 1
        return str(answer["id"])
    status, answer = await api.call("PATCH", f"/sobjects/{obj}/{record_id}", json=body)
    if status != 204:
        raise SeedError(f"update {obj}: HTTP {status} {_code(answer)}")
    report.updated[obj] += 1
    return record_id


def _code(body: Any) -> str:
    if isinstance(body, list) and body and isinstance(body[0], dict):
        return str(body[0].get("errorCode", ""))
    return ""


async def ensure_field(api: AdminApi, report: SeedReport) -> None:
    found = await api.query(
        "SELECT Id FROM CustomField WHERE DeveloperName = 'Cashflow_Customer_Code'"
        " AND TableEnumOrId = 'Account'",
        tooling=True,
    )
    if not found:
        status, body = await api.call(
            "POST",
            "/tooling/sobjects/CustomField",
            json={
                "FullName": f"Account.{FIELD}",
                "Metadata": {
                    "label": "Cashflow Customer Code",
                    "type": "Text",
                    "length": 64,
                    "externalId": True,
                    "unique": True,
                    "caseSensitive": False,
                    "required": False,
                    "description": "Cashflow Copilot customer code: links this account.",
                },
            },
        )
        if status != 201:
            raise SeedError(f"the org refused to create the field ({_code(body)}).{CLICKS_FIELD}")
        report.field_created = True
    for label, soql, edit in (
        (
            "System Administrator",
            "SELECT Id FROM PermissionSet WHERE IsOwnedByProfile = true"
            " AND Profile.Name = 'System Administrator'",
            True,
        ),
        (PERMISSION_SET, f"SELECT Id FROM PermissionSet WHERE Name = '{PERMISSION_SET}'", False),
    ):
        parent = await api.first_id(soql)
        if parent is None:
            report.warnings.append(f"no permission set {label!r}: give it field access by hand")
            continue
        has = await api.first_id(
            f"SELECT Id FROM FieldPermissions WHERE ParentId = {soql_text(parent)}"
            f" AND Field = 'Account.{FIELD}'"
        )
        if has is None:
            status, body = await api.call(
                "POST",
                "/sobjects/FieldPermissions",
                json={
                    "ParentId": parent,
                    "SobjectType": "Account",
                    "Field": f"Account.{FIELD}",
                    "PermissionsRead": True,
                    "PermissionsEdit": edit,
                },
            )
            if status != 201:
                report.warnings.append(f"field access for {label!r} refused ({_code(body)})")
                continue
        report.field_access.append(label)


async def detect_currency(api: AdminApi, report: SeedReport) -> None:
    report.multi_currency = (
        await api.query("SELECT Id FROM Opportunity WHERE CurrencyIsoCode != null LIMIT 1")
        is not None
    )
    rows = await api.query("SELECT DefaultCurrencyIsoCode FROM Organization")
    value = rows[0].get("DefaultCurrencyIsoCode") if rows else None
    report.currency = str(value) if value else None
    if report.currency is None and not report.multi_currency:
        # 4.0 open finding (Demo 4, 2 Dec 2026): "unknown, not AED" read as if the org were
        # in another currency; the API just doesn't say. The connector's CURRENCY covers it.
        report.warnings.append(
            "this org has one currency and the API can't report it: connect with CURRENCY=AED"
            " (make crm-connect TENANT=... DOMAIN=... CURRENCY=AED) if that currency is AED;"
            " otherwise every deal will be a 'check the deal currency' task"
        )
    elif report.currency != "AED":
        report.warnings.append(
            f"the org's currency is {report.currency or 'unknown'}, not AED: every deal will be "
            "a 'check the deal currency' task. Setup -> Company Information -> Edit -> "
            "Currency Locale: English (United Arab Emirates), then seed again"
        )
    if not report.multi_currency:
        report.warnings.append(
            "one currency in this org: the USD deal is written in the org's currency, so the "
            "not_aed case can't be shown here (it is in the tests and in fake://corpus)"
        )


async def run_seed(api: AdminApi, p: Plan) -> SeedReport:
    report = SeedReport()
    await ensure_field(api, report)
    await detect_currency(api, report)
    seed = p.seed
    ids: dict[str, str] = {}
    for a in seed["accounts"]:
        body = {"Name": a["name"], "Rating": a["rating"], "Type": a["type"]}
        code = a[FIELD]
        if code is not None:
            status, answer = await api.call("PATCH", f"/sobjects/Account/{FIELD}/{code}", json=body)
            if status not in (200, 201):
                raise SeedError(f"upsert account {code}: HTTP {status} {_code(answer)}")
            (report.created if status == 201 else report.updated)["Account"] += 1
            ids[a["key"]] = str(answer["id"])
        else:
            found = await api.first_id(
                f"SELECT Id FROM Account WHERE Name = {soql_text(a['name'])} AND {FIELD} = null"
            )
            ids[a["key"]] = await _write(api, "Account", found, body, report)
    for c in seed["contacts"]:
        account = ids[c["account"]]
        found = await api.first_id(
            f"SELECT Id FROM Contact WHERE AccountId = {soql_text(account)}"
            f" AND Email = {soql_text(c['email'])}"
        )
        body = {
            "AccountId": account,
            "FirstName": c["first_name"],
            "LastName": c["last_name"],
            "Email": c["email"],
            "Title": c["title"],
        }
        if c["salutation"]:
            body["Salutation"] = c["salutation"]
        await _write(api, "Contact", found, body, report)
    for o in seed["opportunities"]:
        account = ids[o["account"]]
        found = await api.first_id(
            f"SELECT Id FROM Opportunity WHERE AccountId = {soql_text(account)}"
            f" AND Name = {soql_text(o['name'])}"
        )
        body = {
            "AccountId": account,
            "Name": o["name"],
            "Amount": float(o["amount"]),
            "StageName": o["stage"],
            "CloseDate": p.close_date(o).isoformat(),
        }
        if report.multi_currency:
            body["CurrencyIsoCode"] = o["currency"]
        await _write(api, "Opportunity", found, body, report)
    return report


# ---------------------------------------------------------------- the admin's login
async def login(
    domain: str,
    client_id: str,
    client_secret: str | None,
    *,
    open_browser: Callable[[str], object],
    transport: httpx2.AsyncBaseTransport | None = None,
    timeout_s: float = CALLBACK_TIMEOUT_S,
) -> tuple[str, str]:
    """(instance_url, access token) after the admin's consent in the browser."""
    state, verifier = random_value(), random_value()
    answer: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            for _ in range(100):
                if await asyncio.wait_for(reader.readline(), 10) in (b"\r\n", b"\n", b""):
                    break
            parts = line.decode("latin-1").split()
            target = urlsplit(parts[1]) if len(parts) >= 2 and parts[0] == "GET" else None
            ok = target is not None and target.path == "/callback" and not answer.done()
            if ok and target is not None:
                answer.set_result({k: v[0] for k, v in parse_qs(target.query).items()})
            text = "Cashflow Copilot received the answer. You can close this tab." if ok else "No."
            body = f"<!doctype html><meta charset=utf-8><p>{text}</p>".encode()
            writer.write(
                f"HTTP/1.1 {200 if ok else 404} OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        except (TimeoutError, ConnectionError, UnicodeDecodeError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()

    server = await asyncio.start_server(handle, "localhost", PORT)
    try:
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "scope": "api",
            "state": state,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
            "prompt": "login consent",
        }
        open_browser(f"https://{domain}/services/oauth2/authorize?{urlencode(params)}")
        try:
            got = await asyncio.wait_for(answer, timeout_s)
        except TimeoutError:
            raise SeedError(f"no answer from the browser in {timeout_s:.0f} s") from None
    finally:
        server.close()
        await server.wait_closed()
    if "error" in got:
        raise SeedError("Salesforce refused the login (see the browser)")
    if not secrets.compare_digest(got.get("state", ""), state) or not got.get("code"):
        raise SeedError("the callback's state does not match: refused")
    return await exchange(
        domain, client_id, client_secret, got["code"], verifier, transport=transport
    )


async def exchange(
    domain: str,
    client_id: str,
    client_secret: str | None,
    code: str,
    verifier: str,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> tuple[str, str]:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "code_verifier": verifier,
    }
    if client_secret:
        form["client_secret"] = client_secret
    async with httpx2.AsyncClient(timeout=TIMEOUT, transport=transport) as http:
        response = await http.post(f"https://{domain}/services/oauth2/token", data=form)
    if response.status_code != 200:
        raise SeedError(
            f"the code exchange failed: HTTP {response.status_code} {error_code(response)}"
        )
    body = response.json()
    token, instance = body.get("access_token"), body.get("instance_url")
    host = urlsplit(str(instance)).hostname or ""
    if not isinstance(token, str) or not token or not host.endswith(".salesforce.com"):
        raise SeedError("the token answer is not what Salesforce sends")
    return f"https://{host}", token


# ---------------------------------------------------------------- the command line
async def _main(args: argparse.Namespace) -> int:
    today = uae_today()
    p = plan(today)
    try:
        domain = clean_domain(args.domain)
    except ConnectorError as exc:
        print(f"not seeded: {exc}")
        return 1
    print(f"Seed plan for {domain}:")
    print("\n".join(f"  {line}" for line in describe(p, today)))
    if not args.yes:
        print("Nothing written. Run again with --yes (make sf-seed DOMAIN=... YES=1) to write it.")
        return 0
    settings = load_settings()
    if not settings.sf_seed_client_id:
        print(
            "SF_SEED_CLIENT_ID must be set in .env (the seeding app: docs/runbooks/salesforce.md)"
        )
        return 1
    secret = settings.sf_seed_client_secret
    try:
        instance, token = await login(
            domain,
            settings.sf_seed_client_id,
            secret.get_secret_value() if secret else None,
            open_browser=_open_browser,
        )
        api = AdminApi(instance, token)
        try:
            report = await run_seed(api, p)
        finally:
            await api.aclose()
    except SeedError as exc:
        print(f"not seeded: {exc}")
        return 1
    print(
        f"field: {'created' if report.field_created else 'already there'}; access for "
        f"{', '.join(report.field_access) or 'nobody (see the warnings)'}"
    )
    for obj in ("Account", "Contact", "Opportunity"):
        print(f"{obj:12} created {report.created[obj]}, updated {report.updated[obj]}")
    for w in report.warnings:
        print(f"WARNING {w}")
    print("next: make crm-connect TENANT=rimalcrest DOMAIN=... then make crm-sync TENANT=...")
    return 0


def _open_browser(url: str) -> None:
    print("Opening the browser for the Salesforce login. If it doesn't open, visit:")
    print(url)
    webbrowser.open(url)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--domain", required=True)
    parser.add_argument("--yes", action="store_true", help="write to the org (else: plan only)")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
