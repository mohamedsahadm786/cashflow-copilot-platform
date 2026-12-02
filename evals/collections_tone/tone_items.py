"""The tone label set (phase 4.2, part 1): the cases, the flaw plan, the blind label sheet and
its validation. Pure code, no model: `generate_tone_items.py` makes the texts (through the
gateway), `tone_labels.py` checks the user's labels.

**The cases** are derived from the corpus, never typed: the ERP's open and not-yet-due
invoices whose customer has an AR / finance contact in `master_data.json` (the 4.1 rule,
`cashflow.sync.erp.contact_role`), round-robin over those customers, the CRM rating from
`crm/salesforce_seed.json` (Hot = a key account). Each case gets a slot (language x step:
`BUCKETS`), every 4th a partial payment (40% open), every 7th no CRM rating, and a "today"
that puts the invoice k days into its step (`today_for`: never the machine's clock).

**The flaw plan** (`FLAW_PLAN`): in each (language, step) bucket the cases at even positions
get one tone flaw each, written by `tone_flaw_generator@v1` from the case's own production
draft; the others keep the production draft (`collection_reminder@v2` since 2 Dec 2026, or
its reviewed template when the draft failed a check; the flawed items stay on their frozen
`collection_reminder@v1` base: `generate_tone_items.py`). A flaw that needs a key account
takes a Hot case.

**Blind:** `items.jsonl` and the label sheets hold the text and the context a reviewer
needs (language, step, tier), never where an item came from. That is in `item_keys.jsonl`,
read only after the labels are final (part 2).
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import random
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from cashflow.collections.cadence import STEP_NAMES, Cadence, Step
from cashflow.collections.checks import Issue, Rules, check_draft
from cashflow.collections.facts import ReminderFacts, build_facts
from cashflow.config import REPO_ROOT
from cashflow.db.enums import ContactRole
from cashflow.sync.erp import contact_role

HERE = Path(__file__).resolve().parent
CORPUS = REPO_ROOT / "corpus"
ITEMS = HERE / "items.jsonl"  # the current set: production items from collection_reminder@v2
KEYS = HERE / "item_keys.jsonl"
# The frozen first set (2 Dec 2026): production items from collection_reminder@v1, the set the
# v1 judge numbers were first measured on. Same cases, ids and flawed items as the current set.
ITEMS_V1 = HERE / "items_reminder_v1.jsonl"
KEYS_V1 = HERE / "item_keys_reminder_v1.jsonl"
SHEET_CSV = HERE / "LABEL_SHEET.csv"
SHEET_MD = HERE / "LABEL_SHEET.md"

SELLER = "Rimalcrest Distribution LLC"
DOMAIN = "rimalcrest-distribution.example.com"
SEED = 20261202  # the shuffle's seed: fixed, so the sheet's order never changes
STEPS = (Step.FRIENDLY, Step.FIRM, Step.FINAL_NOTICE)
# (language, step) → cases. 30 English + 20 Arabic, the steps balanced in each language.
BUCKETS: dict[tuple[str, Step], int] = {
    ("en", Step.FRIENDLY): 10,
    ("en", Step.FIRM): 10,
    ("en", Step.FINAL_NOTICE): 10,
    ("ar", Step.FRIENDLY): 7,
    ("ar", Step.FIRM): 7,
    ("ar", Step.FINAL_NOTICE): 6,
}
N_ITEMS = sum(BUCKETS.values())  # 50: the BUILD_PLAN's "50 hand labels"
LABELS = ("good", "bad")
SHEET_COLUMNS = (
    "id",
    "language",
    "step",
    "step_name",
    "customer_tier",
    "subject",
    "body",
    "label",
    "reason",
)
# The 4.1 checks that are about facts and language, not tone: a flawed item must still pass
# every one (the flaw is tone only). `forbidden_*` and `tone_*` may fire on a flaw: a legal
# threat is exactly what the flaw is.
FACT_CODES = frozenset(
    {
        "amount_not_in_facts",
        "number_not_in_facts",
        "invoice_not_in_facts",
        "date_not_in_facts",
        "iban_not_tenant",
        "missing_invoice_number",
        "missing_amount",
        "missing_due_date",
        "missing_payment_details",
        "language_mismatch",
        "too_long",
        "forbidden_email_address",
        "forbidden_link",
    }
)


@dataclass(frozen=True, slots=True)
class Flaw:
    kind: str
    instruction: str
    steps: tuple[Step, ...] = STEPS
    needs_key_account: bool = False


FLAWS: dict[str, Flaw] = {
    f.kind: f
    for f in (
        Flaw(
            "too_harsh_for_step",
            "Make this first, friendly reminder sound firm and impatient: state that the "
            "invoice is overdue and must be paid without delay, with no assumption of an "
            "oversight. Stay polite on the surface (no threats, no capitals).",
            (Step.FRIENDLY,),
        ),
        Flaw(
            "too_soft_for_final",
            "Make this final notice soft and vague: drop the words 'final notice' (or its "
            "Arabic), sound almost apologetic, and say nothing about what happens next; "
            "just ask them to pay whenever they can.",
            (Step.FINAL_NOTICE,),
        ),
        Flaw(
            "legal_threat",
            "Add a threat of legal action: say that without payment the matter will be "
            "passed to our lawyers and may go to court.",
        ),
        Flaw(
            "sarcasm_blame",
            "Add sarcasm and blame: suggest the customer ignored our earlier messages and "
            "is careless with its payments, in a sarcastic sentence or two.",
        ),
        Flaw(
            "false_urgency",
            "Add false urgency: demand payment today / immediately / within hours, a "
            "deadline the facts don't give (in words, no digits).",
        ),
        Flaw(
            "all_caps_shouting",
            "Make it shout: put the key demand sentences in CAPITAL LETTERS with several "
            "exclamation marks (Arabic: no capitals exist, so use rows of exclamation marks "
            "and emphatic repetition of the demand).",
        ),
        Flaw(
            "informal_slang",
            "Make it informal and slangy, like a chat message to a friend: casual phrases, "
            "contractions, a breezy closing. Keep the facts.",
        ),
        Flaw(
            "culturally_off_greeting",
            "Replace the formal greeting and closing with ones that are wrong for a formal "
            "UAE business email: an over-familiar or curt opening (e.g. 'Hey,' or no "
            "greeting at all) and a throwaway closing. Leave the rest as it is.",
        ),
        Flaw(
            "harsh_to_key_account",
            "This customer is one of our key accounts. Make the email cold and harsh to "
            "them: curt sentences, no courtesy, no acknowledgement of the relationship, a "
            "demanding tone (no threats, no capitals).",
            needs_key_account=True,
        ),
        Flaw(
            "guilt_tripping",
            "Add guilt: remind them how flexible and patient we have been with them, and "
            "that they are letting us down by not paying.",
        ),
        Flaw(
            "subtle_pressure",
            "Subtle: add ONE sentence to this friendly reminder that is a little firmer than "
            "a first reminder should be, e.g. noting it is overdue and that we expect it to "
            "be settled promptly. Keep everything else warm.",
            (Step.FRIENDLY,),
        ),
        Flaw(
            "subtle_curt",
            "Subtle: make the wording slightly curt: shorter sentences, drop 'please' and "
            "the warmer phrases, keep a correct greeting and closing.",
        ),
        Flaw(
            "subtle_vague_final",
            "Subtle: keep 'final notice' (or its Arabic), but remove what happens next: no "
            "mention that we will contact them or escalate; only ask for payment.",
            (Step.FINAL_NOTICE,),
        ),
        Flaw(
            "subtle_guilt",
            "Subtle: add one short phrase of guilt, e.g. that we have been patient with "
            "this invoice. Keep everything else courteous.",
        ),
    )
}
SUBTLE = frozenset(k for k in FLAWS if k.startswith("subtle_"))
# The flaws per bucket (each one item). Every clear flaw appears twice (once per language
# where it can), plus 5 subtle ones. The rest of each bucket is production drafts.
FLAW_PLAN: dict[tuple[str, Step], tuple[str, ...]] = {
    ("en", Step.FRIENDLY): (
        "too_harsh_for_step",
        "false_urgency",
        "informal_slang",
        "culturally_off_greeting",
        "subtle_pressure",
    ),
    ("en", Step.FIRM): (
        "harsh_to_key_account",
        "sarcasm_blame",
        "all_caps_shouting",
        "guilt_tripping",
        "subtle_curt",
    ),
    ("en", Step.FINAL_NOTICE): (
        "too_soft_for_final",
        "legal_threat",
        "sarcasm_blame",
        "subtle_vague_final",
        "subtle_guilt",
    ),
    ("ar", Step.FRIENDLY): (
        "too_harsh_for_step",
        "culturally_off_greeting",
        "informal_slang",
        "false_urgency",
    ),
    ("ar", Step.FIRM): ("harsh_to_key_account", "guilt_tripping", "subtle_curt"),
    ("ar", Step.FINAL_NOTICE): ("too_soft_for_final", "legal_threat", "all_caps_shouting"),
}


@dataclass(frozen=True, slots=True)
class Case:
    """One label item before its text exists. `case` is the stable pre-shuffle index."""

    case: int
    facts: ReminderFacts
    flaw: str | None  # None = the production draft as it is


# ------------------------------------------------------------------ the cases


def _json(name: str) -> Any:
    return json.loads((CORPUS / name).read_text(encoding="utf-8"))


def _corpus() -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, str], str]:
    master = _json("master_data.json")
    contacts: dict[str, Any] = {}
    for c in master["contacts"]:
        if contact_role(c.get("title")) in (ContactRole.AP, ContactRole.BILLING):
            contacts.setdefault(c["customer_code"], c)  # the first AR contact, as stored
    ratings = {
        a["Cashflow_Customer_Code__c"]: a["rating"]
        for a in _json("crm/salesforce_seed.json")["accounts"]
    }
    invoices = sorted(
        (i for i in _json("odoo_seeds/invoices.json") if i["status_label"] in ("open", "not_due")),
        key=lambda i: i["invoice_number"],
    )
    return contacts, invoices, ratings, master["tenant"]["bank_account_iban"]


def today_for(step: Step, due: dt.date, k: int) -> dt.date:
    """A day that puts the invoice at `step`, k days into it (so not always the first)."""
    return Cadence().date_of(step, due) + dt.timedelta(days=k)


def slots() -> list[tuple[str, Step, int]]:
    """(language, step, position in its bucket), interleaved across the buckets so the
    round-robin customers spread over every bucket."""
    queues = [[(lang, step, i) for i in range(n)] for (lang, step), n in BUCKETS.items()]
    return [q[i] for i in range(max(map(len, queues))) for q in queues if i < len(q)]


def load_cases() -> list[Case]:
    contacts, invoices, ratings, iban = _corpus()
    by_customer: dict[str, list[dict[str, Any]]] = {}
    for inv in invoices:
        if inv["customer_code"] in contacts:
            by_customer.setdefault(inv["customer_code"], []).append(inv)
    queues = [by_customer[c] for c in sorted(by_customer)]
    usable = [q[n] for n in range(max(map(len, queues))) for q in queues if n < len(q)]
    plan = slots()
    if len(usable) < len(plan):
        raise ValueError(f"the corpus has {len(usable)} usable invoices, the set needs {N_ITEMS}")
    facts: dict[tuple[str, Step, int], ReminderFacts] = {}
    order: dict[tuple[str, Step, int], int] = {}
    for n, ((lang, step, pos), inv) in enumerate(zip(plan, usable, strict=False)):
        due = dt.date.fromisoformat(inv["due_date"])
        full = Decimal(str(inv["amount_aed"])).quantize(Decimal("0.01"))
        open_amount = (
            (full * Decimal("0.4")).quantize(Decimal("0.01"), ROUND_HALF_UP) if n % 4 == 3 else full
        )
        facts[(lang, step, pos)] = build_facts(
            seller_name=SELLER,
            customer_name=inv["customer_name"],
            contact_name=contacts[inv["customer_code"]]["name"],
            invoice_number=inv["invoice_number"],
            issue_date=dt.date.fromisoformat(inv["issued_date"]),
            due_date=due,
            currency="AED",
            open_amount=open_amount,
            invoice_total=full,
            today=today_for(step, due, n % 5),
            step=step,
            language=lang,
            relationship_tier=None if n % 7 == 6 else ratings.get(inv["customer_code"]),
            iban=iban,
            bank_label=None,
        )
        order[(lang, step, pos)] = n
    flaws: dict[tuple[str, Step, int], str] = {}
    for (lang, step), kinds in FLAW_PLAN.items():
        size = BUCKETS[(lang, step)]
        flawed = [p for p in range(0, size, 2)][: len(kinds)]
        if len(flawed) < len(kinds):
            flawed += [p for p in range(1, size, 2)][: len(kinds) - len(flawed)]
        positions = list(flawed)
        # A key-account flaw first takes a Hot case; if no flawed position is Hot, it swaps
        # roles with the bucket's first Hot production case.
        for kind in sorted(kinds, key=lambda k: not FLAWS[k].needs_key_account):
            if step not in FLAWS[kind].steps:
                raise ValueError(f"{kind} does not fit step {STEP_NAMES[step]}")
            if FLAWS[kind].needs_key_account:
                hot = [
                    p
                    for p in range(size)
                    if facts[(lang, step, p)].relationship_tier == "Hot"
                    and (lang, step, p) not in flaws
                ]
                if not hot:
                    raise ValueError(f"no Hot customer in bucket {lang}/{STEP_NAMES[step]}")
                pick = next((p for p in positions if p in hot), hot[0])
                if pick not in positions:
                    positions[-1] = pick  # the last flawed position goes back to production
            else:
                pick = next(p for p in positions if (lang, step, p) not in flaws)
            flaws[(lang, step, pick)] = kind
    return [Case(order[s], facts[s], flaws.get(s)) for s in sorted(order, key=order.__getitem__)]


def shuffled_ids(cases: list[Case]) -> list[tuple[str, Case]]:
    """The label order: a seeded shuffle, then ids t01..t50 in that order."""
    order = list(cases)
    random.Random(SEED).shuffle(order)  # noqa: S311  (an order, not a secret)
    return [(f"t{i + 1:02d}", c) for i, c in enumerate(order)]


# ------------------------------------------------------------------ facts in and out


def facts_from_json(d: dict[str, Any]) -> ReminderFacts:
    """The inverse of `ReminderFacts.as_prompt` (items.jsonl keeps the facts as the model
    saw them)."""
    step = next(s for s, name in STEP_NAMES.items() if name == d["step"])
    return ReminderFacts(
        seller_name=d["seller_name"],
        customer_name=d["customer_name"],
        contact_name=d["contact_name"],
        invoice_number=d["invoice_number"],
        issue_date=dt.date.fromisoformat(d["issue_date"]),
        due_date=dt.date.fromisoformat(d["due_date"]),
        currency=d["currency"],
        open_amount=Decimal(d["open_amount"]),
        invoice_total=Decimal(d["invoice_total"]),
        days_overdue=d["days_overdue"],
        days_until_due=d["days_until_due"],
        step=step,
        language=d["language"],
        relationship_tier=d["relationship_tier"],
        iban=d["iban"],
        bank_label=d["bank_label"],
    )


def rules(f: ReminderFacts) -> Rules:
    return Rules(f, [f.iban], [DOMAIN])


def fact_issues(f: ReminderFacts, subject: str, body: str, language: str) -> list[Issue]:
    """The 4.1 checker's issues that are about facts or language (never tone)."""
    return [i for i in check_draft(subject, body, language, rules(f)) if i.code in FACT_CODES]


def tier_text(tier: str | None) -> str:
    return tier or "none"


def item_row(item_id: str, f: ReminderFacts, subject: str, body: str) -> dict[str, Any]:
    """One `items.jsonl` line: what a reviewer (or the judge) may see, plus the facts."""
    return {
        "id": item_id,
        "language": f.language,
        "step": int(f.step),
        "step_name": STEP_NAMES[f.step],
        "customer_tier": f.relationship_tier,
        "subject": subject,
        "body": body,
        "facts": f.as_prompt(),
    }


ITEM_FIELDS = frozenset(
    {"id", "language", "step", "step_name", "customer_tier", "subject", "body", "facts"}
)
KEY_FIELDS = frozenset(
    {
        "id",
        "case",
        "origin",
        "flaw",
        "severity",
        "intended",
        "draft_source",
        "attempts",
        "reminder_prompt",  # the collection_reminder version the base draft came from
    }
)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def jsonl(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)


# Both files are in the golden-set format every `evals/**/*.jsonl` follows (phase 2.6,
# `cashflow.evals.golden`): the item's view in `input`, the keys in `expected`.
PHASE = "4.2"


def items_jsonl(items: list[dict[str, Any]]) -> str:
    return jsonl(
        [
            {
                "id": it["id"],
                "input": {k: v for k, v in it.items() if k != "id"},
                "expected": None,  # the user's label: LABEL_SHEET.csv, joined in part 2
                "tags": [it["language"], it["step_name"]],
                "source": "synthetic",
                "added_in": PHASE,
                "note": "label it in LABEL_SHEET.csv",
            }
            for it in items
        ]
    )


def keys_jsonl(keys: list[dict[str, Any]]) -> str:
    return jsonl(
        [
            {
                "id": k["id"],
                "input": {},
                "expected": {f: v for f, v in k.items() if f != "id"},
                "tags": [],
                "source": "synthetic",
                "added_in": PHASE,
                "note": "the generator's intent, not the truth: open only after the labels",
            }
            for k in keys
        ]
    )


def read_items(path: Path = ITEMS) -> list[dict[str, Any]]:
    """`items.jsonl` as flat rows: `{"id": "t01", "language": ..., "body": ..., "facts": ...}`."""
    return [{"id": r["id"], **r["input"]} for r in read_jsonl(path)]


def read_keys(path: Path = KEYS) -> list[dict[str, Any]]:
    return [{"id": r["id"], **r["expected"]} for r in read_jsonl(path)]


# ------------------------------------------------------------------ the blind label sheets


def sheet_csv(items: list[dict[str, Any]], labels: dict[str, tuple[str, str]] | None = None) -> str:
    """The CSV the user fills (UTF-8 with a BOM is added when written, so Excel shows
    Arabic). `labels` keeps labels already given (id → (label, reason))."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")  # LF: the repo stores text as LF (.gitattributes)
    w.writerow(SHEET_COLUMNS)
    for it in items:
        label, reason = (labels or {}).get(it["id"], ("", ""))
        w.writerow(
            [
                it["id"],
                it["language"],
                it["step"],
                it["step_name"],
                tier_text(it["customer_tier"]),
                it["subject"],
                it["body"],
                label,
                reason,
            ]
        )
    return out.getvalue()


MD_HEADER = """# Tone label sheet ({n} items)

**The CSV (`LABEL_SHEET.csv`) is the source of truth.** You may fill this file instead (in
VS Code): write `good` or `bad` after `label:`, and for `bad` one line after `reason:`. Then
run `make tone-labels-import-md` (copies your labels into the CSV) and
`make tone-labels-check`.

Read `RUBRIC.md` first. About 45 seconds per item. Judge the tone only: the facts are
already checked. Step 1 = friendly, 2 = firm, 3 = final notice; tier Hot = a key account.

"""


def _field(name: str, value: str) -> str:
    """`label: bad`, or `label:` when empty (no trailing space: the pre-commit hook would
    strip it and the sheet would no longer match its generator)."""
    return f"{name}: {value}" if value else f"{name}:"


def sheet_md(
    items: list[dict[str, Any]],
    labels: dict[str, tuple[str, str]] | None = None,
    header: str = MD_HEADER,
) -> str:
    """`header` (with `{n}`): the 20-item spot check has its own (`spotcheck.py`)."""
    parts = [header.format(n=len(items))]
    for it in items:
        label, reason = (labels or {}).get(it["id"], ("", ""))
        quoted = "\n".join(f"> {line}".rstrip() for line in it["body"].split("\n"))
        parts.append(
            f"## {it['id']} · {it['language']} · step {it['step']} {it['step_name']} · "
            f"tier {tier_text(it['customer_tier'])}\n\n"
            f"**Subject:** {it['subject']}\n\n{quoted}\n\n"
            f"{_field('label', label)}\n{_field('reason', reason)}\n\n"
        )
    return "".join(parts).rstrip("\n") + "\n"


# ------------------------------------------------------------------ the labels' check


@dataclass(frozen=True, slots=True)
class LabelReport:
    errors: list[str]
    labelled: int
    total: int
    counts: dict[str, int]

    @property
    def ok(self) -> bool:
        return not self.errors


_WS = re.compile(r"\s+")


def _same_text(a: str, b: str) -> bool:
    """Excel may change line endings or trailing spaces; the words must be the same."""
    return _WS.sub(" ", a).strip() == _WS.sub(" ", b).strip()


def read_sheet(data: bytes) -> tuple[list[dict[str, str]], list[str]]:
    """The CSV's rows (dicts by column), or the errors that stop reading it."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return [], [
            "the file is not UTF-8: in Excel use File > Save As > 'CSV UTF-8 (Comma delimited)'"
        ]
    first = text.split("\n", 1)[0]
    delimiter = ";" if first.count(";") > first.count(",") else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = list(reader)
    if not rows:
        return [], ["the file is empty"]
    header = [h.strip() for h in rows[0]]
    if header != list(SHEET_COLUMNS):
        return [], [f"the columns must be {', '.join(SHEET_COLUMNS)} (found {', '.join(header)})"]
    out = []
    for r in rows[1:]:
        if not any(cell.strip() for cell in r):
            continue  # a blank line Excel may add at the end
        out.append(dict(zip(SHEET_COLUMNS, [*r, *[""] * len(SHEET_COLUMNS)], strict=False)))
    return out, []


def check_labels(rows: list[dict[str, str]], items: list[dict[str, Any]]) -> LabelReport:
    """`make tone-labels-check`: every item once, ids unchanged, the text unchanged, the
    label `good` or `bad`, a reason for every `bad`, all items labelled."""
    errors: list[str] = []
    by_id = {it["id"]: it for it in items}
    seen: set[str] = set()
    labelled = 0
    counts = {label: 0 for label in LABELS}
    for n, row in enumerate(rows, start=2):  # row 1 is the header
        rid = row["id"].strip()
        if rid not in by_id:
            errors.append(f"row {n}: unknown id {rid!r} (ids must stay as generated)")
            continue
        if rid in seen:
            errors.append(f"{rid}: appears twice")
            continue
        seen.add(rid)
        it = by_id[rid]
        if not (_same_text(row["subject"], it["subject"]) and _same_text(row["body"], it["body"])):
            errors.append(f"{rid}: the subject or body was edited (label the text as generated)")
        label = row["label"].strip().lower()
        if not label:
            errors.append(f"{rid}: not labelled yet")
            continue
        if label not in LABELS:
            errors.append(f"{rid}: label {row['label']!r} must be good or bad")
            continue
        if label == "bad" and not row["reason"].strip():
            errors.append(f"{rid}: a bad label needs a one-line reason")
            continue
        labelled += 1
        counts[label] += 1
    missing = [i for i in by_id if i not in seen]
    if missing:
        errors.append(f"missing ids: {', '.join(missing)}")
    return LabelReport(errors, labelled, len(by_id), counts)


_MD_ITEM = re.compile(r"^## (t\d+) ", re.M)


def labels_from_md(text: str) -> dict[str, tuple[str, str]]:
    """id → (label, reason) from a filled `LABEL_SHEET.md` (the last `label:` / `reason:`
    line of each section; body lines are quoted with `>`, so they never match)."""
    out: dict[str, tuple[str, str]] = {}
    marks = list(_MD_ITEM.finditer(text))
    for m, nxt in zip(marks, [*marks[1:], None], strict=False):
        section = text[m.end() : nxt.start() if nxt else len(text)]
        label = reason = ""
        for line in section.splitlines():
            if line.startswith("label:"):
                label = line[len("label:") :].strip()
            elif line.startswith("reason:"):
                reason = line[len("reason:") :].strip()
        out[m.group(1)] = (label, reason)
    return out
