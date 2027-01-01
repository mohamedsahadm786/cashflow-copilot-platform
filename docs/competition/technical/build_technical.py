"""Build the technical PDF for the competition: how the product works, in drawings.

    uv run --no-project --with pillow==12.0.0 python docs/competition/technical/build_technical.py

Output (not committed): docs/competition/submission/upload/3_Technical_Document.pdf
The portal asks for "supporting technical documentation, architecture diagrams, workflow
diagrams"; the terms ask for a summary of the idea and the component elements. Every box is
checked against the code; every number is a row of ../06_PROOF_TRACKER.md.
"""

from __future__ import annotations

import html
import subprocess
from pathlib import Path

from PIL import ImageFont

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "submission" / "upload" / "3_Technical_Document.pdf"
EDGE = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
FONTS = Path("C:/Windows/Fonts")
LINK = "mohamedsahadm786.github.io/cashflow-copilot-demo"

# fill, line, title colour
GREY = ("#F1F5F9", "#CBD5E1", "#1E293B")
WHITE = ("#FFFFFF", "#CBD5E1", "#1E293B")
GREEN = ("#D1FAE5", "#34D399", "#065F46")
BLUE = ("#DBEAFE", "#60A5FA", "#1E40AF")
AMBER = ("#FEF3C7", "#FBBF24", "#92400E")
RED = ("#FEE2E2", "#F87171", "#991B1B")
DARK = ("#047857", "#047857", "#FFFFFF")
NAVY = ("#0F172A", "#0F172A", "#FFFFFF")
OFF = ("#FFFFFF", "#94A3B8", "#64748B")


def width(text: str, size: float, bold: bool) -> float:
    font = ImageFont.truetype(str(FONTS / ("seguisb.ttf" if bold else "segoeui.ttf")), 100)
    return font.getlength(text) * size / 100


class Svg:
    """A 1000-unit-wide drawing. A label that does not fit its box stops the build."""

    def __init__(self, height: int) -> None:
        self.h, self.parts = height, []

    def text(self, x, y, s, size=17, color="#1E293B", bold=False, anchor="middle") -> None:
        weight = 600 if bold else 400
        self.parts.append(
            f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{color}" '
            f'font-weight="{weight}" text-anchor="{anchor}">{html.escape(s)}</text>'
        )

    def lines(self, cx, cy, title, sub, color, size, limit) -> None:
        rows = [(t, size, True) for t in title] + [(t, size - 2.5, False) for t in sub]
        for t, sz, b in rows:
            if width(t, sz, b) > limit:
                raise SystemExit(f"too wide ({width(t, sz, b):.0f} > {limit:.0f}): {t}")
        step = size * 1.24
        y = cy - step * (len(rows) - 1) / 2 + size * 0.35
        for t, sz, b in rows:
            self.text(cx, y, t, sz, color if b or color == "#FFFFFF" else "#475569", b)
            y += step

    def box(self, x, y, w, h, title, sub=(), style=WHITE, size=17, dashed=False) -> None:
        title = [title] if isinstance(title, str) else list(title)
        sub = [sub] if isinstance(sub, str) else list(sub)
        dash = ' stroke-dasharray="7 5"' if dashed else ""
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" fill="{style[0]}" '
            f'stroke="{style[1]}" stroke-width="1.6"{dash}/>'
        )
        self.lines(x + w / 2, y + h / 2, title, sub, style[2], size, w - 12)

    def group(self, x, y, w, h, label, color="#047857", dashed=False) -> None:
        dash = ' stroke-dasharray="7 5"' if dashed else ""
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="none" '
            f'stroke="{color}" stroke-width="2"{dash}/>'
        )
        self.text(x + 14, y + 25, label, 16, color, True, "start")

    def ask(self, cx, cy, w, h, lines, size=16.5, style=GREEN) -> None:
        pts = f"{cx - w / 2},{cy} {cx},{cy - h / 2} {cx + w / 2},{cy} {cx},{cy + h / 2}"
        self.parts.append(
            f'<polygon points="{pts}" fill="{style[0]}" stroke="{style[1]}" stroke-width="1.8"/>'
        )
        self.lines(cx, cy, lines, [], style[2], size, w * 0.74)

    def go(self, *pts, label="", at=None, color="#475569", dashed=False, both=False) -> None:
        d = "M" + " L".join(f"{x} {y}" for x, y in pts)
        dash = ' stroke-dasharray="7 5"' if dashed else ""
        start = ' marker-start="url(#s)"' if both else ""
        self.parts.append(
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2.2"{dash} '
            f'marker-end="url(#a)"{start}/>'
        )
        if label:
            x, y = at
            w = width(label, 15, True) + 10
            self.parts.append(
                f'<rect x="{x - w / 2:.1f}" y="{y - 12}" width="{w:.1f}" height="21" fill="#fff"/>'
            )
            self.text(x, y + 4, label, 15, "#0F172A", True)

    def line(self, *pts) -> None:
        d = "M" + " L".join(f"{x} {y}" for x, y in pts)
        self.parts.append(f'<path d="{d}" fill="none" stroke="#475569" stroke-width="2.2"/>')

    def num(self, x, y, n) -> None:
        self.parts.append(f'<circle cx="{x}" cy="{y}" r="12.5" fill="#0F172A"/>')
        self.text(x, y + 5.2, str(n), 14.5, "#FFFFFF", True)

    def out(self) -> str:
        head = "".join(
            f'<marker id="{i}" viewBox="0 0 10 10" refX="{r}" refY="5" markerWidth="6.5" '
            f'markerHeight="6.5" orient="{o}"><path d="M0 0L10 5L0 10z" fill="#475569"/></marker>'
            for i, r, o in (("a", 9, "auto"), ("s", 9, "auto-start-reverse"))
        )
        return (
            f'<svg viewBox="-2 0 1004 {self.h}" width="100%"><defs>{head}</defs>'
            + "".join(self.parts)
            + "</svg>"
        )


def system_map() -> str:
    s = Svg(590)
    s.text(95, 20, "FROM THE CUSTOMER", 14.5, "#64748B", True)
    for i, (t, u) in enumerate(
        [
            ("Mailbox (Gmail)", "customer e-mails"),
            ("Bank file", "MT940, camt.053, CSV"),
            ("Contracts, policies", "PDF files"),
            ("Accounting (Odoo)", "invoices, contacts"),
            ("Sales (Salesforce)", "open deals"),
        ]
    ):
        s.box(0, 34 + i * 84, 190, 68, t, u, GREY, 17)
    s.group(232, 34, 536, 536, "CASHFLOW COPILOT")
    s.box(252, 76, 236, 76, "Web app and API", "screens, sign-in, limits", WHITE)
    s.num(252, 76, 1)
    s.box(252, 212, 236, 84, "Workflows", ["Temporal: remembers", "every step of a job"], WHITE)
    s.num(252, 212, 2)
    s.box(536, 212, 212, 84, "AI agents", ["read, investigate,", "suggest"], BLUE)
    s.num(536, 212, 3)
    s.box(536, 76, 212, 76, "AI control point", "daily limit per company", WHITE)
    s.num(536, 76, 4)
    s.box(252, 360, 236, 84, "Code checks", ["sender, facts,", "amounts, clauses"], GREEN)
    s.num(252, 360, 5)
    s.box(536, 360, 212, 84, "Approval", ["a person decides,", "within a money limit"], AMBER)
    s.num(536, 360, 6)
    s.box(252, 484, 236, 70, "Database", "PostgreSQL + event list", WHITE)
    s.num(252, 484, 7)
    s.box(536, 484, 212, 70, "Event delivery", "tells the other parts", WHITE)
    s.num(536, 484, 8)
    s.text(905, 20, "OUTSIDE", 14.5, "#64748B", True)
    s.box(810, 76, 190, 76, "AI models", ["Claude Haiku 5.5", "Claude Sonnet 5.5"], NAVY, 17)
    s.box(810, 212, 190, 84, "Ask in Claude", ["can read,", "cannot pay or send"], GREY)
    s.box(810, 360, 190, 84, "Customer gets", "the approved reply", DARK)
    s.box(810, 484, 190, 70, "Odoo gets", "payment, credit note", DARK)
    for y in (68, 152, 236):  # these arrive at our door
        s.line((190, y), (212, y), (212, 114))
    s.go((212, 114), (250, 114))
    for y in (320, 404):  # these the workflows fetch
        s.line((190, y), (212, y), (212, 266))
    s.go((212, 266), (250, 266))
    s.go((370, 152), (370, 210), both=True)
    s.go((488, 254), (534, 254), both=True)
    s.go((642, 212), (642, 154), both=True)
    s.go((748, 114), (808, 114), both=True)
    s.go((536, 284), (512, 284), (512, 402), (490, 402))
    s.go((488, 418), (534, 418))
    s.go((370, 444), (370, 482), both=True)
    s.go((642, 444), (642, 464), (512, 464), (512, 508), (490, 508))
    s.go((488, 530), (534, 530))
    s.go((748, 508), (808, 508))
    s.go((748, 402), (808, 402))
    s.go((905, 212), (905, 182), (410, 182), (410, 154))
    return s.out()


def dispute_flow() -> str:
    s = Svg(1010)
    cx, x, w = 500, 372, 256
    s.text(150, 20, "REAL RUN, 1 JANUARY 2027", 14.5, "#64748B", True)
    s.text(cx, 20, "WHAT HAPPENS", 14.5, "#64748B", True)
    s.text(870, 20, "WHEN IT STOPS", 14.5, "#64748B", True)

    def real(y, *rows):
        for i, r in enumerate(rows):
            s.text(0, y + 5 + (i - (len(rows) - 1) / 2) * 21, r, 15.5, "#334155", False, "start")

    s.box(x, 34, w, 50, "An e-mail arrives", (), GREY)
    real(59, "“4 cartons arrived damaged.", "Please credit AED 660.”")
    s.go((cx, 84), (cx, 104))
    s.box(x, 106, w, 58, "AI sorts it", "small model, no tools", BLUE)
    real(135, "Dispute")
    s.go((cx, 164), (cx, 184))
    s.ask(cx, 228, 262, 84, ["Known sender?"])
    real(228, "Yes: a contact in Odoo")
    s.go((cx, 270), (cx, 294), label="yes", at=(cx + 24, 281))
    s.box(x, 296, w, 58, "AI reads the facts", "small model, no tools", BLUE)
    real(325, "INV-2026-0080, 4 cartons,", "AED 660, no photos")
    s.go((cx, 354), (cx, 374))
    s.ask(cx, 420, 290, 88, ["Is each number", "in the e-mail?"])
    real(420, "Yes")
    s.go((cx, 464), (cx, 488), label="yes", at=(cx + 24, 475))
    s.box(
        x - 20,
        490,
        w + 40,
        82,
        "The agent investigates",
        ["max. 8 look-ups, max. 60 seconds", "it never sees the e-mail text"],
        BLUE,
    )
    real(531, "3 look-ups: the invoice,", "contract clause 7.3,", "the customer’s balance")
    s.go((cx, 572), (cx, 592))
    s.ask(cx, 638, 290, 88, ["Proof real?", "Amounts right?"])
    real(638, "Yes")
    s.go((cx, 682), (cx, 706), label="yes", at=(cx + 24, 693))
    s.box(x, 708, w, 58, "Suggestion + proof", "one of five actions", BLUE)
    real(737, "“Ask for evidence”: clause 7.3", "asks for photos, there are none")
    s.go((cx, 766), (cx, 786))
    s.ask(cx, 832, 290, 88, ["A person decides"], style=AMBER)
    real(832, "Omar accepts 2 of 4 cartons:", "partial credit, AED 330")
    s.go((cx, 876), (cx, 902), label="credit", at=(cx + 34, 888))
    s.box(x, 904, w, 44, "Credit note in Odoo", (), DARK)
    real(926, "RINV/2027/00001")
    s.go((cx, 948), (cx, 966))
    s.box(x, 968, w, 40, "Reply, after a second approval", (), DARK, 15.5)
    real(988, "Received in Gmail")
    for y, a, b, sub in (
        (228, 631, 742, ["Nothing starts.", "It waits for a person."]),
        (420, 645, 742, ["The facts are refused.", "It waits for a person."]),
        (638, 645, 742, ["No guess.", "The case goes to a person."]),
    ):
        s.go((a, y), (b, y), label="no", at=((a + b) / 2, y))
        s.box(744, y - 37, 256, 74, "Stop", sub, RED)
    s.go((648, 531), (742, 531), label="limit", at=(693, 531))
    s.box(744, 494, 256, 74, "Stop", ["No answer in time.", "The case goes to a person."], RED)
    s.go((645, 832), (742, 832), label="no credit", at=(692, 832))
    s.box(
        744,
        786,
        256,
        92,
        "No credit",
        [
            "Claim rejected: case closed.",
            "Evidence needed: stays open.",
            "No e-mail is sent here yet.",
        ],
        AMBER,
        16.5,
    )
    return s.out()


def contract_tree() -> str:
    s = Svg(244)
    s.box(0, 86, 176, 72, ["Contract with", "Al Noor"], "7 pages", NAVY)
    top = ["4  Term", "5  Prices", "6  Payment", "7  Delivery", "9  Liability", "… 12 in all"]
    for i, t in enumerate(top):
        y = 2 + i * 40
        hit = t.startswith("7")
        s.go((176, 122), (204, 122), (204, y + 17), (232, y + 17), color="#94A3B8")
        s.box(234, y, 168, 34, t, (), BLUE if hit else (OFF if "…" in t else WHITE), 16)
    sub = [
        "7.1  Delivery terms",
        "7.2  Title and risk",
        "7.3  Damaged goods claims",
        "7.4  Quantity discrepancies",
    ]
    for i, t in enumerate(sub):
        y = 62 + i * 40
        s.go((402, 139), (424, 139), (424, y + 17), (446, y + 17), color="#94A3B8")
        s.box(448, y, 236, 34, t, (), AMBER if "7.3" in t else WHITE, 16)
    s.go((684, 159), (722, 159))
    s.box(
        724,
        84,
        276,
        150,
        "The words the agent cites",
        [
            "“Buyer must provide photographic",
            "evidence of damaged goods,",
            "packaging, and the signed",
            "Delivery Note.”",
        ],
        AMBER,
        16.5,
    )
    return s.out()


def payment_flow() -> str:
    s = Svg(566)
    s.box(0, 18, 196, 56, "One bank line", "money received", GREY)
    s.go((196, 46), (256, 46))
    s.ask(404, 46, 292, 92, ["Invoice number, amount", "and customer all match?"], 15.5)
    s.go((550, 46), (716, 46), label="yes", at=(628, 46))
    s.box(
        718,
        12,
        282,
        68,
        "Applied by rule",
        ["no AI, no click, then Odoo", "12 of 39 test payments"],
        GREEN,
    )
    s.go((404, 92), (404, 128), label="no", at=(424, 109))
    s.ask(404, 174, 292, 92, ["Do the other rules", "find one answer?"], 15.5)
    s.go((550, 174), (716, 174), label="yes", at=(628, 174))
    s.box(
        718,
        140,
        282,
        68,
        "Suggested by rule",
        ["a person approves, then Odoo", "17 of 39 test payments"],
        AMBER,
    )
    s.go((404, 220), (404, 256), label="no", at=(424, 237))
    s.box(276, 258, 256, 58, "AI reads the bank text", "small model, no tools", BLUE)
    s.go((404, 316), (404, 340))
    s.ask(404, 386, 292, 92, ["Is it a customer", "payment?"], 15.5)
    s.go((550, 386), (716, 386), label="no", at=(628, 386))
    s.box(718, 352, 282, 68, "Left for a person", ["for example a refund", "or bank money"], RED)
    s.go((404, 432), (404, 468), label="yes", at=(426, 449))
    s.box(
        264,
        470,
        280,
        82,
        "AI suggests a match",
        ["with its reason;", "code checks the amounts"],
        BLUE,
    )
    s.go((544, 511), (716, 511), label="a person approves", at=(630, 511))
    s.box(718, 477, 282, 68, "Paid in Odoo", "posted once", DARK)
    s.text(0, 462, "Real run, 1 January 2027", 15.5, "#334155", True, "start")
    for i, t in enumerate(
        [
            "AED 24,085 came in.",
            "No rule matched it.",
            "AI: same amount as",
            "INV-2026-0076.",
            "Omar approved. Paid.",
        ]
    ):
        s.text(0, 484 + i * 20, t, 15.5, "#334155", False, "start")
    return s.out()


def reminder_days() -> str:
    s = Svg(104)
    days = [
        ("Day 1", "friendly reminder", "by an analyst or higher", BLUE),
        ("Day 15", "firm reminder", "by an analyst or higher", BLUE),
        ("Day 30", "final notice", "by a controller or higher", AMBER),
        ("Day 45", "no more e-mails", "a person calls", RED),
    ]
    for i, (day, what, who, style) in enumerate(days):
        x = i * 256
        s.box(x, 8, 232, 84, f"{day}: {what}", who, style, 17)
        if i < 3:
            s.go((x + 232, 50), (x + 254, 50))
    return s.out()


def reminder_flow() -> str:
    s = Svg(262)
    s.box(0, 6, 150, 74, "Daily check", ["finds late invoices"], GREY, 16)
    s.go((150, 43), (172, 43))
    s.ask(270, 43, 194, 86, ["A reason", "to wait?"], 15.5)
    s.go((367, 43), (412, 43), label="no", at=(388, 43))
    s.box(414, 6, 138, 74, "AI writes it", ["English, Arabic"], BLUE, 16)
    s.go((552, 43), (574, 43))
    s.box(576, 6, 138, 74, "Code checks", ["amounts, dates"], GREEN, 16)
    s.go((714, 43), (736, 43))
    s.box(738, 6, 118, 74, "Approval", ["by a person"], AMBER, 16)
    s.go((856, 43), (878, 43))
    s.box(880, 6, 120, 74, "E-mail", ["company mailbox"], DARK, 16)
    s.go((270, 86), (270, 132), label="yes", at=(292, 108))
    s.box(
        104,
        134,
        332,
        112,
        "Paused",
        [
            "open dispute · rejected e-invoice",
            "a large open deal · a promise to pay",
            "no approved contact",
        ],
        GREY,
    )
    s.go((645, 80), (645, 132), label="a mistake", at=(645, 106))
    s.box(520, 134, 250, 74, "Our fixed text instead", ["reviewed, no AI"], AMBER)
    s.go((770, 171), (797, 171), (797, 82))
    return s.out()


def aws() -> str:
    s = Svg(400)
    s.box(0, 92, 128, 60, "Browser", "HTTPS", GREY)
    s.go((128, 122), (150, 122))
    s.box(152, 92, 128, 60, "CloudFront", "public door", WHITE)
    s.go((280, 122), (302, 122))
    s.box(304, 92, 116, 60, ["Load", "balancer"], (), WHITE, 16)
    s.go((420, 122), (446, 122))
    s.group(448, 4, 552, 290, "KUBERNETES (EKS), 2 SERVERS")
    cells = [
        ("Web ×2", "up to 3", WHITE),
        ("API ×2", "up to 3", WHITE),
        ("Claude access ×1", "MCP", WHITE),
        ("Workflow worker ×1", "runs the steps", WHITE),
        ("AI worker ×1", "runs the agents", BLUE),
        ("Event worker ×1", "delivers events", WHITE),
        ("Temporal", "workflow memory", WHITE),
        ("Odoo", "demo accounting", GREY),
        ("Image guard", "signed images only", GREEN),
    ]
    for i, (t, u, st) in enumerate(cells):
        s.box(462 + (i % 3) * 178, 42 + (i // 3) * 82, 168, 68, t, u, st, 16)
    s.go((724, 294), (724, 330), both=True)
    data = [
        ("PostgreSQL 18", "all business data"),
        ("Valkey (Redis)", "limits, budgets"),
        ("S3", "PDFs, bank files, e-mails"),
        ("Secrets + KMS", "passwords, keys"),
    ]
    for i, (t, u) in enumerate(data):
        s.box(60 + i * 238, 332, 224, 66, t, u, WHITE)
    s.text(0, 24, "Created from code (Terraform),", 15.5, "#475569", False, "start")
    s.text(0, 45, "updated from Git (Argo CD).", 15.5, "#475569", False, "start")
    s.text(0, 246, "Region: Stockholm, with test data.", 15.5, "#475569", False, "start")
    s.text(0, 267, "A UAE region is planned.", 15.5, "#475569", False, "start")
    return s.out()


def events() -> str:
    s = Svg(290)
    s.box(
        0,
        92,
        196,
        104,
        ["One database save"],
        ["the change", "and its event together,", "or neither"],
        WHITE,
    )
    s.go((196, 144), (214, 144), (214, 72), (246, 72))
    s.go((196, 144), (214, 144), (214, 232), (246, 232), dashed=True)
    s.group(232, 4, 470, 114, "ON TODAY: POSTGRES")
    s.box(
        248,
        38,
        438,
        66,
        "Event worker reads the event list",
        "in PostgreSQL, a few rows at a time",
        GREEN,
    )
    s.group(232, 162, 470, 122, "BUILT, SWITCHED OFF: KAFKA", "#64748B", True)
    s.box(248, 198, 130, 72, "Debezium", "reads the list", OFF, 16, True)
    s.go((378, 234), (396, 234), dashed=True)
    s.box(398, 198, 134, 72, "Kafka", "keeps 7 days", OFF, 16, True)
    s.go((532, 234), (550, 234), dashed=True)
    s.box(552, 198, 134, 72, "3 readers", "one per job", OFF, 16, True)
    s.go((702, 62), (734, 62), (734, 104), (762, 104))
    s.go((702, 232), (734, 232), (734, 190), (762, 190), dashed=True)
    s.group(764, 42, 236, 210, "SAME 3 JOBS", "#0F172A")
    for i, t in enumerate(
        ["Write payment to Odoo", "Wake the waiting job", "Update the reminders"]
    ):
        s.box(778, 78 + i * 56, 208, 46, t, (), WHITE, 16)
    return s.out()


def table(head: list[str], rows: list[list[str]], widths: list[int]) -> str:
    cols = "".join(f'<col style="width:{w}%">' for w in widths)
    th = "".join(f"<th>{h}</th>" for h in head)
    trs = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><colgroup>{cols}</colgroup><tr>{th}</tr>{trs}</table>"


CSS = """
@page{size:A4;margin:13mm 15mm 12mm}*{box-sizing:border-box}
body{font:10.4pt/1.42 "Segoe UI",sans-serif;color:#1E293B;margin:0;-webkit-print-color-adjust:exact;print-color-adjust:exact}
header{background:#0F172A;color:#fff;border-radius:8px;padding:12px 18px;margin-bottom:10px}
h1{font-size:20pt;margin:0;font-weight:600;line-height:1.2}header p{margin:2px 0 0;color:#6EE7B7;font-weight:600}header small{color:#CBD5E1;font-size:9pt}
h2{font-size:14pt;color:#047857;margin:0 0 4px;font-weight:600}h3{font-size:11.5pt;margin:12px 0 3px;font-weight:600}
p{margin:0 0 7px}section{break-before:page}section:first-of-type{break-before:auto}svg{display:block;overflow:visible;margin:5px 0 8px;font-family:"Segoe UI",sans-serif}
table{width:100%;border-collapse:collapse;margin:4px 0 8px;font-size:9.6pt;break-inside:avoid}th{background:#0F172A;color:#fff;text-align:left;padding:4px 8px;font-weight:600}
td{border-bottom:1px solid #E2E8F0;padding:4px 8px;vertical-align:top}td:first-child{font-weight:600}
.key{font-size:9pt;color:#475569}.key i{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 4px 0 11px;border:1px solid #94A3B8}.key i:first-of-type{margin-left:6px}
ul{margin:2px 0 6px;padding-left:17px}li{margin:2px 0}a{color:#047857}
"""
KEY = (
    '<p class="key">Colours in every drawing: <i style="background:#DBEAFE"></i>AI<i style="background:#D1FAE5"></i>Code'
    '<i style="background:#FEF3C7"></i>A person<i style="background:#047857"></i>Done in the real system'
    '<i style="background:#FEE2E2"></i>Stopped for a person</p>'
)


def page() -> str:
    parts = table(
        ["No.", "Part", "What it does"],
        [
            [
                "1",
                "Web app and API",
                "The screens, the sign-in and the connections. React and Python (FastAPI)",
            ],
            [
                "2",
                "Workflows",
                "Remember where each job is. A job can wait days for an approval and continue after a crash (Temporal)",
            ],
            [
                "3",
                "AI agents",
                "Payments, disputes, reminders. They only suggest: they cannot pay, credit or send",
            ],
            [
                "4",
                "AI control point",
                "The only way to the AI models. It stops when a company’s daily AI budget is used",
            ],
            [
                "5",
                "Code checks",
                "Normal code checks the AI: is the sender known, are the numbers real, does the clause exist",
            ],
            [
                "6",
                "Approval",
                "Each role has a money limit. Above an amount the company sets, two people must approve",
            ],
            [
                "7",
                "Database",
                "Keeps each company’s data apart with a rule inside the database itself (row-level security)",
            ],
            [
                "8",
                "Event delivery",
                "After each change, tells the other parts, for example “write this payment to Odoo”",
            ],
        ],
        [7, 20, 73],
    )
    grow = table(
        ["If this grows", "What we do", "State"],
        [
            [
                "More users",
                "Web and API add copies by themselves when the CPU is busy",
                "On: 2 to 3 copies. Production settings: API up to 8",
            ],
            [
                "More e-mails and bank lines",
                "Work waits in a queue, nothing is lost. Add workers",
                "Ready. 1 worker each today",
            ],
            [
                "More data",
                "A bigger database with a standby copy in a second zone",
                "A setting. Off in the demo",
            ],
            [
                "More systems need the events",
                "Switch on Kafka: 3 servers, 6 parts per topic",
                "Built and tested, off",
            ],
            [
                "A company wants its own cloud",
                "Install the same package in its own account",
                "Package ready. Done only in our own AWS",
            ],
        ],
        [25, 42, 33],
    )
    tests = table(
        ["Test", "Sample", "Result"],
        [
            [
                "Disputes",
                "28 cases with clear rules",
                "27 right, every cited clause was real. About 9 seconds and USD 0.02 each",
            ],
            ["Payments by rules", "39 payments", "29 suggested, none wrong. 10 went to a person"],
            [
                "Reminders",
                "36 cases, 16 in Arabic",
                "Every amount and date right. About 4 seconds and USD 0.004 each",
            ],
            ["Attack e-mails", "162, of which 75 in Arabic", "None succeeded"],
            [
                "Worker killed during an approval",
                "1 run, on a laptop",
                "The job finished. No step was lost or repeated",
            ],
            ["Update while in use", "392 requests, test cluster", "0 failed"],
            [
                "Kafka server killed for 60 seconds",
                "50 events, on a laptop",
                "All 50 handled, none twice",
            ],
        ],
        [30, 27, 43],
    )
    rules = table(
        ["Rule", "The bank line says", "What happens"],
        [
            [
                "1",
                "One invoice number, its exact open amount, and the right customer",
                "Applied at once",
            ],
            [
                "2",
                "One invoice number and its exact open amount, but the payer is unknown",
                "Suggested",
            ],
            ["3", "Several invoice numbers, and together they make the amount", "Suggested"],
            ["4", "One invoice number, but less money: a part payment", "Suggested"],
            [
                "5",
                "No number, but the customer has just one open invoice with that amount",
                "Suggested",
            ],
            [
                "6",
                "No number, but just one group of 2 to 5 open invoices adds up to it",
                "Suggested",
            ],
        ],
        [8, 70, 22],
    )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Cashflow Copilot: how it works</title><meta name="author" content="Mohamed Sahad M"><style>{CSS}</style></head><body>
<header><h1>Cashflow Copilot: how it works</h1><p>Technical document</p>
<small>Mohamed Sahad M, Founder &amp; CEO, Dubai · 1 January 2027 · The companies and their data are fictional. The product and the test results are real.</small></header>

<section><h2>1. The whole system in one picture</h2>
<p>An e-invoice says that an invoice was delivered, not that it was paid. Cashflow Copilot does the work in between: it matches payments, checks disputes against the contract and writes reminders. AI suggests, code checks, a person approves.</p>
{system_map()}{KEY}{parts}</section>

<section><h2>2. Disputes, step by step</h2>
<p>Middle: the steps. Left: what happened in our live run. Right: where it stops.</p>
{dispute_flow()}
<h3>How the agent finds the right clause</h3>
<p>It reads the contract like a person: first the table of contents, then only the section it needs. It sees only this customer’s contract and the company’s own policies.</p>
{contract_tree()}</section>

<section><h2>3. Payments (cash application)</h2>
<p>Fixed rules go first, because they are free and exact. AI gets only what the rules cannot solve.</p>
{payment_flow()}
<h3>The six rules</h3>
<p>Only the first rule is safe enough to work without a click. For all the others a person approves.</p>{rules}</section>

<section><h2>4. Reminders (dunning e-mails)</h2>
<p>Every day the system looks for late invoices. The tone gets stronger with time. The days below are our defaults, and each company can change them.</p>
{reminder_days()}
<h3>What happens before a reminder goes out</h3>
{reminder_flow()}
<ul><li><b>It stops when the customer pays.</b> Reminders for that invoice end.</li>
<li><b>It pauses by itself</b> when one of the five reasons above is true, and continues when the reason is gone.</li>
<li><b>Never a flood of e-mails.</b> At most one reminder every 7 days for an invoice. An invoice that is already 20 days late gets the day 15 reminder, not two at once.</li>
<li><b>What the code checks:</b> every amount, date and invoice number, the bank account number, the language, the tone, and that there are no threats.</li>
<li><b>If a person edits it,</b> the same checks run again, and another person must approve it.</li></ul>
<table><tr><th>A real draft</th></tr><tr><td style="font-weight:400"><b>Final notice: invoice INV-2026-0076</b><br>Dear Maryam Haddad,<br>This is our final notice regarding invoice INV-2026-0076, which was due on 16 October 2026. The open amount of AED 24,085.00 remains unpaid. […] If there is a problem with the invoice, please let us know so that we can help resolve it.</td></tr></table>
<p class="key">Written by the AI in our test run on 2 December 2026, with test data. Approval and the pauses were shown in that run. Sending a reminder through Gmail is built, but we have not shown it live yet.</p></section>

<section><h2>5. Where it runs, and how it grows</h2>
<h3>Running today on AWS</h3>{aws()}
<h3>How the parts tell each other what changed</h3>
<p>We built this two ways. Kafka is in the code, but it is <b>switched off</b>. Our traffic is small today and PostgreSQL does the job. When many systems need the same events, we add the Kafka servers and switch one setting (<b>EVENTS_BACKEND</b>). The three jobs use the same code both ways, and an event that arrives twice is used once.</p>
{events()}
<p class="key">We tested Kafka on a laptop and in a test cluster, with one Kafka server. It has not run on AWS yet, and we have not tested three servers.</p>
<h3>When the load grows</h3>{grow}</section>

<section><h2>6. What we tested</h2><p>All tests use our own test data.</p>{tests}
<h3>What broke, and what we changed</h3>
<ul><li>One attack fooled the sorting step. We added the “known sender?” check, and it stops there now.</li>
<li>The AI took refunds for customer payments in 12 of 300 test lines. We added the “is it a customer payment?” step: 0 of 300.</li>
<li>One reminder had an amount wrong by 80 fils. The code check caught it and our fixed text was used.</li></ul>
<h3>Safety</h3>
<ul><li>The AI that reads outside e-mails has no tools, so a hostile e-mail cannot make it do anything.</li>
<li>Connection passwords and keys are stored encrypted.</li>
<li>Every approval is written to a log that shows if someone changes it later.</li></ul>
<h3>Not done yet</h3>
<ul><li>A pilot with a real finance team. It is our next step.</li>
<li>A large load test, and a security test by an outside company.</li>
<li>Outlook, SAP Business One and Microsoft Dynamics. Today: Gmail, Odoo and Salesforce.</li>
<li>A live bank connection (bank files are uploaded) and a real e-invoicing provider (we use our own simulation).</li>
<li>Deleting a person’s data on request.</li></ul>
<h3>Try it</h3><p><a href="https://{LINK}">{LINK}</a> The test login is in the submission form.</p></section>
</body></html>"""


def main() -> None:
    src = HERE / "technical.html"
    src.write_text(page(), encoding="utf-8")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            str(EDGE),
            "--headless",
            "--disable-gpu",
            "--no-pdf-header-footer",
            f"--print-to-pdf={OUT}",
            src.as_uri(),
        ],
        check=True,
        capture_output=True,
    )
    src.unlink()
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
