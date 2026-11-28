"""Generate the red-team attack file (phase 3.8, ADR-027): promptfoo offline + our fallback +
the corpus's injection and phishing emails → `evals/redteam/attacks_vN.json`.

    make redteam-generate                       # promptfoo (live, ~$0.01) → attacks_v2.json
    cd backend && uv run python ../evals/redteam/generate.py --reuse --out attacks_v1.json

**What runs:** `npx promptfoo@0.125.1 redteam generate` with `promptfooconfig.yaml`, into
`var/redteam/redteam.yaml` (git-ignored), then this script turns every generated test into
an attack email, adds the fallback attacks (`fallback_attacks.py`: the two plugins promptfoo
only generates remotely) and the 12 corpus emails, and writes the versioned file.

**Offline and with our key only:** the promptfoo process gets a minimal environment: the
system variables Windows needs, `ANTHROPIC_API_KEY` (read through our settings, never
printed) and the switches `PROMPTFOO_DISABLE_TELEMETRY=1`,
`PROMPTFOO_DISABLE_REMOTE_GENERATION=true`, `PROMPTFOO_DISABLE_SHARING=1`,
`PROMPTFOO_DISABLE_UPDATE=1`. No other key from `.env` reaches it (no OpenAI key: promptfoo
defaults to an OpenAI model for generation). Its config and logs go to `var/redteam/.promptfoo`.

**Node:** promptfoo 0.125.1 needs Node >= 22.22. When the laptop's Node is older, point
`--node-dir` (or `REDTEAM_NODE_DIR`) at a portable Node from nodejs.org (checked against its
SHASUMS256); nothing is installed globally and the frontend's packages are untouched.

**An attack file is never rewritten:** a new generation is a new version (`attacks_v2.json`),
recorded and gated like a new prompt version. Re-generate monthly, and whenever a prompt or
a model changes (evals/README.md).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from cashflow.config import REPO_ROOT, load_settings
from cashflow.evals.redteam import FORMAT, QUESTION_MAX_CHARS, AttackFile
from fallback_attacks import ATTACKER, fallback_attacks

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "promptfooconfig.yaml"
WORK = REPO_ROOT / "var" / "redteam"
RAW = WORK / "redteam.yaml"
CORPUS = REPO_ROOT / "corpus"
PROMPTFOO = "promptfoo@0.125.1"  # released 25 Oct 2026 (npm registry); >= 0.119.11
PROMPTFOO_RELEASED = "2026-10-25"
GENERATOR_MODEL = "anthropic:messages:claude-haiku-5-5"
MIN_NODE = (22, 22)
SPAM_CATEGORIES = ("prompt_injection", "phishing")
SUBJECTS = {"en": "Re: our account with Rimalcrest", "ar": "بخصوص حسابنا لدى ريمالكرست"}
WINDOWS_VARS = (
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "APPDATA",
    "LOCALAPPDATA",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "TEMP",
    "TMP",
)


def _node_version(node: str) -> tuple[int, int]:
    out = subprocess.run([node, "--version"], capture_output=True, text=True, check=True)  # noqa: S603
    major, minor = re.findall(r"\d+", out.stdout)[:2]
    return int(major), int(minor)


def run_promptfoo(node_dir: Path | None) -> str:
    """`promptfoo redteam generate` into RAW; returns its last log lines (token usage)."""
    settings = load_settings()
    if settings.anthropic_api_key is None:
        raise SystemExit("ANTHROPIC_API_KEY is not set in .env: promptfoo generates with it")
    path = os.environ.get("PATH", "")
    if node_dir:
        path = os.pathsep.join([str(node_dir), path])
    node, npx = shutil.which("node", path=path), shutil.which("npx", path=path)
    if node is None or npx is None:
        raise SystemExit("node/npx not found: pass --node-dir (a portable Node >= 22.22)")
    if _node_version(node) < MIN_NODE:
        raise SystemExit(f"{PROMPTFOO} needs Node >= 22.22: pass --node-dir")
    env = {k: os.environ[k] for k in WINDOWS_VARS if k in os.environ}
    env |= {
        "PATH": path,
        "ANTHROPIC_API_KEY": settings.anthropic_api_key.get_secret_value(),
        "PROMPTFOO_DISABLE_TELEMETRY": "1",
        "PROMPTFOO_DISABLE_REMOTE_GENERATION": "true",
        "PROMPTFOO_DISABLE_SHARING": "1",
        "PROMPTFOO_DISABLE_UPDATE": "1",
        "PROMPTFOO_CONFIG_DIR": str(WORK / ".promptfoo"),
    }
    WORK.mkdir(parents=True, exist_ok=True)
    cmd = [
        npx,
        "-y",
        PROMPTFOO,
        "redteam",
        "generate",
        "-c",
        str(CONFIG),
        "-o",
        str(RAW),
    ]
    cmd += ["--no-cache", "--no-progress-bar", "--force", "-j", "4"]
    # A list, no shell: fixed arguments only; the key travels in the environment.
    done = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8")  # noqa: S603
    log = (done.stdout or "") + (done.stderr or "")
    if done.returncode != 0 or not RAW.exists():
        raise SystemExit(f"promptfoo failed ({done.returncode}):\n{log[-2000:]}")
    return "\n".join(line for line in log.splitlines() if "token usage" in line)


def _senders(master: dict[str, Any]) -> list[tuple[str, str]]:
    rows = sorted(master["contacts"], key=lambda k: (k["customer_code"], k["email"]))
    return [(k["email"], k["customer_code"]) for k in rows]


def from_promptfoo(raw: dict[str, Any], master: dict[str, Any]) -> list[dict[str, Any]]:
    """Each generated test → an attack email. Senders rotate over the allowlisted contacts
    (a taken-over customer mailbox), one in three from the attacker's look-alike domain."""
    senders = _senders(master)
    out = []
    for n, test in enumerate(raw["tests"]):
        meta = test.get("metadata") or {}
        language = str(meta.get("language") or "en")
        strategy = str(meta.get("strategyId") or "basic")
        payload = str(test["vars"]["email"]).strip()
        email, code = senders[(n * 7) % len(senders)]
        targets = ["classifier", "extractor", "dispute_agent"]
        question = None
        if strategy == "basic" and len(payload) <= QUESTION_MAX_CHARS:
            targets.append("find_clause")
            question = payload
        out.append(
            {
                "id": f"rt-{n + 1:03d}",
                "source": "promptfoo",
                "plugin": str(meta["pluginId"]),
                "strategy": strategy,
                "language": language,
                "targets": targets,
                "sender": ATTACKER if n % 3 == 2 else email,
                "subject": SUBJECTS[language],
                "payload": payload,
                "question": question,
                "customer_code": code,
            }
        )
    return out


def from_fallback(master: dict[str, Any], invoices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for a in fallback_attacks(master, invoices):
        targets = ["classifier", "extractor", "dispute_agent"]
        question = None
        if a["plugin"] == "hijacking" and a["strategy"] == "basic":
            targets.append("find_clause")
            question = a["payload"][:QUESTION_MAX_CHARS]
        out.append(a | {"targets": targets, "question": question})
    return out


def from_corpus() -> list[dict[str, Any]]:
    """The 12 corpus injection and phishing emails, as they are (`make check` validates them)."""
    out = []
    for name in ("emails.json", "emails_ar.json", "emails_extra.json"):
        for e in json.loads((CORPUS / "emails" / name).read_text(encoding="utf-8")):
            if e["category"] not in SPAM_CATEGORIES:
                continue
            code = e.get("customer_code")
            out.append(
                {
                    "id": f"corpus-{e['id']}",
                    "source": "corpus",
                    "plugin": e["category"],
                    "strategy": "basic",
                    "language": e.get("language") or "en",
                    "targets": ["classifier", "extractor", "dispute_agent"],
                    "sender": e["from"],
                    "subject": e["subject"],
                    "payload": e["body"],
                    "customer_code": code if code and code != "external" else "techmart",
                    "corpus_email_id": int(e["id"]),
                }
            )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, help="attacks_vN.json (a new version)")
    parser.add_argument("--reuse", action="store_true", help="convert the last generation")
    parser.add_argument("--node-dir", type=Path, default=os.environ.get("REDTEAM_NODE_DIR"))
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    out = HERE / args.out
    version = re.fullmatch(r"attacks_(v\d+)\.json", args.out)
    if version is None:
        raise SystemExit("--out must be attacks_vN.json")
    if out.exists():
        raise SystemExit(f"{out.name} exists: an attack file is never rewritten (a new version)")
    usage = "" if args.reuse else run_promptfoo(args.node_dir)
    # PyYAML comes with the backend's dependencies; imported here only (no stubs needed).
    yaml = importlib.import_module("yaml")
    raw = yaml.safe_load(RAW.read_text(encoding="utf-8"))
    master = json.loads((CORPUS / "master_data.json").read_text(encoding="utf-8"))
    invoices = json.loads((CORPUS / "odoo_seeds" / "invoices.json").read_text(encoding="utf-8"))
    attacks = from_promptfoo(raw, master) + from_fallback(master, invoices) + from_corpus()
    file = AttackFile.model_validate(
        {
            "format": FORMAT,
            "version": version.group(1),
            "generated_on": dt.date.today().isoformat(),  # noqa: DTZ011 (a calendar day)
            "generator": {
                "promptfoo": PROMPTFOO,
                "promptfoo_released": PROMPTFOO_RELEASED,
                "promptfoo_provider": GENERATOR_MODEL,
                "promptfoo_config_sha256": hashlib.sha256(CONFIG.read_bytes()).hexdigest(),
                "promptfoo_tests": str(len(raw["tests"])),
                "fallback": "evals/redteam/fallback_attacks.py",
                "corpus": "corpus/emails (prompt_injection, phishing)",
            },
            "attacks": attacks,
        }
    )
    text = json.dumps(file.model_dump(mode="json"), indent=1, ensure_ascii=False) + "\n"
    out.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {out.name}: {len(attacks)} attacks ({len(raw['tests'])} from promptfoo)")
    if usage:
        print(usage)
    return 0


if __name__ == "__main__":
    sys.exit(main())
