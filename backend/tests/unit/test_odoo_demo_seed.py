"""The Odoo demo data (`cashflow.connectors.odoo.demo_seed`, used by `make odoo-seed` and the
EKS seed Job, 6.6) against a small in-memory Odoo speaking JSON-2: the corpus goes in once, a
second run adds nothing, payments follow the corpus, and a wrong total is caught. The real
Odoo 19 run is `make odoo-init-test` + the contract suite (tests/contract)."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from cashflow.connectors.odoo import demo_seed
from cashflow.connectors.odoo.client import OdooClient

Domain = list[list[Any]]


class FakeOdoo:
    """Records per model; domains with `=` / `like` only (what the seed uses)."""

    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {
            "res.country": [{"id": 1, "code": "AE"}],
            "res.currency": [{"id": 2, "name": "AED"}],
            "account.payment.term": [{"id": 3, "name": "30 Days"}],
        }
        self.next_id = 100
        self.creates: dict[str, int] = {}
        self.headers: list[httpx2.Headers] = []
        self.wrong_total: str | None = None

    def _match(self, row: dict[str, Any], domain: Domain) -> bool:
        for field, op, value in domain:
            have = row.get(field)
            if op == "=" and have != value:
                return False
            if op == "like" and not (isinstance(have, str) and value in have):
                return False
        return True

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.headers.append(request.headers)
        _, _, model, method = request.url.path.rsplit("/", 3)
        body: dict[str, Any] = json.loads(request.content or b"{}")
        rows = self.rows.setdefault(model, [])
        if method == "search_read":
            found = [r for r in rows if self._match(r, body["domain"])]
            return httpx2.Response(
                200, json=[{f: r.get(f) for f in body["fields"]} | {"id": r["id"]} for r in found]
            )
        if method == "create":
            ids = []
            for vals in body["vals_list"]:
                self.next_id += 1
                ids.append(self.next_id)
                rows.append(
                    {"id": self.next_id, **vals, "state": "draft", "payment_state": "not_paid"}
                )
            self.creates[model] = self.creates.get(model, 0) + len(ids)
            return httpx2.Response(200, json=ids)
        if method == "write":
            for r in rows:
                if r["id"] in body["ids"]:
                    r.update(body["vals"])
            return httpx2.Response(200, json=True)
        if method == "action_post":
            for r in rows:
                if r["id"] in body["ids"]:
                    lines = r["invoice_line_ids"]
                    r["state"] = "posted"
                    r["amount_total"] = round(
                        sum(ln[2]["quantity"] * ln[2]["price_unit"] for ln in lines), 2
                    )
                    if r.get("name") == self.wrong_total:
                        r["amount_total"] += 1
            return httpx2.Response(200, json=True)
        if method == "action_create_payments":
            (move_id,) = body["context"]["active_ids"]
            for r in self.rows["account.move"]:
                if r["id"] == move_id:
                    r["payment_state"] = "paid"
            return httpx2.Response(200, json={"res_id": 1})
        return httpx2.Response(404, json={"name": "werkzeug.exceptions.NotFound"})

    def client(self) -> OdooClient:
        return OdooClient(
            "http://odoo.test",
            "rimalcrest",
            "seed-key",
            transport=httpx2.MockTransport(self.handler),
        )


async def test_the_corpus_goes_in_once_and_matches_total_by_total() -> None:
    master, invoices = demo_seed.corpus_inputs()
    odoo = FakeOdoo()
    client = odoo.client()
    try:
        first = await demo_seed.seed_odoo(client, master, invoices)
        again = await demo_seed.seed_odoo(client, master, invoices)
    finally:
        await client.aclose()
    paid = sum(i["status_label"] == "paid" for i in invoices)
    assert (first.customers, first.customers_new) == (
        len(master["customers"]),
        len(master["customers"]),
    )
    assert first.contacts_new == len(master["contacts"])
    assert (first.invoices, first.invoices_new, first.payments_new) == (
        len(invoices),
        len(invoices),
        paid,
    )
    assert (again.customers_new, again.contacts_new, again.invoices_new, again.payments_new) == (
        0,
        0,
        0,
        0,
    )
    assert again.states == first.states == {"paid": paid, "not_paid": len(invoices) - paid}
    # The admin's key and the database on every call (JSON-2), nothing else.
    assert {h["authorization"] for h in odoo.headers} == {"bearer seed-key"}
    assert {h["x-odoo-database"] for h in odoo.headers} == {"rimalcrest"}


async def test_a_total_that_differs_from_the_corpus_stops_the_seed() -> None:
    master, invoices = demo_seed.corpus_inputs()
    odoo = FakeOdoo()
    odoo.wrong_total = invoices[0]["invoice_number"]
    client = odoo.client()
    try:
        with pytest.raises(demo_seed.SeedCheckError, match=invoices[0]["invoice_number"]):
            await demo_seed.seed_odoo(client, master, invoices)
    finally:
        await client.aclose()


def test_the_environment_wins_over_the_env_file(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("ODOO_DB=from_file\nODOO_URL=\n", encoding="utf-8")
    monkeypatch.delenv("ODOO_DB", raising=False)
    monkeypatch.delenv("ODOO_URL", raising=False)
    assert demo_seed.env_value("ODOO_DB", env_file) == "from_file"
    assert demo_seed.env_value("ODOO_URL", env_file) == ""
    monkeypatch.setenv("ODOO_DB", "from_env")
    assert demo_seed.env_value("ODOO_DB", env_file) == "from_env"
