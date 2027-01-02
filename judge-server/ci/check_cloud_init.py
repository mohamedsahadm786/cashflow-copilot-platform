# ruff: noqa: T201
"""The boot file rendered as Terraform would: valid YAML, the agent inside intact, under the
16 KB limit AWS puts on user data."""

from __future__ import annotations

import base64
import re
import sys
from pathlib import Path

import yaml  # type: ignore[import-untyped]

JS = Path(__file__).resolve().parents[1]
text = (JS / "infra/cloud-init.yaml.tftpl").read_text(encoding="utf-8")
agent = (JS / "host/agent.py").read_bytes()
values = {"agent_b64": base64.b64encode(agent).decode(), "ops_bucket": "cashflow-judge-server-ops-123456789012",
          "region": "eu-north-1"}  # fmt: skip
out = re.sub(r"\$\{(\w+)\}", lambda m: values[m[1]], text)
doc = yaml.safe_load(out)
files = {f["path"]: f for f in doc["write_files"]}
if base64.b64decode(files["/opt/judge-agent/agent.py"]["content"]) != agent:
    sys.exit("the agent is not intact in the boot file")
if len(out.encode()) > 16384:
    sys.exit(f"user data is {len(out.encode())} bytes: the limit is 16384")
print(f"cloud-init: valid, {len(out.encode())} of 16384 bytes, {len(files)} files")
