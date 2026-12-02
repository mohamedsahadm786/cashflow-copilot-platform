"""Make the 50 tone items (phase 4.2, part 1): production drafts, and tone-flawed variants of
them, all through the gateway (CLAUDE.md), recorded so they replay offline.

    cd backend && uv run python ../evals/collections_tone/generate_tone_items.py   # replay
    make tone-items-check                                                           # the same
    make tone-items-record             # live (AI credit, capped at $0.60): writes the files

Replay compares what the recordings give with `items.jsonl` and `item_keys.jsonl` (exit 1
on a difference); record writes them and the two label sheets.

**Per case** (`tone_items.load_cases`): the production drafting path, unchanged
(`cashflow.collections.draft.draft_reminder`: the reminder prompt on Sonnet, the 4.1 code
checks, the reviewed template when a check fails). A case in the flaw plan then goes
through `tone_flaw_generator@v1` (eval only; Sonnet, task `draft`): the production draft +
ONE flaw → the rewritten email. Its facts must still pass the 4.1 facts checker
(`tone_items.fact_issues`); if not, up to `MAX_ATTEMPTS` with the problems listed (each
attempt is its own recording), else the run stops: a flaw that changed a fact is not a tone
flaw.

**Which reminder version** (2 Dec 2026, `collection_reminder@v2`): the 25 **production**
items are drafted with the production prompt (`PRODUCTION_PROMPT`, v2: a final notice names
the next step, checked in code). The 25 **flawed** items are frozen: their base draft is
`collection_reminder@v1` under v1's rules (`FLAWED_BASE_PROMPT`, no next-step check), the
draft the flaw generator rewrote, so their recordings and texts are unchanged. Same cases,
same seed, same ids (t01…t50). `--reminder-version 1` rebuilds the whole v1 set
(`items_reminder_v1.jsonl`, the set the v1 judge numbers were measured on).

**Output:** `items.jsonl` (what a reviewer sees + the facts), `item_keys.jsonl` (origin and
intended flaw: never shown before the labels are final), `LABEL_SHEET.csv` (UTF-8 with
BOM) and `LABEL_SHEET.md`. A sheet that already holds labels is never overwritten.

Recorded 2 Dec 2026 via OpenRouter → Anthropic (ADR-031: `LLM_GLOBAL_PRIMARY=openrouter`).
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import uuid
from collections import Counter
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from cashflow.collections.draft import PROMPT as PRODUCTION_PROMPT
from cashflow.collections.draft import Drafted, draft_reminder
from cashflow.config import load_settings
from cashflow.db.enums import LlmMode, LlmTask
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.offline import offline_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.schemas import ReminderDraft
from cashflow.llm.types import CallContext, PromptRef
from cashflow.llm.usage import UsageRecord
from tone_items import (
    FLAWS,
    ITEMS,
    ITEMS_V1,
    KEYS,
    KEYS_V1,
    SHEET_CSV,
    SHEET_MD,
    SUBTLE,
    Case,
    fact_issues,
    item_row,
    items_jsonl,
    keys_jsonl,
    load_cases,
    read_sheet,
    rules,
    sheet_csv,
    sheet_md,
    shuffled_ids,
)

TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000c0420")  # fixed: part of nothing secret
BUDGET_USD = Decimal("0.60")  # the agreed hard cap for part 1 (2 Dec 2026)
CONCURRENCY = 2  # each call reserves its worst case (~$0.08) against the cap
MAX_ATTEMPTS = 3
FLAW_PROMPT = PromptRef("tone_flaw_generator", 1)
FLAW_TASK = LlmTask.DRAFT
WORKFLOW = "eval-collections-tone"
FLAWED_BASE_PROMPT = PromptRef("collection_reminder", 1)  # frozen: what the flaws were written on


async def flawed(gateway: LlmGateway, case: Case, base: Drafted) -> tuple[str, str, int]:
    """The production draft rewritten with the case's one flaw: (subject, body, attempts)."""
    if case.flaw is None:
        raise ValueError(f"case {case.case} has no flaw to write")
    flaw: dict[str, Any] = {
        "kind": case.flaw,
        "severity": "subtle" if case.flaw in SUBTLE else "clear",
        "instruction": FLAWS[case.flaw].instruction,
    }
    problems: list[str] = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        answer = await gateway.complete(
            task=FLAW_TASK,
            tenant_id=TENANT,
            prompt=FLAW_PROMPT,
            variables={
                "facts": case.facts.as_prompt(),
                "draft": {"subject": base.subject, "body": base.body},
                "flaw": flaw | ({"fix": problems} if problems else {}),
            },
            schema=ReminderDraft,
            ctx=CallContext(workflow_id=WORKFLOW),
        )
        d = answer.value
        issues = fact_issues(case.facts, d.subject, d.body, d.language)
        if not issues and d.body.strip() != base.body.strip():
            return d.subject, d.body, attempt
        problems = [f"{i.code}: {i.detail}" for i in issues] or ["the text was not changed"]
    raise SystemExit(
        f"case {case.case} ({case.flaw}): facts not kept after {MAX_ATTEMPTS}: {problems}"
    )


def base_prompt(case: Case, reminder_version: int) -> PromptRef:
    """The reminder prompt a case's base draft comes from (see the module doc)."""
    if case.flaw is not None or reminder_version == 1:
        return FLAWED_BASE_PROMPT
    return PromptRef(PRODUCTION_PROMPT.name, reminder_version)


async def generate(
    mode: LlmMode,
    usage_sink: list[UsageRecord] | None = None,
    only: set[str] | None = None,
    reminder_version: int = PRODUCTION_PROMPT.version,
    budget: Decimal = BUDGET_USD,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Decimal]:
    """(items, keys, the run's live cost)."""
    settings = load_settings() if mode is not LlmMode.REPLAY else None
    providers = providers_from_settings(settings) if settings is not None else {}
    gateway, usage = offline_gateway(
        mode,
        dict(providers),
        budget,
        keep_recorded=True,
        global_primary=settings.llm_global_primary.value if settings is not None else None,
    )
    ordered = [(i, c) for i, c in shuffled_ids(load_cases()) if only is None or i in only]
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(item_id: str, case: Case) -> tuple[dict[str, Any], dict[str, Any]]:
        async with limit:
            prompt = base_prompt(case, reminder_version)
            base = await draft_reminder(
                gateway,
                TENANT,
                case.facts,
                replace(rules(case.facts), final_next_step=prompt.version >= 2),
                WORKFLOW,
                prompt,
            )
            if base.fallback_reason and base.fallback_reason.startswith("model_error"):
                raise SystemExit(
                    f"case {case.case}: the drafting call failed ({base.fallback_reason})"
                )
            subject, body, attempts = base.subject, base.body, 0
            if case.flaw is not None:
                subject, body, attempts = await flawed(gateway, case, base)
        key = {
            "id": item_id,
            "case": case.case,
            "origin": "production" if case.flaw is None else "flawed",
            "flaw": case.flaw or "none",
            "severity": None
            if case.flaw is None
            else ("subtle" if case.flaw in SUBTLE else "clear"),
            "intended": "good" if case.flaw is None else "bad",
            "draft_source": base.source
            if base.source == "model"
            else f"template:{base.fallback_reason}",
            "attempts": attempts,
            "reminder_prompt": str(base_prompt(case, reminder_version)),
        }
        return item_row(item_id, case.facts, subject, body), key

    try:
        pairs = await asyncio.gather(*(one(i, c) for i, c in ordered))
    finally:
        for p in providers.values():
            await p.aclose()
        if usage_sink is not None:
            usage_sink.extend(usage.rows)
    return [p[0] for p in pairs], [p[1] for p in pairs], usage.cost_usd


def outputs(items: list[dict[str, Any]], keys: list[dict[str, Any]]) -> dict[str, str]:
    return {
        "items": items_jsonl(items),
        "keys": keys_jsonl(keys),
        "csv": sheet_csv(items),
        "md": sheet_md(items),
    }


def _labels_given() -> bool:
    if not SHEET_CSV.exists():
        return False
    rows, _ = read_sheet(SHEET_CSV.read_bytes())
    return any(r["label"].strip() or r["reason"].strip() for r in rows)


def files_for(reminder_version: int) -> tuple[Path, Path]:
    """(items, keys) of a set: the current one (production prompt) or the frozen v1 one."""
    return (ITEMS, KEYS) if reminder_version == PRODUCTION_PROMPT.version else (ITEMS_V1, KEYS_V1)


def write(
    items: list[dict[str, Any]],
    keys: list[dict[str, Any]],
    reminder_version: int = PRODUCTION_PROMPT.version,
) -> None:
    """The set's two files; the blind label sheets only for the current set."""
    current = reminder_version == PRODUCTION_PROMPT.version
    if current and _labels_given():
        raise SystemExit(f"{SHEET_CSV.name} already holds labels: refusing to overwrite them")
    out = outputs(items, keys)
    items_path, keys_path = files_for(reminder_version)
    items_path.write_text(out["items"], encoding="utf-8", newline="\n")
    keys_path.write_text(out["keys"], encoding="utf-8", newline="\n")
    if current:
        SHEET_CSV.write_bytes(out["csv"].encode("utf-8-sig"))
        SHEET_MD.write_text(out["md"], encoding="utf-8", newline="\n")


def summary(items: list[dict[str, Any]], keys: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts only: safe to show before labelling (no id → flaw mapping)."""
    return {
        "items": len(items),
        "by_language": dict(sorted(Counter(i["language"] for i in items).items())),
        "by_step": dict(sorted(Counter(i["step_name"] for i in items).items())),
        "by_tier": dict(sorted(Counter(str(i["customer_tier"]) for i in items).items())),
        "by_origin": dict(sorted(Counter(k["origin"] for k in keys).items())),
        "flaw_kinds": dict(sorted(Counter(k["flaw"] for k in keys if k["flaw"] != "none").items())),
        "subtle": sum(k["severity"] == "subtle" for k in keys),
        "production_source": dict(
            sorted(Counter(k["draft_source"] for k in keys if k["origin"] == "production").items())
        ),
        "retries": sum(max(k["attempts"] - 1, 0) for k in keys),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["replay", "record"], default="replay")
    parser.add_argument(
        "--write", action="store_true", help="replay: rewrite the files (refused once labelled)"
    )
    parser.add_argument("--only", help="comma-separated item ids: a trial (writes nothing)")
    parser.add_argument(
        "--reminder-version",
        type=int,
        choices=[1, PRODUCTION_PROMPT.version],
        default=PRODUCTION_PROMPT.version,
        help="the production items' reminder prompt: the current set, or 1 = the frozen v1 set",
    )
    parser.add_argument("--budget", default=str(BUDGET_USD), help="record: the USD cap")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    mode = LlmMode(args.mode)
    rows: list[UsageRecord] = []
    only = set(args.only.split(",")) if args.only else None
    version = args.reminder_version
    items_path, keys_path = files_for(version)
    items, keys, cost = asyncio.run(generate(mode, rows, only, version, Decimal(args.budget)))
    print(json.dumps(summary(items, keys), indent=1))
    if mode is LlmMode.RECORD:
        by_prompt: dict[str, Decimal] = {}
        for r in rows:
            by_prompt[str(r.prompt)] = by_prompt.get(str(r.prompt), Decimal(0)) + r.cost_usd
        print(f"live calls {len(rows)}, cost ${cost} (cap ${args.budget}); by prompt {by_prompt}")
        if only is not None:
            return 0
        write(items, keys, version)
        print(f"wrote {items_path.name}, {keys_path.name}")
        return 0
    if args.write and only is None:
        write(items, keys, version)
        return 0
    want = outputs(items, keys)
    have = {
        "items": items_path.read_text(encoding="utf-8") if items_path.exists() else "",
        "keys": keys_path.read_text(encoding="utf-8") if keys_path.exists() else "",
    }
    stale = [name for name in have if have[name] != want[name]]
    print("replay matches the committed files" if not stale else f"differs: {stale}")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
