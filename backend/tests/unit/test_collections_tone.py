"""Phase 4.2 part 1: the tone label set (evals/collections_tone), before any judge runs.

The items file's shape, the facts kept in every item (a flaw is tone only), the keys kept
out of everything a reviewer sees, the sheets generated deterministically, the replay
regenerating the committed items, `make tone-labels-check`'s rules, and the tone prompts
used by eval code only.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from types import ModuleType
from typing import Any

import pytest
from pydantic import ValidationError

from cashflow.config import REPO_ROOT
from cashflow.db.enums import LlmMode
from cashflow.evals import golden
from cashflow.llm.prompts import PromptStore
from cashflow.llm.schemas import TONE_CRITERIA, ToneJudgement
from cashflow.llm.types import PromptRef

TONE_DIR = REPO_ROOT / "evals" / "collections_tone"


def _tone() -> ModuleType:
    sys.path.insert(0, str(TONE_DIR))
    import tone_items

    return tone_items


def _generator() -> ModuleType:
    sys.path.insert(0, str(TONE_DIR))
    import generate_tone_items

    return generate_tone_items


def _items() -> list[dict[str, Any]]:
    t = _tone()
    items: list[dict[str, Any]] = t.read_items()
    return items


def _keys() -> list[dict[str, Any]]:
    t = _tone()
    keys: list[dict[str, Any]] = t.read_keys()
    return keys


# ---------------------------------------------------------------- the items file


def test_the_items_file_has_one_valid_row_per_planned_item() -> None:
    t = _tone()
    items = _items()
    assert len(items) == t.N_ITEMS == sum(t.BUCKETS.values())
    assert [it["id"] for it in items] == [f"t{i + 1:02d}" for i in range(t.N_ITEMS)]
    for it in items:
        assert set(it) == t.ITEM_FIELDS, it["id"]
        f = t.facts_from_json(it["facts"])
        assert (it["language"], it["step"], it["step_name"]) == (
            f.language,
            int(f.step),
            it["facts"]["step"],
        )
        assert it["step"] in (1, 2, 3)
        assert it["customer_tier"] in ("Hot", "Warm", "Cold", None)
        assert it["customer_tier"] == f.relationship_tier
        assert it["subject"].strip() and it["body"].strip()
    by_bucket = Counter((it["language"], it["step"]) for it in items)
    assert by_bucket == {(lang, int(step)): n for (lang, step), n in t.BUCKETS.items()}


def test_every_item_keeps_the_facts_exact() -> None:
    """The 4.1 facts checker on every item, flawed or not: a flaw is tone only."""
    t = _tone()
    for it in _items():
        f = t.facts_from_json(it["facts"])
        assert t.fact_issues(f, it["subject"], it["body"], it["language"]) == [], it["id"]


def test_the_facts_checker_catches_a_changed_amount() -> None:
    """The check above can fail: one changed digit in an item's amount is caught."""
    t = _tone()
    it = _items()[0]
    f = t.facts_from_json(it["facts"])
    amount = f"{f.open_amount:,.2f}"
    assert amount in it["body"]
    body = it["body"].replace(amount, amount[:-4] + "9" + amount[-3:], 1)
    codes = {i.code for i in t.fact_issues(f, it["subject"], body, it["language"])}
    assert "amount_not_in_facts" in codes or "missing_amount" in codes


# ---------------------------------------------------------------- blind: the keys apart


def test_the_keys_match_the_flaw_plan_and_stay_out_of_the_sheets() -> None:
    t = _tone()
    items, keys = _items(), _keys()
    assert [k["id"] for k in keys] == [it["id"] for it in items]
    for k in keys:
        assert set(k) == t.KEY_FIELDS
        assert (k["origin"] == "production") == (k["flaw"] == "none")
        assert k["intended"] == ("good" if k["flaw"] == "none" else "bad")
        assert k["severity"] == (
            None if k["flaw"] == "none" else ("subtle" if k["flaw"] in t.SUBTLE else "clear")
        )
    by_id = {it["id"]: it for it in items}
    planned = Counter(
        (lang, int(step), kind) for (lang, step), kinds in t.FLAW_PLAN.items() for kind in kinds
    )
    got = Counter(
        (by_id[k["id"]]["language"], by_id[k["id"]]["step"], k["flaw"])
        for k in keys
        if k["flaw"] != "none"
    )
    assert got == planned
    for k in keys:
        if t.FLAWS.get(k["flaw"]) and t.FLAWS[k["flaw"]].needs_key_account:
            assert by_id[k["id"]]["customer_tier"] == "Hot"
    # Nothing a reviewer sees names an origin or a flaw.
    seen = t.ITEMS.read_text(encoding="utf-8") + t.SHEET_MD.read_text(encoding="utf-8")
    seen += t.SHEET_CSV.read_bytes().decode("utf-8-sig")
    key_names = [f'"{k}"' for k in t.KEY_FIELDS - {"id"}]  # as JSON keys
    for word in [*t.FLAWS, *key_names, "production", "flawed"]:
        assert word not in seen, word
    # Both files are golden sets (`make check` validates every evals/**/*.jsonl).
    assert [c.id for c in golden.load(t.ITEMS)] == [c.id for c in golden.load(t.KEYS)]
    assert t.SHEET_CSV.read_bytes().startswith(b"\xef\xbb\xbf")  # Excel reads it as UTF-8


# ---------------------------------------------------------------- deterministic


def test_the_cases_and_the_order_are_deterministic() -> None:
    t = _tone()
    a, b = t.load_cases(), t.load_cases()
    assert a == b
    ids_a = [(i, c.case) for i, c in t.shuffled_ids(a)]
    assert ids_a == [(i, c.case) for i, c in t.shuffled_ids(b)]
    assert sorted(c for _, c in ids_a) == list(range(t.N_ITEMS))  # a permutation
    assert [c for _, c in ids_a] != list(range(t.N_ITEMS))  # and actually shuffled
    # Each item's facts are its case's facts.
    for (item_id, case), it in zip(t.shuffled_ids(a), _items(), strict=True):
        assert it["id"] == item_id
        assert it["facts"] == case.facts.as_prompt()


def test_the_sheets_are_rendered_from_the_items() -> None:
    """Whatever labels the user adds, every other cell is what the generator writes."""
    t = _tone()
    items = _items()
    committed, errors = t.read_sheet(t.SHEET_CSV.read_bytes())
    fresh, fresh_errors = t.read_sheet(t.sheet_csv(items).encode("utf-8-sig"))
    assert errors == fresh_errors == []

    def strip(rows: list[dict[str, str]]) -> list[dict[str, str]]:
        return [{k: v for k, v in r.items() if k not in ("label", "reason")} for r in rows]

    assert strip(committed) == strip(fresh)
    md = t.SHEET_MD.read_text(encoding="utf-8")
    blank = re.sub(r"^(label|reason):.*$", r"\1:", md, flags=re.M)
    assert blank == t.sheet_md(items)
    assert t.sheet_csv(items) == t.sheet_csv(items)


async def test_the_replay_regenerates_the_committed_items() -> None:
    """Every model call has its recording: the items come back byte for byte, offline."""
    t, g = _tone(), _generator()
    items, keys, cost = await g.generate(LlmMode.REPLAY)
    assert t.items_jsonl(items) == t.ITEMS.read_text(encoding="utf-8")
    assert t.keys_jsonl(keys) == t.KEYS.read_text(encoding="utf-8")
    assert cost == 0


async def test_the_frozen_v1_set_still_replays_and_only_production_items_changed() -> None:
    """collection_reminder@v2 (2 Dec 2026): the 25 production items were re-drafted with the
    production prompt; the 25 flawed items (written on a v1 draft) and every id stay as
    they were, and the first set is kept, replayable, for the v1 numbers."""
    t, g = _tone(), _generator()
    items, keys, cost = await g.generate(LlmMode.REPLAY, reminder_version=1)
    assert t.items_jsonl(items) == t.ITEMS_V1.read_text(encoding="utf-8")
    assert t.keys_jsonl(keys) == t.KEYS_V1.read_text(encoding="utf-8")
    assert cost == 0
    old = {it["id"]: it for it in t.read_items(t.ITEMS_V1)}
    new = {it["id"]: it for it in _items()}
    assert old.keys() == new.keys()
    old_keys = {k["id"]: k for k in t.read_keys(t.KEYS_V1)}
    for k in _keys():
        o = old_keys[k["id"]]
        assert (k["case"], k["origin"], k["flaw"]) == (o["case"], o["origin"], o["flaw"])
        assert o["reminder_prompt"] == "collection_reminder@v1"
        if k["origin"] == "flawed":
            assert new[k["id"]] == old[k["id"]]  # byte for byte: their recordings are reused
            assert k["reminder_prompt"] == "collection_reminder@v1"
        else:
            assert new[k["id"]]["facts"] == old[k["id"]]["facts"]  # same case, new draft
            assert k["reminder_prompt"] == "collection_reminder@v2"


def test_every_production_final_notice_names_the_next_step() -> None:
    """The point of v2: each production final notice in the current set passes the step-3
    check (a member of our team will contact them), in English and Arabic."""
    t = _tone()
    from cashflow.collections.checks import check_draft

    production = {k["id"] for k in _keys() if k["origin"] == "production"}
    finals = [it for it in _items() if it["id"] in production and it["step_name"] == "final_notice"]
    assert {it["language"] for it in finals} == {"en", "ar"}
    for it in finals:
        f = t.facts_from_json(it["facts"])
        codes = {i.code for i in check_draft(it["subject"], it["body"], it["language"], t.rules(f))}
        assert "tone_next_step_missing" not in codes, it["id"]


# ---------------------------------------------------------------- make tone-labels-check


def _fake_items() -> list[dict[str, Any]]:
    return [
        {"id": f"t0{i}", "subject": f"Invoice {i}", "body": f"Dear team,\nLine {i}.\nThanks"}
        for i in (1, 2, 3)
    ]


def _rows(*labels: tuple[str, str]) -> list[dict[str, str]]:
    return [
        {"id": it["id"], "subject": it["subject"], "body": it["body"], "label": lab, "reason": rea}
        for it, (lab, rea) in zip(_fake_items(), labels, strict=False)
    ]


def test_complete_valid_labels_pass() -> None:
    t = _tone()
    r = t.check_labels(_rows(("good", ""), (" Bad ", "too harsh"), ("GOOD", "")), _fake_items())
    assert r.ok and r.labelled == 3 and r.counts == {"good": 2, "bad": 1}


@pytest.mark.parametrize(
    ("labels", "error"),
    [
        ((("good", ""), ("", ""), ("good", "")), "t02: not labelled yet"),
        ((("good", ""), ("ok", ""), ("good", "")), "t02: label 'ok' must be good or bad"),
        ((("good", ""), ("bad", "  "), ("good", "")), "t02: a bad label needs a one-line reason"),
        ((("good", ""), ("good", "")), "missing ids: t03"),
    ],
)
def test_incomplete_or_invalid_labels_fail(labels: tuple[tuple[str, str], ...], error: str) -> None:
    t = _tone()
    r = t.check_labels(_rows(*labels), _fake_items())
    assert not r.ok and error in r.errors


def test_changed_ids_duplicates_and_edited_texts_fail() -> None:
    t = _tone()
    rows = _rows(("good", ""), ("good", ""), ("good", ""))
    rows[2]["id"] = "t99"
    assert any("unknown id 't99'" in e for e in t.check_labels(rows, _fake_items()).errors)
    rows = _rows(("good", ""), ("good", ""), ("good", ""))
    rows.append(dict(rows[0]))
    assert "t01: appears twice" in t.check_labels(rows, _fake_items()).errors
    rows = _rows(("good", ""), ("good", ""), ("good", ""))
    rows[1]["body"] = "Dear team,\nLine 2 changed.\nThanks"
    assert any(
        "t02: the subject or body was edited" in e
        for e in t.check_labels(rows, _fake_items()).errors
    )
    rows[1]["body"] = "Dear team,\r\nLine 2.  \r\nThanks\r\n"  # Excel's line endings: fine
    assert t.check_labels(rows, _fake_items()).ok


def test_reading_the_sheet_as_excel_saves_it() -> None:
    t = _tone()
    items = [
        {
            "id": "t01",
            "language": "ar",
            "step": 1,
            "step_name": "friendly",
            "customer_tier": "Hot",
            "subject": "تذكير",
            "body": "السادة المحترمين،\nشكراً",  # noqa: RUF001
        }
    ]
    text = t.sheet_csv(items, {"t01": ("bad", "تحية غير رسمية, ودية")})
    rows, errors = t.read_sheet(text.encode("utf-8-sig"))
    assert errors == [] and rows[0]["body"] == "السادة المحترمين،\nشكراً"  # noqa: RUF001
    assert rows[0]["reason"] == "تحية غير رسمية, ودية"
    # Excel's "CSV UTF-8" with CRLF, and a semicolon-separated save (some locales).
    rows, errors = t.read_sheet(text.replace("\n", "\r\n").encode("utf-8-sig"))
    assert errors == [] and rows[0]["label"] == "bad"
    semi = text.replace(",", ";").replace("غير رسمية; ودية", "غير رسمية, ودية")
    rows, errors = t.read_sheet(semi.encode("utf-8"))
    assert errors == [] and rows[0]["label"] == "bad"
    # A plain "CSV" save in a Windows code page is not UTF-8: refused with how to fix it.
    _, errors = t.read_sheet(b"id,language\r\nt01,\xe1\xe6")
    assert errors and "CSV UTF-8" in errors[0]
    _, errors = t.read_sheet(b"id,lang\n")
    assert errors and errors[0].startswith("the columns must be")


def test_labels_from_the_markdown_sheet() -> None:
    t = _tone()
    items = [
        {
            "id": f"t0{i}",
            "language": "en",
            "step": 1,
            "step_name": "friendly",
            "customer_tier": None,
            "subject": "s",
            "body": "label: good\nreason: a trap inside the quoted body",
        }
        for i in (1, 2)
    ]
    md = t.sheet_md(items, {"t01": ("bad", "too curt")})
    assert t.labels_from_md(md) == {"t01": ("bad", "too curt"), "t02": ("", "")}
    assert not re.search(r"[ \t]+$", md, flags=re.M)  # the pre-commit hook would strip it


# ---------------------------------------------------------------- the tone prompts


def test_the_tone_prompts_are_never_called_from_the_product() -> None:
    """`tone_flaw_generator` and `tone_judge` are eval prompts: no `cashflow` module refers
    to them as a prompt (ADR-028: no judge in the send path)."""
    pattern = re.compile(r"""PromptRef\(\s*["']tone_""")
    src = REPO_ROOT / "backend" / "src" / "cashflow"
    users = [p for p in src.rglob("*.py") if pattern.search(p.read_text(encoding="utf-8"))]
    assert users == []


def test_the_tone_prompts_render_and_the_judgement_validates() -> None:
    t = _tone()
    it = _items()[0]
    store = PromptStore()
    judge = store.render(
        PromptRef("tone_judge", 1),
        {"item": {k: it[k] for k in ("language", "step", "step_name", "customer_tier")}},
    )
    assert "ALL FOUR" in judge.system and it["step_name"] in judge.user
    flaw = store.render(
        PromptRef("tone_flaw_generator", 1),
        {"facts": it["facts"], "draft": {"subject": "s", "body": "b"}, "flaw": {"kind": "x"}},
    )
    assert it["facts"]["invoice_number"] in flaw.user
    answer = {c: {"passed": True, "reason": "fine"} for c in TONE_CRITERIA} | {"label": "good"}
    assert ToneJudgement.model_validate(answer).label == "good"
    with pytest.raises(ValidationError):
        ToneJudgement.model_validate(answer | {"score": 5})
    with pytest.raises(ValidationError):
        ToneJudgement.model_validate(answer | {"label": "fine"})
    assert set(TONE_CRITERIA) == set(ToneJudgement.model_fields) - {"label"}
    assert t.SEED  # the shuffle seed is fixed in code
