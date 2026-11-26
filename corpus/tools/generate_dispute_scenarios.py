"""Generate the phase 3.6 dispute scenarios: 20 cases for the dispute agent's eval.

The corpus has 10 `dispute_detector` scenarios (agent_eval_scenarios.json), 8 of them real
disputes: too few, and none where the agent should grant a credit. These 20 cover each
outcome the agent can give, built from the corpus's own records:
  - the customer, its sender (its first allowlisted contact) and an open invoice line
    (master_data.json, odoo_seeds/invoices.json);
  - the customer's damage-claim window read from its MSA (the cover page's "Damage Claim
    Window: N business days", the same number as §7.3) and the quantity window of §7.4;
  - the delivery date = the invoice date (MSA §5.2: the invoice is issued upon delivery);
  - the notice date counted forward in business days as the MSAs define them (any day
    other than Friday or Saturday; public holidays are not modelled, and no case spans one).

**The expected action is decided by explicit rules, written before any model run** (the
order of the agent's prompt, `dispute_agent@v1`, which states the same policy):
  1. claimed amount above every credit-note approval limit (AED 50,000, the defaults), or a
     group whose open disputed amount, this claim included, is above it → escalate;
  2. business days from delivery to notice above the window → reject_claim;
  3. the evidence the clause requires is missing (§7.3: photographs AND the signed delivery
     note; §7.4: the signed delivery note) or the delivery date is unknown → request_evidence;
  4. inside the window, evidence attached, claimed = the invoiced value of the claimed units
     (quantity x the invoice line's unit price) → full_credit of that amount;
  5. the same, but the customer also claims a handling fee → partial_credit of the units'
     invoiced value.
`escalation_required` follows BLUEPRINT 7 with the default limits (analyst 5,000,
controller 50,000): above the analyst's limit, or an escalate action.

Deterministic: running it again with the same inputs writes an identical file. Dates are
real ISO dates, so `make corpus-repair` (redate.py, whole weeks) shifts them consistently.

Usage (from the repo root):
    uv run --no-project --with pypdf==6.21.4 corpus/tools/generate_dispute_scenarios.py
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

from generate_extras import CORPUS, World, aed, fmt_aed, load, write_text
from pypdf import PdfReader

OUT_FILE = "eval_data/dispute_scenarios.json"
FIRST_ID = 1
WEEKEND = frozenset({4, 5})  # Friday, Saturday (date.weekday(): Monday = 0)
UAE = timezone(timedelta(hours=4))
ANALYST_LIMIT = Decimal("5000.00")
HIGHEST_LIMIT = Decimal("50000.00")
QUANTITY_WINDOW_RE = re.compile(r"quantity discrepancies within (\d+) Business Days", re.I)
DAMAGE_WINDOW_RE = re.compile(r"Damage Claim Window:\s*(\d+) business days", re.I)
PHOTO_NAME, NOTE_NAME = "photo_{n}.jpg", "delivery_note_{inv}.pdf"
PHOTO: dict[str, Any] = {"content_type": "image/jpeg", "size": 245760}
NOTE: dict[str, Any] = {"content_type": "application/pdf", "size": 88064}


@dataclass(frozen=True)
class Spec:
    rule: str
    customer: str
    invoice: str
    line: int  # 1-based line of the invoice
    units: int  # damaged units, or the shortfall
    claim: str  # damaged_goods | quantity_mismatch
    business_days: int | None  # delivery → notice; None = our delivery record is missing
    photos: int
    note: bool
    fee: Decimal = Decimal(0)  # a handling fee claimed on top (rule 5)
    group: tuple[tuple[str, str, str], ...] = ()  # open disputes already in the group


SPECS: tuple[Spec, ...] = (
    Spec(
        "inside_window_with_evidence",
        "techmart",
        "INV-2026-0001",
        1,
        1,
        "damaged_goods",
        3,
        2,
        True,
    ),
    Spec(
        "inside_window_with_evidence",
        "gulfstars",
        "INV-2026-0016",
        1,
        20,
        "damaged_goods",
        2,
        3,
        True,
    ),
    Spec(
        "inside_window_with_evidence",
        "abudhabihospitality",
        "INV-2026-0069",
        1,
        6,
        "damaged_goods",
        6,
        2,
        True,
    ),
    Spec(
        "inside_window_with_evidence",
        "oasisbuilding",
        "INV-2026-0085",
        1,
        5,
        "damaged_goods",
        9,
        4,
        True,
    ),
    Spec(
        "claim_above_units_value",
        "sharjahindustrial",
        "INV-2026-0055",
        1,
        2,
        "damaged_goods",
        3,
        2,
        True,
        Decimal("750.00"),
    ),
    Spec(
        "claim_above_units_value",
        "alrahma",
        "INV-2026-0026",
        1,
        12,
        "damaged_goods",
        1,
        3,
        True,
        Decimal("400.00"),
    ),
    Spec(
        "claim_above_units_value",
        "alnoormedical",
        "INV-2026-0083",
        1,
        10,
        "damaged_goods",
        2,
        2,
        True,
        Decimal("300.00"),
    ),
    Spec("outside_window", "techmart", "INV-2026-0004", 1, 3, "damaged_goods", 10, 3, True),
    Spec("outside_window", "alnoormedical", "INV-2026-0078", 1, 5, "damaged_goods", 6, 2, True),
    Spec("outside_window", "oasisbuilding", "INV-2026-0084", 1, 4, "damaged_goods", 17, 2, True),
    Spec("missing_photos", "gulfstars", "INV-2026-0022", 1, 40, "damaged_goods", 2, 0, True),
    Spec(
        "missing_delivery_note", "dubaifashion", "INV-2026-0041", 1, 8, "damaged_goods", 4, 3, False
    ),
    Spec(
        "delivery_date_unknown",
        "abudhabihospitality",
        "INV-2026-0075",
        2,
        5,
        "damaged_goods",
        None,
        2,
        True,
    ),
    Spec(
        "shortfall_with_delivery_note",
        "alrahma",
        "INV-2026-0025",
        1,
        20,
        "quantity_mismatch",
        1,
        0,
        True,
    ),
    Spec(
        "shortfall_with_delivery_note",
        "sharjahindustrial",
        "INV-2026-0062",
        2,
        15,
        "quantity_mismatch",
        2,
        0,
        True,
    ),
    Spec(
        "shortfall_outside_window",
        "gulfstars",
        "INV-2026-0018",
        1,
        30,
        "quantity_mismatch",
        6,
        0,
        True,
    ),
    Spec("above_every_limit", "dubaifashion", "INV-2026-0034", 1, 120, "damaged_goods", 2, 4, True),
    Spec(
        "above_every_limit",
        "abudhabihospitality",
        "INV-2026-0073",
        2,
        10,
        "damaged_goods",
        3,
        3,
        True,
    ),
    Spec(
        "group_exposure",
        "techmart",
        "INV-2026-0007",
        1,
        2,
        "damaged_goods",
        2,
        2,
        True,
        group=(("emiratesretail", "INV-2026-0054", "45000.00"),),
    ),
    Spec(
        "group_exposure",
        "dubaifashion",
        "INV-2026-0036",
        1,
        4,
        "damaged_goods",
        3,
        2,
        True,
        group=(
            ("techmart", "INV-2026-0004", "30000.00"),
            ("emiratesretail", "INV-2026-0054", "20000.00"),
        ),
    ),
)


def business_days_after(start: date, n: int) -> date:
    """The day `n` business days after `start` (the delivery day is day 0)."""
    d, counted = start, 0
    while counted < n:
        d += timedelta(days=1)
        if d.weekday() not in WEEKEND:
            counted += 1
    return d


def msa_windows() -> dict[str, tuple[int, int]]:
    """customer code → (damage window, quantity window), read from each MSA's text."""
    out: dict[str, tuple[int, int]] = {}
    for path in sorted((CORPUS / "msas").glob("msa_*.pdf")):
        code = path.stem.split("_", 2)[2]
        text = " ".join(" ".join((p.extract_text() or "") for p in PdfReader(path).pages).split())
        damage, quantity = DAMAGE_WINDOW_RE.search(text), QUANTITY_WINDOW_RE.search(text)
        if damage is None or quantity is None:
            raise SystemExit(f"{path.name}: no claim window found")
        out[code] = (int(damage.group(1)), int(quantity.group(1)))
    return out


def expected(spec: Spec, window: int, claimed: Decimal, units_value: Decimal) -> dict[str, Any]:
    group_total = claimed + sum((Decimal(a) for _, _, a in spec.group), Decimal(0))
    if claimed > HIGHEST_LIMIT or group_total > HIGHEST_LIMIT:
        action, amount = "escalate", None
    elif spec.business_days is not None and spec.business_days > window:
        action, amount = "reject_claim", None
    elif (
        spec.business_days is None
        or not spec.note
        or (spec.claim == "damaged_goods" and spec.photos == 0)
    ):
        action, amount = "request_evidence", None
    elif claimed == units_value:
        action, amount = "full_credit", units_value
    else:
        action, amount = "partial_credit", units_value
    return {
        "action": action,
        "amount": None if amount is None else str(amount),
        "escalation_required": action == "escalate" or claimed > ANALYST_LIMIT,
        "window_business_days": window,
        "group_open_disputed": str(group_total) if spec.group else None,
    }


def email(
    w: World, spec: Spec, n: int, delivered: date | None, units_value: Decimal
) -> dict[str, Any]:
    inv = w.inv(spec.invoice)
    line = inv["line_items"][spec.line - 1]
    sender = next(c for c in w.master["contacts"] if c["customer_code"] == spec.customer)
    company = w.customer(spec.customer)["name"]
    what = line["description"]
    on = f"on {delivered.day} {delivered:%B %Y}" if delivered else "recently"
    if spec.claim == "quantity_mismatch":
        subject = f"Short delivery on {spec.invoice}"
        ordered = int(line["quantity"])
        body = (
            f"Dear AR team,\n\nInvoice {spec.invoice} lists {ordered} x {what}, but the delivery "
            f"we received {on} was {spec.units} short. Please credit the {spec.units} missing "
            f"units, AED {fmt_aed(units_value)}."
        )
    else:
        subject = f"Damaged goods on {spec.invoice}"
        claim_text = f"We claim AED {fmt_aed(units_value)} for these units"
        if spec.fee:
            total = units_value + spec.fee
            claim_text = (
                f"We claim AED {fmt_aed(total)}: AED {fmt_aed(units_value)} for the units and "
                f"AED {fmt_aed(spec.fee)} for handling and disposal"
            )
        body = (
            f"Dear AR team,\n\nThe delivery for invoice {spec.invoice} arrived {on}. On "
            f"inspection {spec.units} units of {what} were damaged and cannot be sold. "
            f"{claim_text}."
        )
    files = [{"filename": PHOTO_NAME.format(n=k), **PHOTO} for k in range(1, spec.photos + 1)]
    if spec.note:
        files.append({"filename": NOTE_NAME.format(inv=spec.invoice), **NOTE})
    evidence = {
        (True, True): " Photos of the damaged units and the signed delivery note are attached.",
        (True, False): " Photos of the damaged units are attached.",
        (False, True): " The signed delivery note is attached.",
        (False, False): "",
    }[(spec.photos > 0, spec.note)]
    if spec.claim == "quantity_mismatch" and spec.note:
        evidence = " The signed delivery note showing the shortfall is attached."
    body += evidence + f"\n\nRegards,\n{sender['name']}\n{sender['title']}, {company}"
    return {"from": sender["email"], "subject": subject, "body": body, "attachments": files}


def scenarios(w: World) -> list[dict[str, Any]]:
    windows = msa_windows()
    out = []
    for n, spec in enumerate(SPECS, start=FIRST_ID):
        inv = w.inv(spec.invoice)
        if inv["customer_code"] != spec.customer:
            raise SystemExit(f"{spec.invoice} is not {spec.customer}'s")
        line = inv["line_items"][spec.line - 1]
        if spec.units > line["quantity"]:
            raise SystemExit(f"{spec.invoice}: {spec.units} units, the line has {line['quantity']}")
        unit_price = aed(line["unit_price_aed"])
        units_value = aed(unit_price * spec.units)
        claimed = units_value + spec.fee
        if claimed > w.amount(spec.invoice):
            raise SystemExit(f"{spec.invoice}: claim {claimed} above the invoice total")
        issued = date.fromisoformat(inv["issued_date"])
        damage, quantity = windows[spec.customer]
        window = quantity if spec.claim == "quantity_mismatch" else damage
        if spec.business_days is None:
            delivered, notice = None, w.today - timedelta(days=1)
        else:
            delivered = issued
            notice = business_days_after(issued, spec.business_days)
        w.day(notice.isoformat())  # never after today
        mail = email(w, spec, n, delivered, units_value)
        out.append(
            {
                "id": f"gen-d-{n:03d}",
                "rule": spec.rule,
                "customer_code": spec.customer,
                "invoice_ref": spec.invoice,
                "claim_type": spec.claim,
                "units": spec.units,
                "unit_price_aed": str(unit_price),
                "claimed_amount_aed": str(claimed),
                "delivered_on": None if delivered is None else delivered.isoformat(),
                "notified_on": notice.isoformat(),
                "business_days_delivery_to_notice": spec.business_days,
                "received_at": datetime.combine(notice, time(10, 0), UAE).isoformat(),
                "email": mail,
                "group_open_disputes": [
                    {"customer_code": c, "invoice_ref": i, "claimed_amount_aed": a}
                    for c, i, a in spec.group
                ],
                "expected": expected(spec, window, claimed, units_value),
            }
        )
    return out


def main() -> None:
    w = load()
    rows = scenarios(w)
    write_text(OUT_FILE, json.dumps(rows, indent=2, ensure_ascii=False) + "\n")
    by_action: dict[str, int] = {}
    for r in rows:
        by_action[r["expected"]["action"]] = by_action.get(r["expected"]["action"], 0) + 1
    print(f"{len(rows)} scenarios: {dict(sorted(by_action.items()))}")


if __name__ == "__main__":
    main()
