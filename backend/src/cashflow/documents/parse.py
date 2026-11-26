"""A contract or policy PDF → its section tree (phase 3.5, ADR-009). No model: plain code.

    parsed = parse_pdf(pdf_bytes, fallback_title="msa_01_techmart")

**Why our own parser, not an LLM-built tree** (PageIndex's own repo asks a model to find the
table of contents): MSAs and policies are numbered documents. The numbering *is* the tree,
so reading it is deterministic, free, testable, and can't invent a section. A model is used
only where reading is not enough: the summaries (`summaries.py`) and the navigation
(`lookup.py`).

**How a PDF is read**, in order:
1. **text per page** with pypdf, split into lines, spaces collapsed, symbol-font bullets
   (private-use characters) written as `•`;
2. **running heads and feet removed**: a line in the run at the top (or bottom) of a page
   that, with its digits blanked (`Page 3` = `Page 4`), is among the first (last) 8 lines of
   at least 80 % of the pages, and of 3 or more, is the document's header or footer, not
   its content. Only the unbroken run at the edge goes: the same words lower in the body
   stay. A 1- or 2-page PDF keeps its header lines as text (too few pages to tell);
3. **headings found by their numbering** (`heading`): `Section 7: Title`, `Section 7 Title`,
   `Clause 7.3 Title`, `Article 7 - Title`, `7.3 Title`, `7.3. Title`, `7. Title`. A bare
   `7 Title` is *not* a heading ("7 business days from delivery" would be one). The title
   must look like a title: a capital letter first, at most 15 words, no sentence end;
4. **the numbering must fit the tree** (`build_tree`): a top-level number follows the last
   one by 1 (the first may be anything), and a sub-number is the next child of the section
   open at the level above (`7.3` only right after `7.2`, inside `7`). Anything else is
   text: a numbered list item inside a clause can't open a section by accident;
5. what comes **before the first heading** is the node `cover` (the cover page's terms);
6. **fallback**: a PDF with no numbered heading at all becomes one node per page (`p1`,
   `p2`, ...), so it can still be navigated (by page summaries) instead of being refused.

Each node keeps **its own text** (the lines under its heading, before the next heading at
any level), its depth (1 = top level) and pages: `page_start` is its heading's page and
`page_end` the last page of the section **including its subsections**, the range a person
would open.

`PARSER_VERSION` is stored with each document: change how a PDF is read, bump it, and the
next indexing run rebuilds every tree (summaries of unchanged text are reused from the cache).
"""

from __future__ import annotations

import io
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from pypdf import PdfReader

PARSER_VERSION = 1
COVER = "cover"
COVER_TITLE = "Cover page"
MAX_TITLE_WORDS = 15
MAX_TITLE_CHARS = 200
MAX_DEPTH = 6  # document_nodes.depth CHECK
RUNNING_SHARE = 0.8  # a header/footer starts or ends at least 80% of the pages (and 3+)
RUNNING_MIN_PAGES = 3
RUNNING_ZONE = 8  # lines at the top and at the bottom of a page where heads and feet are

_PREFIXED = re.compile(
    r"^(?:section|clause|article)\s+(\d{1,3}(?:\.\d{1,3}){0,5})\.?"
    r"(?:\s*[:\-\u2013\u2014]\s*|\s+)(\S.*)$",
    re.IGNORECASE,
)
# `7.3 Title`, `7.3. Title`, `7. Title` (a dot is required: `7 Title` is not a heading).
_DOTTED = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){1,5})\.?\s+(\S.*)$")
_TOP_DOT = re.compile(r"^(\d{1,3})\.\s+(\S.*)$")
_DIGITS = re.compile(r"\d+")
_SPACES = re.compile(r"\s+")
# Bullets drawn with a symbol font come out as private-use characters (U+F0B7 ...).
_PRIVATE_USE = re.compile(r"[\ue000-\uf8ff]")
BULLET = "\u2022"


@dataclass(frozen=True, slots=True)
class Heading:
    section_no: str
    title: str

    @property
    def parts(self) -> tuple[int, ...]:
        return tuple(int(p) for p in self.section_no.split("."))


@dataclass(slots=True)
class ParsedNode:
    section_no: str
    title: str
    depth: int
    page_start: int
    page_end: int
    parent: int | None  # index of the parent in `ParsedDocument.nodes`
    lines: list[str] = field(default_factory=list)
    children: list[int] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.lines).strip()


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    title: str
    page_count: int
    nodes: list[ParsedNode]  # reading order; a parent always comes before its children
    fallback: bool  # True: no numbered heading, one node per page

    @property
    def max_depth(self) -> int:
        return max((n.depth for n in self.nodes), default=0)


def _clean(line: str) -> str:
    return _SPACES.sub(" ", _PRIVATE_USE.sub(BULLET, line)).strip()


def _looks_like_title(title: str) -> bool:
    words = title.split()
    return (
        bool(words)
        and len(words) <= MAX_TITLE_WORDS
        and len(title) <= MAX_TITLE_CHARS
        and (title[0].isupper() or not title[0].isascii())  # Arabic has no case
        and title[-1] not in ".,;"
        and any(c.isalpha() for c in title)
    )


def heading(line: str) -> Heading | None:
    """The heading a line opens, by its numbering alone (the tree check comes later)."""
    text = _clean(line)
    for pattern in (_PREFIXED, _DOTTED, _TOP_DOT):
        m = pattern.match(text)
        if m:
            number, title = m.group(1), m.group(2).strip()
            if _looks_like_title(title):
                return Heading(number, title)
            return None
    return None


def _shape(line: str) -> str:
    return _DIGITS.sub("#", line)


def _zone(page: Sequence[str]) -> int:
    return min(RUNNING_ZONE, len(page) // 2)


def strip_running_lines(pages: Sequence[Sequence[str]]) -> list[list[str]]:
    """Each page without its header and footer lines (see the module docstring, step 2)."""
    pages = [[_clean(x) for x in p if _clean(x)] for p in pages]
    need = max(RUNNING_MIN_PAGES, math.ceil(RUNNING_SHARE * len(pages)))
    if len(pages) < need:
        return [list(p) for p in pages]
    # A shape counts once per page, wherever it is in that page's first/last few lines.
    # The first / last 8 lines, never past the middle of a short page (a top line is not
    # also counted as a bottom one).
    tops = Counter(s for p in pages for s in {_shape(x) for x in p[: _zone(p)]})
    bottoms = Counter(s for p in pages for s in {_shape(x) for x in p[len(p) - _zone(p) :]})
    out = []
    for p in pages:
        start, end = 0, len(p)
        while start < end and tops[_shape(p[start])] >= need:
            start += 1
        while end > start and bottoms[_shape(p[end - 1])] >= need:
            end -= 1
        out.append(list(p[start:end]))
    return out


def _fits(h: Heading, path: list[tuple[int, ...]]) -> bool:
    """Does `h` continue the numbering? `path` = the open sections, top level first; each
    entry is the last section number seen at that level (`[(7,), (7, 2)]`)."""
    parts = h.parts
    depth = len(parts)
    if depth > MAX_DEPTH or any(p == 0 for p in parts[1:]):
        return False
    if depth == 1:
        return not path or parts[0] == path[0][0] + 1
    if len(path) < depth - 1 or path[depth - 2] != parts[:-1]:
        return False  # its parent is not the section open one level up
    if len(path) >= depth and path[depth - 1][:-1] == parts[:-1]:
        return parts[-1] == path[depth - 1][-1] + 1  # the next sibling
    return parts[-1] == 1  # the first child


def build_tree(pages: Sequence[Sequence[str]], title: str) -> ParsedDocument:
    """The tree of a document whose pages are already cleaned (`strip_running_lines`)."""
    nodes: list[ParsedNode] = []
    path: list[tuple[int, ...]] = []
    stack: list[int] = []  # node indexes of the open sections, top level first
    current: int | None = None
    for page_no, lines in enumerate(pages, start=1):
        for line in lines:
            h = heading(line)
            if h is not None and _fits(h, path):
                depth = len(h.parts)
                del path[depth - 1 :]
                del stack[depth - 1 :]
                parent = stack[-1] if stack else None
                nodes.append(ParsedNode(h.section_no, h.title, depth, page_no, page_no, parent))
                current = len(nodes) - 1
                if parent is not None:
                    nodes[parent].children.append(current)
                path.append(h.parts)
                stack.append(current)
                continue
            if current is None:  # before the first heading: the cover
                nodes.append(ParsedNode(COVER, COVER_TITLE, 1, page_no, page_no, None))
                current = 0
            nodes[current].lines.append(line)
            nodes[current].page_end = page_no
    sectioned = [n for n in nodes if n.section_no != COVER]
    if not sectioned:
        return _per_page(pages, title)
    # A section's pages run to the end of its last subsection.
    for i in reversed(range(len(nodes))):
        for child in nodes[i].children:
            nodes[i].page_end = max(nodes[i].page_end, nodes[child].page_end)
    return ParsedDocument(title, len(pages), nodes, fallback=False)


def _per_page(pages: Sequence[Sequence[str]], title: str) -> ParsedDocument:
    nodes = [
        ParsedNode(f"p{n}", f"Page {n}", 1, n, n, None, list(lines))
        for n, lines in enumerate(pages, start=1)
        if lines
    ]
    return ParsedDocument(title, len(pages), nodes, fallback=True)


def read_pdf(data: bytes) -> tuple[str | None, list[list[str]]]:
    """The PDF's own title (metadata), and each page's text as lines."""
    reader = PdfReader(io.BytesIO(data))
    meta = reader.metadata
    meta_title = _clean(str(meta.title)) if meta is not None and meta.title else None
    pages = [(page.extract_text() or "").splitlines() for page in reader.pages]
    return meta_title or None, pages


def parse_pdf(data: bytes, fallback_title: str) -> ParsedDocument:
    """Read the PDF, drop its running heads, build the tree. The title is the PDF's own
    (metadata), else `fallback_title` (e.g. the file name)."""
    meta_title, raw_pages = read_pdf(data)
    if not raw_pages:
        raise ValueError("the PDF has no pages")
    pages = strip_running_lines(raw_pages)
    title = (meta_title or fallback_title)[:MAX_TITLE_CHARS]
    return build_tree(pages, title)
