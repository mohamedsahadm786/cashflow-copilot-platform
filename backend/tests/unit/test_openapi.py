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
            responses = op["responses"]
            # A browser navigation (SSO, 2.7) answers with a documented redirect instead.
            redirect = [code for code in responses if code.startswith("3")]
            ok = responses.get("200") or responses.get("204") or redirect
            assert ok, f"{method.upper()} {path}"
            for code in redirect:
                assert responses[code].get("description"), f"{method.upper()} {path} {code}"
            if "200" in op["responses"]:
                schema = op["responses"]["200"]["content"]["application/json"]["schema"]
                assert schema, f"{method.upper()} {path} has no response schema"
