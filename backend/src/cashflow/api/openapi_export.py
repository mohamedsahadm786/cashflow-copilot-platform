"""Write the API's OpenAPI document, for the frontend's generated client (BLUEPRINT 11.1).

    make openapi        → frontend/src/api/openapi.json → frontend/src/api/schema.ts

Building the document needs no database, Redis or real secrets: the app is created with
throwaway settings (a temporary key pair), and `app.openapi()` only reads the routes and
models. A backend test fails when the committed file no longer matches the code, so an API
change can't reach the frontend without its types changing too.
"""

from __future__ import annotations

import base64
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from cashflow.auth.keys import generate_key_files
from cashflow.config import REPO_ROOT, Settings
from cashflow.main import create_app

OUT = REPO_ROOT / "frontend" / "src" / "api" / "openapi.json"


def build() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="cashflow-openapi-") as keys:
        generate_key_files(Path(keys) / "jwt.pem", Path(keys) / "jwt.pub")
        settings = Settings.model_validate(
            {
                "app_env": "test",
                "database_url": "postgresql+asyncpg://u:p@localhost:5433/x",
                "redis_url": "redis://localhost:6379/0",
                "s3_bucket": "x",
                "s3_access_key": "x",
                "s3_secret_key": "x",
                "local_master_key": base64.b64encode(bytes(32)).decode(),
                "jwt_private_key_path": str(Path(keys) / "jwt.pem"),
                "jwt_public_key_path": str(Path(keys) / "jwt.pub"),
                # The laptop .env may point at a collector: an export never traces (2.5).
                "otel_exporter_otlp_endpoint": None,
            }
        )
        return create_app(settings).openapi()


def render() -> str:
    return json.dumps(build(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
