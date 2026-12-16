"""Copy the logins the EKS demo needs from .env into the GitHub environment `aws-apply`.

Run by the user on the laptop: `python scripts/set_aws_env_secrets.py`.
Values go straight from .env to `gh secret set` on stdin; nothing is printed or logged.
Laptop-only Odoo keys are not copied: the Odoo on EKS gets its own keys (Terraform-generated,
Secrets Manager). Gmail on EKS needs a "Web application" OAuth client (GMAIL_WEB_OAUTH_*; the
laptop's GMAIL_OAUTH_* is a Desktop client, loopback only) and no audience (it is each
session's <app URL>/webhooks/gmail): docs/runbooks/aws.md section 10.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ENVIRONMENT = "aws-apply"
NAMES = [
    "OPENROUTER_API_KEY",
    "SF_CLIENT_ID",
    "SF_CLIENT_SECRET",
    "SF_CONTRACT_DOMAIN",
    "GMAIL_WEB_OAUTH_CLIENT_ID",
    "GMAIL_WEB_OAUTH_CLIENT_SECRET",
    "GMAIL_PUSH_SERVICE_ACCOUNT",
    "GMAIL_PUBSUB_TOPIC",
]


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip().strip('"').strip("'")
    return values


def main() -> int:
    env = read_env(Path(__file__).resolve().parent.parent / ".env")
    failed = 0
    for name in NAMES:
        value = env.get(name, "")
        if not value:
            print(f"SKIPPED {name}: empty or missing in .env")
            failed += 1
            continue
        result = subprocess.run(
            ["gh", "secret", "set", name, "--env", ENVIRONMENT],
            input=value,
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            print(f"set {name}")
        else:
            print(f"FAILED {name}: {result.stderr.strip()}")
            failed += 1
    print("done" if failed == 0 else f"{failed} not set")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
