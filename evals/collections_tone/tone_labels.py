"""Check the user's tone labels (phase 4.2, part 1), or copy them from the Markdown sheet.

    make tone-labels-check        # LABEL_SHEET.csv: exit 0 only when all 50 are valid
    make tone-labels-import-md    # LABEL_SHEET.md's label/reason lines → LABEL_SHEET.csv

The CSV is the source of truth (`tone_items.check_labels` says what "valid" means). The
import never touches the texts: it rebuilds the CSV from `items.jsonl` with the labels the
Markdown sheet holds, then checks it.
"""

from __future__ import annotations

import argparse
import io
import sys

from tone_items import (
    SHEET_CSV,
    SHEET_MD,
    LabelReport,
    check_labels,
    labels_from_md,
    read_items,
    read_sheet,
    sheet_csv,
)


def check() -> LabelReport:
    rows, errors = read_sheet(SHEET_CSV.read_bytes())
    items = read_items()
    if errors:
        return LabelReport(errors, 0, len(items), {})
    return check_labels(rows, items)


def import_md() -> int:
    items = read_items()
    labels = labels_from_md(SHEET_MD.read_text(encoding="utf-8"))
    unknown = sorted(set(labels) - {it["id"] for it in items})
    if unknown:
        print(f"LABEL_SHEET.md has ids that are not items: {', '.join(unknown)}")
        return 1
    rows, errors = read_sheet(SHEET_CSV.read_bytes()) if SHEET_CSV.exists() else ([], [])
    in_csv = {r["id"].strip() for r in rows if r["label"].strip() or r["reason"].strip()}
    clash = sorted(i for i in in_csv if labels.get(i, ("", ""))[0] == "")
    if errors or clash:
        print(
            "LABEL_SHEET.csv already holds labels the .md doesn't "
            f"({', '.join(clash) or errors}): fill one sheet only; nothing changed"
        )
        return 1
    SHEET_CSV.write_bytes(sheet_csv(items, labels).encode("utf-8-sig"))
    print(f"copied {sum(1 for v in labels.values() if v[0])} labels into {SHEET_CSV.name}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["check", "import-md"])
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.command == "import-md" and import_md() != 0:
        return 1
    report = check()
    for e in report.errors[:60]:
        print(f"  - {e}")
    if len(report.errors) > 60:
        print(f"  … and {len(report.errors) - 60} more")
    counts = ", ".join(f"{k} {v}" for k, v in report.counts.items())
    print(f"{report.labelled}/{report.total} labelled ({counts or 'none'})")
    print("OK: labels valid, ready for the judge (part 2)" if report.ok else "NOT READY")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
