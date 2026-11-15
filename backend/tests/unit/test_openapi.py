"""The frontend's generated client is built from a committed OpenAPI file: it must match."""

from __future__ import annotations

from cashflow.api import openapi_export


def test_committed_openapi_matches_the_code() -> None:
    committed = openapi_export.OUT.read_text(encoding="utf-8")
    assert committed == openapi_export.render(), "run `make openapi` and commit the result"


def test_every_api_route_has_a_documented_response() -> None:
    doc = openapi_export.build()
    for path, methods in doc["paths"].items():
        if not path.startswith("/api/v1/"):
            continue
        for method, op in methods.items():
            ok = op["responses"].get("200") or op["responses"].get("204")
            assert ok is not None, f"{method.upper()} {path}"
            if "200" in op["responses"]:
                schema = op["responses"]["200"]["content"]["application/json"]["schema"]
                assert schema, f"{method.upper()} {path} has no response schema"
