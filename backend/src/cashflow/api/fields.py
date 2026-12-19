"""Request field types shared by the routes (P1-08, fix list of 19 Dec 2026).

Values people *paste* (setup tokens, API keys, OAuth client ids and secrets, invite and reset
tokens) are trimmed of surrounding whitespace before validation: in the 19 Dec live test the
platform setup token copied from the AWS console carried a hidden trailing space and was
refused. Passwords are never trimmed (a space may be part of one).
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator, SecretStr


def _strip(value: Any) -> Any:
    """Strip str values (a SecretStr's inner value too); leave anything else to validation."""
    if isinstance(value, SecretStr):
        return SecretStr(value.get_secret_value().strip())
    if isinstance(value, str):
        return value.strip()
    return value


TrimmedStr = Annotated[str, BeforeValidator(_strip)]
TrimmedSecret = Annotated[SecretStr, BeforeValidator(_strip)]
