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
            # 6.6c: a create answers 201 (a company, an invitation, the first admin, a client).
            # 6.6d: "Forgot password?" answers 202 (the work runs after the response).
            ok = (
                responses.get("200")
                or responses.get("201")
                or responses.get("202")
                or responses.get("204")
                or redirect
            )
            assert ok, f"{method.upper()} {path}"
            for code in redirect:
                assert responses[code].get("description"), f"{method.upper()} {path} {code}"
            for code in ("200", "201", "202"):
                if code in op["responses"]:
                    schema = op["responses"][code]["content"]["application/json"]["schema"]
                    assert schema, f"{method.upper()} {path} has no response schema"


def test_schema_names_are_unique_and_short() -> None:
    """Two Pydantic models with the same class name in different modules make FastAPI rename
    BOTH to `cashflow__api__x__Name`, which silently removes `Name` from the frontend's types
    (3.7: a second `DecisionOut` broke the web build). Give every API model its own name."""
    names = openapi_export.build()["components"]["schemas"]
    clashes = sorted(n for n in names if "__" in n)
    assert not clashes, f"rename these API models so each name is unique: {clashes}"
