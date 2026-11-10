# /// script
# requires-python = ">=3.13"
# dependencies = ["pypdf==6.*"]
# ///
"""Replace the real company name in the demo corpus with the fictional demo tenant.

The corpus was generated with a real UAE group's name as the seller. Publishing that would
look like real customer data, so every mention becomes "Rimalcrest Distribution LLC"
(checked: no UAE company found under that name, 9 Nov 2026).

It works on text files and inside the contract/policy PDFs (their compressed page streams
and metadata). "Al Futtaim" and "Rimalcrest" are both 10 characters, so text in the PDFs
keeps its position. Running it twice changes nothing.

Usage (from the repo root):
    uv run corpus/tools/rename_tenant.py [--dry-run]
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, IndirectObject, NameObject, StreamObject

CORPUS = Path(__file__).resolve().parents[1]
TEXT_SUFFIXES = {".json", ".jsonl", ".csv", ".sql", ".py", ".md", ".mt940"}

# Order matters: the longest, most specific phrases first.
REPLACEMENTS: list[tuple[str, str]] = [
    ("Mohammed Al Futtaim", "Karim Haddad"),  # the contracts' signatory: a real family name
    ("AL FUTTAIM", "RIMALCREST"),
    ("Al Futtaim", "Rimalcrest"),
    ("alfuttaim", "rimalcrest"),  # e-mail domains: ar@alfuttaim-distribution.example.com
]
LEFTOVER = re.compile(r"futtaim", re.IGNORECASE)

# In a PDF the name can wrap across two lines: "... extended by Al) Tj T* ... (Futtaim Dist...".
# Drop "Al" from the end of the first line and write the new name at the start of the next.
PDF_SPLIT_NAME = re.compile(rb"\bAl\)(?P<between>[^(]*)\(Futtaim")


def rename_text(text: str) -> str:
    for old, new in REPLACEMENTS:
        text = text.replace(old, new)
    return text


def rename_bytes(data: bytes) -> bytes:
    data = PDF_SPLIT_NAME.sub(rb")\g<between>(Rimalcrest", data)
    for old, new in REPLACEMENTS:
        data = data.replace(old.encode("latin-1"), new.encode("latin-1"))
    return data


def rename_pdf(path: Path, dry_run: bool) -> int:
    """Rewrite the page streams and metadata of one PDF. Returns the number of changed parts."""
    reader = PdfReader(path)
    writer = PdfWriter(clone_from=reader)
    changed = 0
    for page in writer.pages:
        contents = page.get_contents()
        if contents is None:
            continue
        data = contents.get_data()
        new_data = rename_bytes(data)
        if new_data != data:
            changed += 1
            stream = ContentStream(None, writer)
            stream.set_data(new_data)
            page[NameObject("/Contents")] = writer._add_object(stream)
            page.compress_content_streams()  # keep the file small, like the original
    meta = dict(reader.metadata or {})
    new_meta = {k: rename_text(str(v)) for k, v in meta.items()}
    if new_meta != {k: str(v) for k, v in meta.items()}:
        changed += 1
        writer.add_metadata(new_meta)
    if changed and not dry_run:
        # The old page streams and metadata are now unreferenced but would still be saved
        # in the file, with the old name inside. Drop them.
        writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
        with path.open("wb") as f:
            writer.write(f)
    return changed


def pdf_all_objects(path: Path) -> str:
    """Every object stored in the PDF, decoded: visible text, metadata AND unused leftovers."""
    reader = PdfReader(path)
    ids = [(num, gen) for gen, nums in reader.xref.items() for num in nums]
    ids += [(num, 0) for num in reader.xref_objStm]
    parts = []
    for num, gen in ids:
        obj = reader.get_object(IndirectObject(num, gen, reader))
        if isinstance(obj, StreamObject):
            parts.append(obj.get_data().decode("latin-1"))
        else:
            parts.append(str(obj))
    return "\n".join(parts)


def run(dry_run: bool) -> None:
    files = sorted(p for p in CORPUS.rglob("*") if p.is_file() and "tools" not in p.parts)
    for path in files:
        rel = path.relative_to(CORPUS)
        if path.suffix == ".pdf":
            print(f"  {rel}: {rename_pdf(path, dry_run)} PDF parts changed")
        elif path.suffix in TEXT_SUFFIXES:
            with path.open(encoding="utf-8", newline="") as f:
                before = f.read()
            after = rename_text(before)
            if after != before:
                hits = sum(before.count(old) for old, _ in REPLACEMENTS)
                print(f"  {rel}: {hits} replacements")
                if not dry_run:
                    with path.open("w", encoding="utf-8", newline="") as f:
                        f.write(after)
    if dry_run:
        return

    # Proof: nothing left anywhere, including every object stored inside every PDF.
    leftovers = []
    for path in files:
        if path.suffix == ".pdf":
            text = pdf_all_objects(path)
        elif path.suffix in TEXT_SUFFIXES:
            text = path.read_text(encoding="utf-8")
        else:
            continue
        if LEFTOVER.search(text):
            leftovers.append(str(path.relative_to(CORPUS)))
    if leftovers:
        raise SystemExit(f"old name still found in: {leftovers}")
    print(f"verified: 0 mentions of the old name in {len(files)} files")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    run(parser.parse_args().dry_run)


if __name__ == "__main__":
    main()
