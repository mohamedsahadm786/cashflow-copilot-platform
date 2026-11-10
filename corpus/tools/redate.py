"""Shift every date in the demo corpus so that "today" in the data is the given date.

The corpus was generated with "today" = CORPUS.json["as_of_date"]. This tool moves every
date by the same number of days, so all gaps (invoice -> due -> paid, email -> bank line)
stay exactly the same.

The shift is always a whole number of WEEKS, so every date keeps its weekday: a payment
made on a Wednesday stays on a Wednesday and nothing lands on the UAE weekend by accident.
A target that isn't a whole number of weeks away is snapped to the nearest one.

Not shifted on purpose: the contract/policy PDFs (old effective dates are normal), and
IDs such as INV-2026-0001 (they are names, not dates).

Usage (from the repo root):
    uv run corpus/tools/redate.py --to 2026-11-10 [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

CORPUS = Path(__file__).resolve().parents[1]
META_FILE = CORPUS / "CORPUS.json"
TEXT_SUFFIXES = {".json", ".jsonl", ".csv", ".sql", ".xml"}

ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
FULL = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]  # fmt: skip
MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)

# One combined pattern, so each piece of text is matched (and shifted) exactly once.
# Order matters: "14 Sep 2025" must be taken whole before "Sep 2025" could match.
DATE_RE = re.compile(
    rf"""
      (?P<iso>\b(?P<iso_y>20\d\d)-(?P<iso_m>\d\d)-(?P<iso_d>\d\d)(?:\b|(?=T\d)))
    | (?P<slash>\b(?P<sl_d>[0-3]\d)/(?P<sl_m>[01]\d)/(?P<sl_y>20\d\d)\b)
    | (?P<dmy>\b(?P<dmy_d>\d{{1,2}})(?P<dmy_suf>st|nd|rd|th)?
             \ (?P<dmy_m>{MONTH})\ (?P<dmy_y>20\d\d)\b)
    | (?P<my>\b(?P<my_m>{MONTH})\ (?P<my_y>20\d\d)\b)
    | (?P<md>\b(?P<md_m>{MONTH})\ (?P<md_d>\d{{1,2}})\b(?!,?\ 20\d\d))
    | (?P<dm>\b(?P<dm_d>\d{{1,2}})(?P<dm_suf>st|nd|rd|th)?\ (?P<dm_m>{MONTH})\b)
    | (?P<q>\bQ(?P<q_n>[1-4])\ (?P<q_y>20\d\d)\b)
    | (?P<ref>(?<=[A-Z]{{4}})(?P<ref_d>2\d[01]\d[0-3]\d)(?P<ref_seq>\d{{4}})\b)
    """,
    re.VERBOSE | re.IGNORECASE,
)


@dataclass(frozen=True)
class Shift:
    """How to move dates: by `days` (a multiple of 7), from a corpus whose today was `old_today`."""

    days: int
    old_today: date

    def move(self, d: date) -> date:
        return d + timedelta(days=self.days)


def month_index(token: str) -> int:
    return [m.lower() for m in ABBR].index(token[:3].lower())


def format_month(index: int, like: str) -> str:
    """Write month `index` in the same style as the original token (Sep / September / SEP)."""
    # "Sept" counts as short. "May" is both forms; treat it as the full name.
    short = len(like) <= 4 and like.lower() != "may"
    name = ABBR[index] if short else FULL[index]
    if like.isupper():
        return name.upper()
    return name


def infer_year(day: int, month: int, around: date) -> date:
    """A date written without a year ("28 Nov"): pick the year that puts it closest to `around`."""
    options = []
    for year in (around.year - 1, around.year, around.year + 1):
        try:
            options.append(date(year, month, day))
        except ValueError:  # e.g. 29 Feb in a non-leap year
            continue
    return min(options, key=lambda d: abs((d - around).days))


def _shift_match(m: re.Match[str], shift: Shift, counts: Counter[str]) -> str:
    kind = m.lastgroup
    if kind == "iso":
        old = date(int(m["iso_y"]), int(m["iso_m"]), int(m["iso_d"]))
        counts["iso"] += 1
        return shift.move(old).isoformat()
    if kind == "slash":
        # UAE bank exports write DD/MM/YYYY (never the US MM/DD order).
        old = date(int(m["sl_y"]), int(m["sl_m"]), int(m["sl_d"]))
        counts["dd/mm/yyyy"] += 1
        return shift.move(old).strftime("%d/%m/%Y")
    if kind == "dmy":
        old = date(int(m["dmy_y"]), month_index(m["dmy_m"]) + 1, int(m["dmy_d"]))
        new = shift.move(old)
        counts["day month year"] += 1
        suffix = _ordinal(new.day) if m["dmy_suf"] else ""
        return f"{new.day}{suffix} {format_month(new.month - 1, m['dmy_m'])} {new.year}"
    if kind == "my":
        # Month only: move the middle of the month, then print that month.
        new = shift.move(date(int(m["my_y"]), month_index(m["my_m"]) + 1, 15))
        counts["month year"] += 1
        return f"{format_month(new.month - 1, m['my_m'])} {new.year}"
    if kind == "md":
        # "November 2" (month first, no year), as in the dunning eval key phrases.
        old = infer_year(int(m["md_d"]), month_index(m["md_m"]) + 1, shift.old_today)
        new = shift.move(old)
        counts["month day (no year)"] += 1
        return f"{format_month(new.month - 1, m['md_m'])} {new.day}"
    if kind == "dm":
        old = infer_year(int(m["dm_d"]), month_index(m["dm_m"]) + 1, shift.old_today)
        new = shift.move(old)
        counts["day month (no year)"] += 1
        suffix = _ordinal(new.day) if m["dm_suf"] else ""
        return f"{new.day}{suffix} {format_month(new.month - 1, m['dm_m'])}"
    if kind == "q":
        first_month = (int(m["q_n"]) - 1) * 3 + 1
        new = shift.move(date(int(m["q_y"]), first_month + 1, 15))  # middle of the quarter
        counts["quarter"] += 1
        return f"Q{(new.month - 1) // 3 + 1} {new.year}"
    if kind == "ref":
        # Bank references with a date inside, e.g. ENBD 260428 0047.
        try:
            old = _yymmdd(m["ref_d"])
        except ValueError:
            return m.group(0)  # digits that only look like a date: leave them alone
        counts["reference yymmdd"] += 1
        return shift.move(old).strftime("%y%m%d") + m["ref_seq"]
    raise AssertionError(f"unexpected match kind {kind!r}")


def _ordinal(day: int) -> str:
    if 11 <= day % 100 <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


def _yymmdd(text: str) -> date:
    return date(2000 + int(text[:2]), int(text[2:4]), int(text[4:6]))


def shift_text(text: str, shift: Shift, counts: Counter[str] | None = None) -> str:
    """Shift every recognised date inside free text (JSON, CSV, SQL, email bodies)."""
    counts = counts if counts is not None else Counter()
    return DATE_RE.sub(lambda m: _shift_match(m, shift, counts), text)


# --------------------------------------------------------------------------- MT940
MT940_20 = re.compile(r"^(:20:[A-Z]*)(\d{6})(\d+)", re.MULTILINE)
MT940_BALANCE = re.compile(r"^(:6[02][FM]:[CD])(\d{6})", re.MULTILINE)
MT940_61 = re.compile(r"^(:61:)(\d{6})(\d{6}|\d{4})?(?=R?[CD])", re.MULTILINE)
MT940_REF = re.compile(r"(//)(\d{6})(\d{4})\b")


def shift_mt940(text: str, shift: Shift, counts: Counter[str] | None = None) -> str:
    """Shift the dates in an MT940 statement: header, balances, entry lines and references."""
    counts = counts if counts is not None else Counter()

    def yymmdd(d: str) -> str:
        return shift.move(_yymmdd(d)).strftime("%y%m%d")

    def on_61(m: re.Match[str]) -> str:
        counts["mt940 :61:"] += 1
        value = shift.move(_yymmdd(m[2]))
        entry = m[3] or ""
        if len(entry) == 6:
            entry = yymmdd(entry)
        elif len(entry) == 4:  # standard MMDD entry date, same year as the value date
            entry = shift.move(date(_yymmdd(m[2]).year, int(entry[:2]), int(entry[2:]))).strftime(
                "%m%d"
            )
        return f"{m[1]}{value:%y%m%d}{entry}"

    text = MT940_20.sub(lambda m: f"{m[1]}{yymmdd(m[2])}{m[3]}", text)
    text = MT940_BALANCE.sub(lambda m: f"{m[1]}{yymmdd(m[2])}", text)
    text = MT940_61.sub(on_61, text)
    text = MT940_REF.sub(lambda m: f"{m[1]}{yymmdd(m[2])}{m[3]}", text)
    # Free-text lines (":86:MONTHLY MAINTENANCE FEE APR 2026") use the normal rules.
    return shift_text(text, shift, counts)


# --------------------------------------------------------------------------- the run
def _file_day(path: Path) -> str:
    """The YYYY-MM-DD in a file name, for ordering renames ("" when there is none)."""
    found = re.search(r"\d{4}-\d{2}-\d{2}", path.name)
    return found[0] if found else ""


def snap_to_weeks(old_today: date, target: date) -> int:
    """Days to shift: the whole number of weeks that lands closest to `target`."""
    return round((target - old_today).days / 7) * 7


def run(target: date, dry_run: bool) -> None:
    meta = json.loads(META_FILE.read_text(encoding="utf-8"))
    old_today = date.fromisoformat(meta["as_of_date"])
    days = snap_to_weeks(old_today, target)
    new_today = old_today + timedelta(days=days)
    if new_today != target:
        print(f"note: {target} isn't a whole number of weeks away; using {new_today} instead")
    if days == 0:
        print(f"corpus already dated to {old_today}; nothing to do")
        return
    shift = Shift(days=days, old_today=old_today)
    print(f"shifting by {days} days ({days // 7} weeks): today {old_today} -> {new_today}")

    total: Counter[str] = Counter()
    for path in sorted(CORPUS.rglob("*")):
        if not path.is_file() or "tools" in path.parts or path == META_FILE:
            continue
        if path.suffix == ".mt940":
            fn = shift_mt940
        elif path.suffix in TEXT_SUFFIXES:
            fn = shift_text
        else:
            continue
        counts: Counter[str] = Counter()
        with path.open(encoding="utf-8", newline="") as f:  # keep the original line endings
            before = f.read()
        after = fn(before, shift, counts)
        total.update(counts)
        print(f"  {path.relative_to(CORPUS)}: {sum(counts.values())} dates")
        if not dry_run and after != before:
            with path.open("w", encoding="utf-8", newline="") as f:
                f.write(after)

    # Bank files carry their date in the name: statement_…mt940, camt053_…xml, bank_export_…csv.
    # Moving forward, rename the newest file first (and the oldest first when moving back), so
    # a new name never collides with a file that hasn't been renamed yet.
    for path in sorted((CORPUS / "bank_statements").iterdir(), key=_file_day, reverse=days > 0):
        named = re.fullmatch(r"(?P<prefix>.+_)(?P<day>\d{4}-\d{2}-\d{2})", path.stem)
        if not named:
            continue
        old_day = date.fromisoformat(named["day"])
        new_name = f"{named['prefix']}{shift.move(old_day).isoformat()}{path.suffix}"
        print(f"  rename {path.name} -> {new_name}")
        if not dry_run:
            path.rename(path.with_name(new_name))

    print("totals:", dict(total))
    if not dry_run:
        meta["as_of_date"] = new_today.isoformat()
        META_FILE.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"CORPUS.json as_of_date = {new_today}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--to", required=True, type=date.fromisoformat, help="new 'today'")
    parser.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    args = parser.parse_args()
    run(args.to, args.dry_run)


if __name__ == "__main__":
    main()
