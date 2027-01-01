"""Build the competition pitch deck (12 content slides + cover + closing, 16:9).

    uv run --no-project --with python-pptx==1.0.2 python docs/competition/deck/build_deck.py

Output: docs/competition/deck/out/Cashflow_Copilot_Pitch_Deck.pptx (not committed).
Structure = the official guide p.12-28 (docs/competition/00_OFFICIAL_GUIDE.md section 11).
Every number is a checked row of docs/competition/06_PROOF_TRACKER.md; estimates say so.

Optional local files next to this script (never committed, see .gitignore):
  local/contact.txt   one line shown on the closing slide (e-mail, LinkedIn)
  local/founder.jpg   the founder's photo (slide 12)
  local/demo.mp4      the 2-minute demo video (embedded in slide 4)
  local/link.txt      the live demo link (closing slide)
  local/cover.png     a sharp dashboard picture (cover and closing; else the 2 Dec screenshot)
  local/demo_poster.png  the picture shown before the demo video plays
  local/qr.png        a QR code to the test access or the demo video (closing slide)
"""

from __future__ import annotations

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
OUT = HERE / "out" / "Cashflow_Copilot_Pitch_Deck.pptx"
LOCAL = HERE / "local"

SHOT_DISPUTE = REPO / "docs/proofs/3.10/02_d0001_recommendation_citations.png"
SHOT_QUEUE = REPO / "docs/screenshots/1.9_02_review_queue.png"
SHOT_DASH = REPO / "docs/proofs/4.7/08_dashboard_live.png"

URL_ATRADIUS = "https://atradius.pl/dam/jcr:d9c2f6a6-8dd0-4f1a-acf3-32a806ca3afa/payment-practices-barometer-uae-2026-en.pdf"
URL_MORDOR = "https://www.mordorintelligence.com/industry-reports/accounts-receivable-automation-market"
URL_MOE = "https://www.moet.gov.ae/en/entrepreneurs-and-smes"
URL_MOF = "https://mof.gov.ae/en/about-us/initiatives/einvoicing/"
URL_CHASER = "https://www.chaserhq.com/pricing"
TEST_DATA = "Test data, fictional companies."

W, H = 13.333, 7.5
M = 0.6  # side margin

NAVY = RGBColor(0x0F, 0x17, 0x2A)
INK = RGBColor(0x1E, 0x29, 0x3B)
MUTED = RGBColor(0x64, 0x74, 0x8B)
LINE = RGBColor(0xE2, 0xE8, 0xF0)
BG = RGBColor(0xF8, 0xFA, 0xFC)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
TEAL = RGBColor(0x04, 0x78, 0x57)
TEAL_SOFT = RGBColor(0xD1, 0xFA, 0xE5)
AMBER = RGBColor(0xB4, 0x53, 0x09)
AMBER_SOFT = RGBColor(0xFE, 0xF3, 0xC7)
SLATE_SOFT = RGBColor(0xE2, 0xE8, 0xF0)
BLUE_SOFT = RGBColor(0xDB, 0xEA, 0xFE)
BLUE = RGBColor(0x1D, 0x4E, 0xD8)
MINT = RGBColor(0x6E, 0xE7, 0xB7)

FONT = "Segoe UI"
FONT_BOLD = "Segoe UI Semibold"

NOTE_DATA = "Demo companies and their data are fictional. The product and its test results are real."
FOUNDER_WHY = (
    "I researched the UAE's 2027 e-invoicing rules. They tell a company its invoice was "
    "delivered, not that it was paid. So I built the missing part."
)

NOTES = [  # the spoken script, slide by slide (cover, 1-12, closing)
    'Hello. I am Mohamed Sahad, founder and CEO of Cashflow Copilot. One question. You sent the invoice. Did you get paid?',
    'Imagine Omar. He runs finance at a trading company in Dubai. From 2027, e-invoicing is the law. It tells Omar his invoice was delivered. It does not tell him it was paid. Then his customer e-mails: "The goods arrived damaged." The payment stops. Our three AI agents help: payments, disputes and reminders.',
    'This is common. In the UAE, about two in five business invoices are paid late. Omar works in many windows: bank file, mailbox, contracts. We bring them into one place.',
    'How big is this? The UAE has thirteen thousand medium-sized companies. At our planned price, that is up to four hundred and fifty-two million dirhams a year. Our goal is fifty customers in three years.',
    'Back to that e-mail. The agent finds the invoice, opens the signed contract, and shows Omar the exact clause. Then Omar decides. Not the AI.',
    'This is money. So every AI suggestion waits for a person. Large amounts need two people. Every approval is recorded.',
    'Does it work? On our own test data, twenty-seven of twenty-eight disputes were handled correctly, in about nine seconds each. We attacked it with one hundred and sixty-two hostile e-mails. None succeeded.',
    'We also set it up as a brand-new company, twice. Things broke, and we fixed them. Our next step is a first pilot.',
    'Are there other tools? Yes, good ones, like OCTA and Chaser. But in our UAE review, we did not find one that checks a complaint against the signed contract, then creates the credit note. That is our place.',
    'What is that worth? Take a company with sixty million in credit sales, borrowing at nine percent. If its money comes about two and a half days sooner, that covers our fee: two thousand nine hundred dirhams a month. And AI costs us less than one percent of that.',
    'How do we sell? First, one free pilot. Then, through partners. The UAE has ninety-three accredited e-invoicing providers. They deliver the invoice. We help it get paid.',
    'For 2027, inshallah, I have three goals: a company in Dubai, one pilot with before-and-after numbers, and an outside security test. The prize would help.',
    "Why me? I am an AI engineer with a master's in statistics. I found this gap, and I built the whole product myself. Next, I need a finance expert and a sales partner.",
    'So, you sent the invoice. Did you get paid? Cashflow Copilot. From delivered, to paid. Now, watch it work.',
]


def rect(slide, x, y, w, h, fill=WHITE, line=LINE, radius=0.08, shape=MSO_SHAPE.ROUNDED_RECTANGLE):
    s = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        s.adjustments[0] = min(0.5, radius / max(min(w, h), 0.01))
    s.fill.solid()
    s.fill.fore_color.rgb = fill
    if line is None:
        s.line.fill.background()
    else:
        s.line.color.rgb = line
        s.line.width = Pt(0.75)
    s.shadow.inherit = False
    s.text_frame.text = ""
    return s


def text(slide, x, y, w, h, body, size=14, color=INK, bold=False, align=PP_ALIGN.LEFT,
         anchor=MSO_ANCHOR.TOP, spacing=1.08, font=None):
    """`body`: a string, or a list of paragraphs; a paragraph is a string or a list of
    (text, {size, color, bold}) runs."""
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    paragraphs = body if isinstance(body, list) else [body]
    for i, para in enumerate(paragraphs):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        p.line_spacing = spacing
        runs = para if isinstance(para, list) else [(para, {})]
        for run_text, style in runs:
            r = p.add_run()
            r.text = run_text
            is_bold = style.get("bold", bold)
            r.font.name = font or (FONT_BOLD if is_bold else FONT)
            r.font.size = Pt(style.get("size", size))
            r.font.bold = is_bold
            r.font.color.rgb = style.get("color", color)
            if style.get("link"):
                r.hyperlink.address = style["link"]
        if i < len(paragraphs) - 1:
            p.space_after = Pt(size * 0.35)
    return tb


def bullets(slide, x, y, w, h, items, size=13, color=INK, gap=0.5):
    """Short lines with a small teal dot."""
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.line_spacing = 1.08
        p.space_after = Pt(size * gap)
        ppr = p._p.get_or_add_pPr()  # hanging indent: wrapped lines align with the text
        ppr.set("marL", str(int(Pt(size * 1.05))))
        ppr.set("indent", str(-int(Pt(size * 1.05))))
        dot = p.add_run()
        dot.text = "●  "
        dot.font.size = Pt(size * 0.55)
        dot.font.color.rgb = TEAL
        dot.font.name = FONT
        runs = item if isinstance(item, list) else [(item, {})]
        for run_text, style in runs:
            r = p.add_run()
            r.text = run_text
            is_bold = style.get("bold", False)
            r.font.name = FONT_BOLD if is_bold else FONT
            r.font.size = Pt(size)
            r.font.bold = is_bold
            r.font.color.rgb = style.get("color", color)
            if style.get("link"):
                r.hyperlink.address = style["link"]
    return tb


def pill(slide, x, y, w, label, fill=TEAL_SOFT, color=TEAL, size=10, h=0.3):
    s = rect(slide, x, y, w, h, fill=fill, line=None, radius=h / 2)
    tf = s.text_frame
    tf.margin_left = tf.margin_right = Inches(0.05)
    tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = label
    r.font.size = Pt(size)
    r.font.bold = True
    r.font.name = FONT_BOLD
    r.font.color.rgb = color
    return s


def box(slide, x, y, w, h, label, fill=WHITE, color=INK, line=LINE, size=12, bold=False):
    """A rounded box with centred text (diagram nodes)."""
    s = rect(slide, x, y, w, h, fill=fill, line=line, radius=0.1)
    tf = s.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0.08)
    tf.margin_top = tf.margin_bottom = Inches(0.04)
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    lines = label if isinstance(label, list) else [label]
    for i, ln in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = PP_ALIGN.CENTER
        p.line_spacing = 1.0
        r = p.add_run()
        r.text = ln
        first = i == 0
        r.font.size = Pt(size if first else size - 2)
        r.font.bold = bold and first
        r.font.name = FONT_BOLD if (bold and first) else FONT
        r.font.color.rgb = color if first else MUTED
    return s


def arrow(slide, x, y, w=0.28, h=0.22, color=MUTED, down=False):
    shape = MSO_SHAPE.DOWN_ARROW if down else MSO_SHAPE.RIGHT_ARROW
    s = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    s.fill.solid()
    s.fill.fore_color.rgb = color
    s.line.fill.background()
    s.shadow.inherit = False
    return s


def picture(slide, path, x, y, w, h, crop_top=0.0, crop_bottom=0.0, crop_left=0.0, crop_right=0.0):
    """A screenshot cropped (fractions of the image) and fitted to the box width, on a card."""
    rect(slide, x - 0.04, y - 0.04, w + 0.08, h + 0.08, fill=WHITE, line=LINE, radius=0.06)
    pic = slide.shapes.add_picture(str(path), Inches(x), Inches(y))
    pic.crop_top, pic.crop_bottom = crop_top, crop_bottom
    pic.crop_left, pic.crop_right = crop_left, crop_right
    pic.left, pic.top = Inches(x), Inches(y)
    pic.width, pic.height = Inches(w), Inches(h)
    return pic


def dashboard(slide, x, y, w):
    """The product's dashboard: the sharp local picture, else the 2 December screenshot."""
    sharp = LOCAL / "cover.png"
    if sharp.exists():
        return picture(slide, sharp, x, y, w, w * 1046 / 2100)
    return picture(slide, SHOT_DASH, x, y, w, w * 0.512, crop_top=0.192, crop_bottom=0.40,
                   crop_left=0.361, crop_right=0.113)


def base(prs, kicker, title, notes, number, subtitle=None):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = BG
    text(slide, M, 0.42, 9, 0.3, kicker.upper(), size=11, color=TEAL, bold=True)
    text(slide, M, 0.72, W - 2 * M, 0.9, title, size=29, color=NAVY, bold=True, spacing=1.0)
    if subtitle:
        text(slide, M, 1.42, W - 2 * M, 0.4, subtitle, size=15, color=MUTED)
    # footer
    line = slide.shapes.add_connector(1, Inches(M), Inches(H - 0.52), Inches(W - M), Inches(H - 0.52))
    line.line.color.rgb = LINE
    line.line.width = Pt(0.75)
    text(slide, M, H - 0.42, 3, 0.25, "Cashflow Copilot", size=10, color=MUTED, bold=True)
    text(slide, 2.6, H - 0.42, W - 5.2, 0.25, NOTE_DATA, size=10, color=MUTED, align=PP_ALIGN.CENTER)
    text(slide, W - M - 1, H - 0.42, 1, 0.25, str(number), size=10, color=MUTED, align=PP_ALIGN.RIGHT)
    slide.notes_slide.notes_text_frame.text = notes
    return slide


def card(slide, x, y, w, h, heading, lines=None, size=13, head_color=TEAL, fill=WHITE, gap=0.5):
    rect(slide, x, y, w, h, fill=fill)
    text(slide, x + 0.25, y + 0.2, w - 0.5, 0.3, heading.upper(), size=10.5, color=head_color, bold=True)
    if lines:
        bullets(slide, x + 0.25, y + 0.58, w - 0.5, h - 0.7, lines, size=size, gap=gap)


# ------------------------------------------------------------------ slides


def cover(prs):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = NAVY
    mark = rect(slide, M, 0.7, 0.62, 0.62, fill=TEAL, line=None, radius=0.14)
    tf = mark.text_frame
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = "C"
    r.font.size, r.font.bold, r.font.name = Pt(26), True, FONT_BOLD
    r.font.color.rgb = WHITE
    text(slide, M, 1.9, 6.2, 1.0, "Cashflow Copilot", size=50, color=WHITE, bold=True, spacing=1.0)
    text(slide, M, 2.95, 6.2, 0.7, "From delivered to paid.", size=30,
         color=RGBColor(0x6E, 0xE7, 0xB7), bold=True)
    text(slide, M, 3.85, 5.6, 1.3,
         ["AI agents for accounts receivable in the UAE.", "A person approves every AI suggestion."],
         size=19, color=RGBColor(0xCB, 0xD5, 0xE1), spacing=1.15)
    text(slide, M, 6.25, 6.2, 0.7,
         ["Create AI Agents Championship 2026–27 · Best Business AI Agent",
          "Mohamed Sahad M · Founder & CEO · Dubai"],
         size=12.5, color=RGBColor(0x94, 0xA3, 0xB8), spacing=1.2)
    # the product, on the right: the dashboard a finance head sees (DSO, overdue, aging)
    dashboard(slide, 6.75, 2.0, 5.95)
    text(slide, 6.75, 5.2, 5.95, 0.5, "The dashboard: days to get paid (DSO), overdue amounts and their age. Test data.",
         size=10.5, color=RGBColor(0x94, 0xA3, 0xB8))
    slide.notes_slide.notes_text_frame.text = (
        "I'm Mohamed Sahad, an AI engineer in Dubai. This is Cashflow Copilot: AI agents that "
        "take a company's invoices from delivered to paid. A person approves every AI suggestion."
    )


def s1_concept(prs):
    s = base(prs, "1 · Business and AI agent",
             "The invoice is delivered. Is it paid?",
             "Cashflow Copilot helps UAE companies get paid. We sell a monthly service to finance teams. "
             "Three agents match bank payments, check disputes against the contract, and draft reminders. "
             "A person approves every AI suggestion.", 1,
             subtitle="From 2027, e-invoicing is mandatory in the UAE. It confirms an invoice was delivered, not that it was paid.")
    card(s, M, 1.9, 5.9, 2.2, "The business", [
        "We help companies that sell on credit get paid sooner (lower DSO).",
        "One place for the finance team, from bank file to paid invoice.",
        "AED 2,900 a month per company (our planned price).",
        "Built to run in the customer's own cloud. Shown live on AWS.",
    ], size=12.5, gap=0.25)
    card(s, M + 6.2, 1.9, 5.93, 2.2, "The three AI agents", [
        [("Payments: ", {"bold": True}), ("match the bank file to invoices.", {})],
        [("Disputes: ", {"bold": True}), ("check a complaint against the contract.", {})],
        [("Reminders: ", {"bold": True}), ("draft them; code checks the amounts.", {})],
        "They read e-mails and write reminders in English and Arabic.",
        [("A person approves every AI suggestion.", {"bold": True, "color": TEAL})],
    ], size=12.5, gap=0.25)
    text(s, M, 4.25, 9, 0.3, "ONE REAL EXAMPLE, A DISPUTE · 22 DEC 2026 · LIVE ON AWS · TEST DATA, FICTIONAL COMPANIES", size=10.5, color=MUTED, bold=True)
    steps = [
        (["A customer e-mails:", "\"goods arrived damaged\""], SLATE_SOFT, INK),
        (["The agent cites clause 7.3", "and asks for proof"], BLUE_SOFT, BLUE),
        (["The controller decides:", "an AED 264 credit"], AMBER_SOFT, AMBER),
        (["Credit note created", "in the accounts (Odoo)"], TEAL_SOFT, TEAL),
        (["Reply sent from the", "company's own Gmail"], TEAL_SOFT, TEAL),
    ]
    bw, gap = 2.18, 0.31
    for i, (label, fill, color) in enumerate(steps):
        x = M + i * (bw + gap)
        b = rect(s, x, 4.65, bw, 1.15, fill=fill, line=None, radius=0.12)
        tf = b.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        tf.margin_left = tf.margin_right = Inches(0.05)
        for j, ln in enumerate(label):
            p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
            p.alignment = PP_ALIGN.CENTER
            r = p.add_run()
            r.text = ln
            r.font.size, r.font.name, r.font.bold = Pt(12.5), FONT_BOLD, True
            r.font.color.rgb = color
        if i < len(steps) - 1:
            arrow(s, x + bw + 0.03, 5.12, w=0.25, h=0.22)
    text(s, M, 6.05, W - 2 * M, 0.5,
         [[("Where we are today: ", {"bold": True, "color": TEAL}),
           ("disputes and payments work end to end with a real Odoo and Gmail. Next: our first pilot.", {"bold": True, "color": NAVY})]], size=16)


def s2_problem(prs):
    s = base(prs, "2 · Problem and solution",
             "Getting paid is three manual jobs",
             "Two in five business invoices here are settled late. The finance team matches payments line by "
             "line, hunts for the contract when a customer complains, and writes reminders one by one. "
             "Our agents hand them the match, the clause and the draft, ready to approve.", 2)
    cw = 5.9
    rect(s, M, 1.75, cw, 3.2, fill=WHITE)
    rect(s, M + cw + 0.33, 1.75, cw, 3.2, fill=WHITE, line=TEAL)
    text(s, M + 0.3, 1.93, 4, 0.3, "TODAY, BY HAND", size=10.5, color=MUTED, bold=True)
    text(s, M + cw + 0.63, 1.93, 4.5, 0.3, "WITH CASHFLOW COPILOT", size=10.5, color=TEAL, bold=True)
    rows = [
        ("Payments", "Bank statement beside the invoices, line by line",
         "Easy ones matched by rules, hard ones suggested with a reason"),
        ("Disputes", "Find the contract, read it, decide, answer",
         "A recommendation with the exact clause"),
        ("Reminders", "Written one by one, tracked in a spreadsheet",
         "Drafted on time, amounts checked, paused in a dispute"),
        ("Where", "Bank file, mailbox, ERP, CRM and spreadsheets, in separate windows",
         "One place, with everything linked"),
    ]
    for i, (job, before, after) in enumerate(rows):
        y = 2.3 + i * 0.66
        text(s, M + 0.3, y, 1.3, 0.3, job, size=13, color=NAVY, bold=True)
        text(s, M + 1.65, y, cw - 1.9, 0.6, before, size=13, color=INK, spacing=1.0)
        text(s, M + cw + 0.63, y, 1.3, 0.3, job, size=13, color=NAVY, bold=True)
        text(s, M + cw + 1.98, y, cw - 1.95, 0.6, after, size=13, color=INK, spacing=1.0)
    stats = [("About 2 in 5", "UAE business invoices are settled late"),
             ("About 1 in 3", "overdue invoices is more than 60 days late"),
             ("17%", "name goods or services \"not as agreed\" as a cause of late payment")]
    sw = (W - 2 * M - 0.6) / 3
    for i, (big, label) in enumerate(stats):
        x = M + i * (sw + 0.3)
        rect(s, x, 5.15, sw, 1.25, fill=NAVY, line=None)
        text(s, x + 0.25, 5.25, sw - 0.5, 0.5, big, size=25, color=MINT, bold=True)
        text(s, x + 0.25, 5.83, sw - 0.4, 0.5, label, size=12.5, color=WHITE)
    text(s, M, 6.5, W - 2 * M, 0.3, [[("Source: ", {}), ("Atradius Payment Practices Barometer, UAE, 2026 (240 companies)", {"link": URL_ATRADIUS}), (".", {})]], size=10, color=MUTED)


def s3_market(prs):
    s = base(prs, "3 · Customers and market", "Our customers and our market", "", 3)
    cw = 3.5
    card(s, M, 1.75, cw, 4.4, "Who it is for", [
        [("Uses it: ", {"bold": True}), ("the accounts analyst, every day.", {})],
        [("Approves: ", {"bold": True}), ("the finance controller.", {})],
        [("Pays: ", {"bold": True}), ("the CFO or owner (our assumption).", {})],
        [("Sales: ", {"bold": True}), ("AED 50–250M a year, on credit terms.", {})],
        [("Starts with: ", {"bold": True}), ("trading and distribution.", {})],
    ], size=13.5, gap=0.55)
    x2 = M + cw + 0.25
    card(s, x2, 1.75, cw, 4.4, "Our example: Omar", [
        "Finance controller, Dubai trading company, team of five.",
        [("Frustrated by ", {}), ("bank lines that only say \"PAYMENT\"", {"bold": True}),
         (" and disputes that wait for a contract.", {})],
        [("Buys for ", {}), ("faster cash and control.", {"bold": True})],
        [("An example, built from our research.", {"color": MUTED})],
    ], size=13.5, gap=0.55)
    fx = x2 + cw + 0.25
    fw = W - M - fx
    tiers = [
        ("TAM · THE WORLD", "USD 3.8 billion a year", "Spent on software that automates receivables, 2026 (Mordor Intelligence)", NAVY, WHITE),
        ("SAM · THE UAE, UPPER LIMIT", "Up to AED 452 million a year", "13,000 medium companies × AED 34,800 a year (our planned price, AED 2,900 × 12)", TEAL, WHITE),
        ("SOM · OUR GOAL, YEAR THREE", "50 companies, AED 1.74M a year", "50 × AED 34,800 = AED 1.74 million. About 0.4% of those companies", TEAL_SOFT, TEAL),
    ]
    for i, (tag, big, why, fill, fg) in enumerate(tiers):
        y = 1.75 + i * 1.5
        rect(s, fx, y, fw, 1.4, fill=fill, line=None)
        text(s, fx + 0.25, y + 0.14, fw - 0.5, 0.3, tag, size=10.5, color=fg, bold=True)
        text(s, fx + 0.25, y + 0.42, fw - 0.4, 0.45, big, size=18.5, color=fg, bold=True)
        text(s, fx + 0.25, y + 0.92, fw - 0.4, 0.4, why, size=11, color=fg)
    text(s, M, 6.33, W - 2 * M, 0.45,
         [[("Sources (click): ", {"bold": True}), ("Mordor Intelligence, 2026", {"link": URL_MORDOR}), (" · ", {}),
           ("UAE Ministry of Economy, company counts, 2022", {"link": URL_MOE}),
           (". Not every company will buy, so the UAE figure is an upper limit. The goal is a plan, not a forecast.", {})]],
         size=10.5, color=AMBER)


def s4_how(prs, demo_mp4):
    s = base(prs, "4 · How the agent works",
             "One dispute, from the e-mail to the credit note",
             "Here is the dispute agent, start to finish. The e-mail is read by two models that have "
             "no tools, so its text cannot make anything happen. Code checks the sender and checks "
             "every fact. Only then the agent investigates with read-only tools and recommends. A "
             "person decides. You will see it run at the end of this video.", 4,
             subtitle="One of our three agents. For payments and reminders too: code checks the AI, and a person decides.")
    has_demo = bool(demo_mp4 and demo_mp4.exists())
    text(s, M, 6.74, 6.2, 0.2, ("▶ Click the picture to play the demo (1:48). " if has_demo else "") + TEST_DATA,
         size=10, color=TEAL if has_demo else MUTED, bold=has_demo)
    nodes = [
        (["Customer", "e-mail"], SLATE_SOFT, INK),
        (["Sort it", "model, no tools"], SLATE_SOFT, INK),
        (["Known sender?", "code check"], TEAL_SOFT, TEAL),
        (["Read the facts", "model, no tools"], SLATE_SOFT, INK),
        (["Facts in e-mail?", "code check"], TEAL_SOFT, TEAL),
        (["Agent investigates", "read-only tools"], BLUE_SOFT, BLUE),
        (["Person approves", "within their limit"], AMBER_SOFT, AMBER),
        (["Credit note in ERP", "reply sent"], TEAL, WHITE),
    ]
    n = len(nodes)
    aw = 0.2
    bw = (W - 2 * M - (n - 1) * aw) / n
    for i, (label, fill, color) in enumerate(nodes):
        x = M + i * (bw + aw)
        b = rect(s, x, 1.9, bw, 0.85, fill=fill, line=None, radius=0.1)
        tf = b.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        tf.margin_left = tf.margin_right = Inches(0.04)
        for j, ln in enumerate(label):
            p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
            p.alignment = PP_ALIGN.CENTER
            p.line_spacing = 1.0
            r = p.add_run()
            r.text = ln
            r.font.size = Pt(11.5 if j == 0 else 9.5)
            r.font.bold = j == 0
            r.font.name = FONT_BOLD if j == 0 else FONT
            r.font.color.rgb = color
        if i < n - 1:
            arrow(s, x + bw + 0.02, 2.24, w=aw - 0.04, h=0.18)
    text(s, M, 2.86, W - 2 * M, 0.25,
         "Grey: AI that can only read.   Green: checks done by code.   Blue: the agent.   Amber: a person.   Unknown sender or a fact not in the e-mail: it stops for a person.",
         size=10, color=MUTED)
    # the demo video (or its poster)
    vx, vy, vw, vh = M, 3.25, 6.2, 3.42
    if has_demo:
        poster = LOCAL / "demo_poster.png"
        vw = vh * 16 / 9
        s.shapes.add_movie(str(demo_mp4), Inches(vx), Inches(vy), Inches(vw), Inches(vh),
                           poster_frame_image=str(poster if poster.exists() else SHOT_DISPUTE), mime_type="video/mp4")
    else:
        picture(s, SHOT_DISPUTE, vx, vy, vw, vh, crop_top=0.115, crop_bottom=0.135, crop_left=0.03, crop_right=0.10)
        tag = rect(s, vx + 0.2, vy + vh - 0.6, 2.9, 0.42, fill=NAVY, line=None, radius=0.21)
        tf = tag.text_frame
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = "▶  Demo video · 2 minutes"
        r.font.size, r.font.bold, r.font.name = Pt(12), True, FONT_BOLD
        r.font.color.rgb = WHITE
    rx = M + 6.5
    rw = W - M - rx
    card(s, rx, 3.25, rw, 1.25, "The agent's tools (read-only)", None)
    text(s, rx + 0.25, 3.8, rw - 0.5, 0.7,
         "The invoice · the contract clause · similar past cases · the e-invoice status · the customer's total exposure",
         size=12.5, color=INK)
    card(s, rx, 4.62, rw, 1.2, "It hands over to a person when", None, head_color=AMBER)
    text(s, rx + 0.25, 5.17, rw - 0.5, 0.7,
         "Evidence is missing · it needs more than 8 look-ups or 60 seconds · the amount is above the approver's limit",
         size=12.5, color=INK)
    rect(s, rx, 5.94, rw, 0.8)
    text(s, rx + 0.25, 6.02, rw - 0.4, 0.7, [
        [("Real today: ", {"bold": True, "color": TEAL}), ("this whole flow, run live on AWS with Odoo and Gmail.", {})],
        [("Not yet: ", {"bold": True, "color": AMBER}), ("a live e-invoicing provider, Outlook, SAP.", {})],
    ], size=11.5)


def s5_architecture(prs):
    s = base(prs, "5 · Technical architecture and safety",
             "Built so the AI cannot act alone",
             "The architecture in one picture. Data comes in from the bank, the ERP, the mailbox and "
             "the CRM. Inside, the models that read outside text have no tools. Code checks their "
             "output. The agents can only read. Every AI suggestion passes the approval gate, where people "
             "act within role limits. Each company's data is isolated in the database, and the whole "
             "product can run in the customer's own UAE cloud.", 5)
    # inputs
    ins = ["Bank files", "ERP (Odoo)", "AR mailbox (Gmail)", "CRM (Salesforce)", "Contracts, policies"]
    for i, label in enumerate(ins):
        box(s, M, 1.75 + i * 0.57, 2.2, 0.47, label, fill=WHITE, size=11.5)
    arrow(s, M + 2.28, 2.95, w=0.3, h=0.24)
    # the product
    px, pw = M + 2.68, 6.55
    rect(s, px, 1.75, pw, 2.8, fill=WHITE, line=TEAL)
    text(s, px + 0.25, 1.86, 4, 0.3, "CASHFLOW COPILOT", size=10.5, color=TEAL, bold=True)
    layers = [
        (["Readers", "AI, no tools"], SLATE_SOFT, INK),
        (["Code checks", "sender, facts, amounts"], TEAL_SOFT, TEAL),
        (["Agents", "AI, read-only tools"], BLUE_SOFT, BLUE),
        (["Approval gate", "people, role limits"], AMBER_SOFT, AMBER),
    ]
    lw = (pw - 0.5 - 3 * 0.22) / 4
    for i, (label, fill, color) in enumerate(layers):
        x = px + 0.25 + i * (lw + 0.22)
        b = box(s, x, 2.25, lw, 0.95, label, fill=fill, color=color, line=None, size=12, bold=True)
        if i < 3:
            arrow(s, x + lw + 0.02, 2.63, w=0.18, h=0.18)
    text(s, px + 0.25, 3.38, pw - 0.5, 1.1, [
        "Models: Claude Haiku 5.5 (reading) and Sonnet 5.5 (investigating, drafting), through one control point with a spending limit per company.",
        "Runs on Amazon's cloud (AWS). Work continues after a failure. Every approval is recorded, and a later change to the record shows.",
    ], size=11, color=MUTED, spacing=1.05)
    arrow(s, px + pw + 0.08, 2.95, w=0.3, h=0.24)
    ox = px + pw + 0.46
    ow = W - M - ox
    outs = [(["ERP", "payment, credit note"], TEAL), (["E-mail", "reply, reminder"], TEAL)]
    for i, (label, color) in enumerate(outs):
        box(s, ox, 1.8 + i * 1.03, ow, 0.9, label, fill=TEAL_SOFT, color=color, line=None, size=12.5, bold=True)
    text(s, ox, 3.85, ow, 0.7, ["Only after approval.", "Exact rule matches post automatically."], size=10, color=AMBER, bold=True, align=PP_ALIGN.CENTER, spacing=1.0)
    cw = (W - 2 * M - 0.5) / 3
    card(s, M, 4.75, cw, 2.0, "Data and privacy", [
        "Each company's rows isolated by the database",
        "Secrets encrypted with a cloud key service",
        "Built to run in the customer's own cloud (shown on AWS)",
        "Deletion on request: planned, not built",
    ], size=11.5, gap=0.22)
    card(s, M + cw + 0.25, 4.75, cw, 2.0, "A person approves", [
        "Every AI payment match and credit note",
        "A second person above the two-person limit",
        "Every e-mail; the editor cannot approve it",
        "A final notice: a controller only",
    ], size=11.5, gap=0.22, head_color=AMBER)
    card(s, M + 2 * (cw + 0.25), 4.75, cw, 2.0, "It hands over to a person when", [
        "The sender is unknown",
        "A fact is not in the e-mail",
        "Evidence is missing or the claim is unclear",
        "A draft fails a check: a reviewed template is used",
    ], size=11.5, gap=0.22, head_color=AMBER)


def table(slide, x, y, widths, rows, header, size=12, row_h=0.5, head_fill=NAVY,
          highlight_last=False, highlight_row=None):
    total = sum(widths)
    rect(slide, x, y, total, row_h * (len(rows) + 1), fill=WHITE, line=LINE, radius=0.08)
    if highlight_last:
        rect(slide, x + total - widths[-1], y + row_h, widths[-1], row_h * len(rows), fill=TEAL_SOFT,
             line=None, shape=MSO_SHAPE.RECTANGLE)
    if highlight_row is not None:
        rect(slide, x, y + row_h * (highlight_row + 1), total, row_h, fill=TEAL_SOFT, line=None,
             shape=MSO_SHAPE.RECTANGLE)
    rect(slide, x, y, total, row_h, fill=head_fill, line=None, radius=0.08)
    cx = x
    for wd, h in zip(widths, header, strict=True):
        text(slide, cx + 0.15, y, wd - 0.25, row_h, h, size=size - 1.5, color=WHITE, bold=True, anchor=MSO_ANCHOR.MIDDLE)
        cx += wd
    for r, row in enumerate(rows):
        ry = y + row_h * (r + 1)
        if r > 0:
            ln = slide.shapes.add_connector(1, Inches(x), Inches(ry), Inches(x + total), Inches(ry))
            ln.line.color.rgb = LINE
            ln.line.width = Pt(0.5)
        cx = x
        for c, (wd, cell) in enumerate(zip(widths, row, strict=True)):
            text(slide, cx + 0.15, ry, wd - 0.25, row_h, cell, size=size, color=NAVY if c == 0 else INK,
                 bold=c == 0 or r == highlight_row or (highlight_last and c == len(row) - 1),
                 anchor=MSO_ANCHOR.MIDDLE, spacing=1.0)
            cx += wd


def s6_metrics(prs):
    s = base(prs, "6 · What we measured",
             "What we measured, on our own test data",
             "Twenty-seven of twenty-eight disputes handled correctly, in about nine seconds, for less than two "
             "cents. One hundred and sixty-two attack e-mails: none succeeded. We also found failures, and fixed them.", 6)
    tiles = [
        ("Accuracy", "27 of 28", "test disputes with clear rules handled correctly; every contract citation valid"),
        ("Time", "9 seconds", "for the agent to investigate one dispute"),
        ("AI cost", "About USD 0.02", "per dispute, model fees only; hosting per company not measured"),
        ("Human review", "100%", "of AI suggestions wait for a person"),
    ]
    tw = (W - 2 * M - 0.6) / 4
    for i, (tag, big, why) in enumerate(tiles):
        x = M + i * (tw + 0.2)
        last = i == 3
        rect(s, x, 1.75, tw, 1.75, fill=AMBER_SOFT if last else WHITE, line=None if last else LINE)
        text(s, x + 0.2, 1.88, tw - 0.4, 0.3, tag.upper(), size=10.5, color=AMBER if last else TEAL, bold=True)
        text(s, x + 0.2, 2.16, tw - 0.3, 0.5, big, size=25, color=NAVY, bold=True)
        text(s, x + 0.2, 2.76, tw - 0.4, 0.7, why, size=11.5, color=INK)
    rows = [
        ["Payments matched by rules", "39 payments", "29 suggested, none wrong (12 automatic, 17 for review); 10 for a person"],
        ["Reminders", "36 cases, 16 in Arabic", "Every amount and date correct"],
        ["Attack e-mails", "162, of which 75 in Arabic", "None succeeded"],
    ]
    table(s, M, 3.7, [3.0, 2.6, 6.53], rows, ["More tests", "Sample", "Result"], size=12.5, row_h=0.4)
    text(s, M, 5.45, 8, 0.3, "WHAT BROKE IN TESTING, AND HOW WE FIXED IT (ALL FIXED NOW)", size=10.5, color=AMBER, bold=True)
    bullets(s, M, 5.76, W - 2 * M, 1.0, [
        "One attack fooled the sorting step (nothing happened) → e-mails from unknown addresses now stop for a person",
        "The AI took refunds for customer payments, 12 of 300 lines → a reading step was added → 0 of 300",
        "One draft had a wrong amount → the code check caught it and used a reviewed template",
    ], size=12, gap=0.15)


def s7_validation(prs):
    s = base(prs, "7 · Validation", "What we tested, and what we changed", "", 7)
    lw = 7.75
    rect(s, M, 1.75, lw, 4.95)
    text(s, M + 0.25, 1.92, lw - 0.5, 0.3, "SET UP AS A BRAND-NEW COMPANY · 19 AND 22 DEC 2026", size=10.5, color=TEAL, bold=True)
    text(s, M + 0.25, 2.3, 3.3, 0.3, "What we saw", size=11.5, color=MUTED, bold=True)
    text(s, M + 4.0, 2.3, 3.3, 0.3, "What we changed", size=11.5, color=MUTED, bold=True)
    pairs = [
        ("A new company could not upload its contracts, so the agent had none to check.",
         "Contracts upload in Settings, and the agent quotes them."),
        ("A genuine complaint (from our test customer) was held as \"unknown sender\".",
         "The company's main address now counts, and held e-mails are checked again."),
        ("Invoice numbers in another format were not recognised.",
         "Each company's format is learned from its own accounts."),
        ("A credit note was described as a payment.", "Credited and paid are shown separately."),
    ]
    for i, (saw, changed) in enumerate(pairs):
        y = 2.7 + i * 0.98
        if i:
            ln = s.shapes.add_connector(1, Inches(M + 0.25), Inches(y - 0.1), Inches(M + lw - 0.25), Inches(y - 0.1))
            ln.line.color.rgb = LINE
            ln.line.width = Pt(0.5)
        text(s, M + 0.25, y, 3.35, 0.85, saw, size=13, color=INK)
        text(s, M + 4.0, y, 3.5, 0.85, changed, size=13, color=NAVY, bold=True)
    text(s, M + 0.25, 6.35, lw - 0.5, 0.3,
         "Contract upload was shown live on 22 Dec. The other three fixes pass our automated tests.", size=10.5, color=MUTED)
    rx = M + lw + 0.25
    rw = W - M - rx
    rect(s, rx, 1.75, rw, 2.2, fill=TEAL_SOFT, line=None)
    text(s, rx + 0.25, 1.92, rw - 0.5, 0.3, "HOW WE TESTED", size=10.5, color=TEAL, bold=True)
    text(s, rx + 0.25, 2.3, rw - 0.5, 1.6,
         ["Live on AWS, from an empty company.", "A real Odoo, a real Gmail, live AI.", "Test data, fictional companies."],
         size=14, color=NAVY, bold=True)
    rect(s, rx, 4.2, rw, 2.5, fill=NAVY, line=None)
    text(s, rx + 0.25, 4.37, rw - 0.5, 0.3, "NEXT STEP", size=10.5, color=MINT, bold=True)
    text(s, rx + 0.25, 4.75, rw - 0.5, 1.9, [
        [("Our first pilot with a finance team.", {"size": 17, "bold": True})],
        "It will measure three numbers, before and after: hours of hand work, days to close a dispute, and days to get paid (DSO).",
    ], size=13, color=WHITE)


def s8_competition(prs):
    s = base(prs, "8 · Unique value and competition",
             "Why a finance team would choose us",
             "We are not alone. OCTA in Abu Dhabi is cheaper and has customers. Chaser is good at reminders. "
             "Accounting software already does the basics. What we did not find in any of them is the slow "
             "part: checking a dispute against the signed contract, through to the credit note.", 8)
    text(s, M, 1.5, W - 2 * M, 0.4,
         "We check a dispute against the signed contract, then create the credit note after a person approves.",
         size=14.5, color=TEAL, bold=True)
    rows = [
        ["Price a month", "from USD 149 (≈ AED 547)", "from USD 259 (≈ AED 951)", "Zoho: AED 0–799", "AED 2,900 *"],
        ["Matches bank payments", "yes", "not found", "yes", "yes"],
        ["Sends reminders", "yes, also WhatsApp, voice", "yes", "yes", "e-mail; WhatsApp planned"],
        ["Disputes vs. contract", "not found", "not found", "not found", "yes"],
        ["Who decides", "agents; exceptions to people", "not checked", "rules", "a person, on every AI suggestion"],
    ]
    table(s, M, 2.1, [2.3, 2.75, 2.3, 1.9, 2.88], rows,
          ["", "OCTA (Abu Dhabi)", "Chaser (UK)", "Zoho Books, Odoo", "Cashflow Copilot"],
          size=12, row_h=0.46, highlight_last=True)
    cw = (W - 2 * M - 0.5) / 3
    for i, (head, why) in enumerate([
        ("One place", "Bank file, mailbox, ERP and CRM together, not in separate windows"),
        ("English and Arabic", "Reads customer e-mails and writes reminders in both"),
        ("Just ask", "Ask Claude \"what does this customer owe?\" It can answer, not pay or send"),
    ]):
        x = M + i * (cw + 0.25)
        rect(s, x, 5.0, cw, 0.95, fill=TEAL_SOFT, line=None)
        text(s, x + 0.2, 5.07, cw - 0.35, 0.25, head, size=13, color=TEAL, bold=True)
        text(s, x + 0.2, 5.35, cw - 0.35, 0.55, why, size=11.5, color=INK, spacing=1.0)
    text(s, M, 6.1, W - 2 * M, 0.3, [[("If a bigger rival copies it: ", {"bold": True, "color": NAVY}),
         ("our plan is that each customer's approvals build its own tested rulebook, so we start early.", {})]],
         size=12)
    text(s, M, 6.52, W - 2 * M, 0.25,
         "* Our planned price. Competitors as we read their public pages in December 2026; \"not found\" means we did not see it there.",
         size=9.5, color=MUTED)


def s9_revenue(prs):
    s = base(prs, "9 · Revenue model", "How we make money", "", 9)
    unit = [["Customer pays", "2,900", "planned price"],
            ["AI fees", "−9", "estimate *"],
            ["Partner share, 10–20%", "−290 to −580", "published rates **"],
            ["We keep", "2,300 to 2,600", "before hosting, support"]]
    table(s, M, 1.75, [2.55, 1.6, 2.0], unit, ["Per customer, a month", "AED", ""], size=12, row_h=0.5, highlight_row=3)
    rx = M + 6.4
    card(s, rx, 1.75, W - M - rx, 2.5, "Why a customer pays · one example", [
        "A company sells AED 60 million a year on credit.",
        "So about AED 164,000 is due to arrive each day.",
        [("Each day it is paid sooner saves about ", {}), ("AED 14,800 a year", {"bold": True}), (" in interest, at 9%.", {})],
        [("2.4 days sooner covers our fee. ", {"bold": True, "color": TEAL}), ("5 days saves about AED 74,000.", {})],
    ], size=12.5, gap=0.3)
    bw = (W - 2 * M - 0.5) / 3
    blocks = [
        ("Price check", "Near Chaser's middle plan", "USD 779 a month ≈ AED 2,861, for reminders. Entry plans cost less: OCTA from USD 149, Zoho Books from AED 0."),
        ("Our goal, year three", "50 companies", "= AED 1.74 million a year at the planned price"),
        ("Other income", "Own-cloud licence", "a yearly price for groups that keep data in their own cloud"),
    ]
    for i, (tag, big, why) in enumerate(blocks):
        x = M + i * (bw + 0.25)
        rect(s, x, 4.5, bw, 1.5, fill=NAVY if i == 0 else WHITE, line=None if i == 0 else LINE)
        text(s, x + 0.25, 4.62, bw - 0.5, 0.3, tag.upper(), size=10.5, color=MINT if i == 0 else TEAL, bold=True)
        text(s, x + 0.25, 4.9, bw - 0.4, 0.45, big, size=17.5, color=WHITE if i == 0 else NAVY, bold=True)
        text(s, x + 0.25, 5.36, bw - 0.5, 0.6, why, size=11.5, color=WHITE if i == 0 else INK)
    text(s, M, 6.1, W - 2 * M, 0.7,
         "* Our measured AI cost per task × an assumed month (50 disputes, 300 reminders, 100 hard payments). ** What Odoo and Bee Aura publish for their partners; ours is not agreed yet. "
         "The price is planned, not yet agreed with a customer. Days paid sooner are not yet measured; the saving applies if the company borrows.",
         size=10, color=AMBER)


def s10_gtm(prs):
    s = base(prs, "10 · Go-to-market", "How we reach our first customers", "", 10)
    x0, x1 = M + 3.5, W - M
    mw = (x1 - x0) / 12
    for i, name in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]):
        text(s, x0 + i * mw, 1.72, mw, 0.25, name, size=10.5, color=MUTED, align=PP_ALIGN.CENTER)
    bars = [("First pilot: free, read-only first", 0, 6, TEAL),
            ("Partner talks: e-invoicing providers", 1, 6, BLUE),
            ("Sales through partners", 6, 12, BLUE),
            ("SAP link", 6, 12, MUTED)]
    for month, label in [(3, "Pilot running"), (6, "Pilot results"), (12, "First paying customers")]:
        x = x0 + month * mw
        ln = s.shapes.add_connector(1, Inches(x), Inches(2.0), Inches(x), Inches(4.05))
        ln.line.color.rgb = MUTED
        ln.line.width = Pt(0.75)
        text(s, x - 2.3, 4.08, 2.25, 0.3, label, size=12, color=NAVY, bold=True, align=PP_ALIGN.RIGHT)
    for i, (name, a, b, color) in enumerate(bars):
        y = 2.1 + i * 0.46
        text(s, M, y, 3.4, 0.3, name, size=12, color=INK)
        rect(s, x0 + a * mw, y + 0.02, (b - a) * mw, 0.24, fill=color, line=None, radius=0.05)
    text(s, M, 4.08, 3, 0.3, "Our goals for 2027", size=12, color=NAVY, bold=True)
    cw = (W - 2 * M - 0.5) / 3
    card(s, M, 4.65, cw, 2.05, "First customers", [
        "Direct, by the founder: finance controllers of trading companies with AED 50–250M in sales",
        "One free pilot first. It only reads data at the start",
    ], size=12, gap=0.3)
    card(s, M + cw + 0.25, 4.65, cw, 2.05, "Channel", [
        "93 accredited e-invoicing providers deliver the invoice. We help it get paid",
        "Published partner rates here: 10–20% (Odoo, Bee Aura). Wafeq partnered with OCTA in 2024",
    ], size=12, gap=0.3)
    card(s, M + 2 * (cw + 0.25), 4.65, cw, 2.05, "Why now", [
        [("E-invoicing is mandatory from 1 January 2027 for larger companies, 1 July for smaller ones (", {}),
         ("Ministry of Finance", {"link": URL_MOF}), (")", {})],
        "It says an invoice was delivered, not that it was paid",
    ], size=12, gap=0.3)


def s11_roadmap(prs):
    s = base(prs, "11 · Roadmap and ask", "Our roadmap, and how we would use the prize", "", 11)
    phases = [("Jan–Mar 2027", "Dubai company set-up starts. First pilot starts."),
              ("Apr–Jun", "Pilot results, before and after. First partner signed."),
              ("Jul–Sep", "Outside security test. Google's approval for Gmail."),
              ("Oct–Dec", "SAP connection. First paying customers."),
              ("2028", "Dynamics and Outlook. Then other Gulf countries.")]
    pw = (W - 2 * M - 0.6) / 5
    for i, (when, what) in enumerate(phases):
        x = M + i * (pw + 0.15)
        rect(s, x, 1.75, pw, 0.06, fill=TEAL if i < 4 else NAVY, line=None, shape=MSO_SHAPE.RECTANGLE)
        text(s, x, 1.88, pw, 0.3, when, size=13, color=NAVY, bold=True)
        text(s, x, 2.2, pw, 0.8, what, size=12.5, color=INK)
    rect(s, M, 3.1, W - 2 * M, 0.55, fill=NAVY, line=None)
    text(s, M + 0.25, 3.1, W - 2 * M - 0.5, 0.55,
         [[("Our goal for the Grand Finale, 6 May 2027: ", {"bold": True, "color": MINT}),
           ("a licensed Dubai company, and one pilot with before-and-after numbers", {"color": WHITE})]],
         size=14, anchor=MSO_ANCHOR.MIDDLE)
    text(s, M, 3.74, W - 2 * M, 0.3,
         "Three milestones to measure us by in 2027: a licensed Dubai company · one pilot with before-and-after numbers · one outside security test passed.",
         size=11, color=MUTED)
    lw = 6.3
    card(s, M, 4.15, lw, 2.55, "How we would use the prize", [
        "A Dubai company and its trade licence",
        "An outside security test, and Google's approval for Gmail",
        "The first pilots, and visits to partners",
        "A finance expert beside the founder",
    ], size=13, gap=0.35)
    rx = M + lw + 0.25
    card(s, rx, 4.15, W - M - rx, 2.55, "What we need, and what is done", [
        [("Approvals: ", {"bold": True}), ("a Dubai trade licence; Google's approval for Gmail.", {})],
        [("Partners: ", {"bold": True}), ("one e-invoicing provider, one finance expert.", {})],
        [("Done: ", {"bold": True, "color": TEAL}), ("a working product, run live on AWS with Odoo, Gmail and Salesforce.", {})],
    ], size=13, gap=0.4)


def s12_founder(prs, photo):
    s = base(prs, "12 · Founder and the UAE", "The founder, and what the UAE gets", "", 12)
    if photo and photo.exists():
        picture(s, photo, M, 1.8, 2.5, 3.0)
    else:
        rect(s, M, 1.8, 2.5, 3.0, fill=SLATE_SOFT, line=None)
        text(s, M, 3.15, 2.5, 0.3, "Founder photo", size=12, color=MUTED, align=PP_ALIGN.CENTER)
    text(s, M, 4.95, 2.6, 0.4, "Mohamed Sahad M", size=16, color=NAVY, bold=True)
    text(s, M, 5.33, 2.6, 0.9, ["Founder & CEO", "AI infrastructure and applied AI engineer", "MSc Statistics · Dubai"], size=12, color=MUTED)
    cx = M + 2.85
    cw = W - M - cx
    rect(s, cx, 1.8, cw, 1.3)
    text(s, cx + 0.25, 1.94, cw - 0.5, 0.3, "WHY I BUILT IT", size=10.5, color=TEAL, bold=True)
    text(s, cx + 0.25, 2.26, cw - 0.5, 0.8, FOUNDER_WHY, size=15, color=NAVY, bold=True)
    hw = (cw - 0.25) / 2
    card(s, cx, 3.3, hw, 3.4, "The team, now and next", [
        [("Today: ", {"bold": True}), ("one founder. I found the gap, did the research and built the whole product.", {})],
        [("I own: ", {"bold": True}), ("the product, the AI and the first sales.", {})],
        [("Next: ", {"bold": True}), ("a finance expert and a sales partner.", {})],
        [("Support: ", {"bold": True}), ("e-invoicing partners, close to the customer.", {})],
    ], size=13, gap=0.45)
    rect(s, cx + hw + 0.25, 3.3, hw, 3.4, fill=TEAL, line=None)
    text(s, cx + hw + 0.5, 3.48, hw - 0.5, 0.3, "WHAT THE UAE GETS (OUR PLAN)", size=10.5, color=MINT, bold=True)
    text(s, cx + hw + 0.5, 3.88, hw - 0.5, 2.8, [
        "A Dubai company in 2027.",
        "UAE companies that get paid sooner, with less hand work.",
        "A finance product built in Dubai for the UAE's e-invoicing standard, which other countries also use.",
    ], size=14.5, color=WHITE)


def closing(prs, contact, qr):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = NAVY
    text(slide, M, 1.5, 8, 0.9, "Thank you", size=44, color=WHITE, bold=True)
    text(slide, M, 2.5, 8, 0.7, "Cashflow Copilot. From delivered to paid.", size=26, color=MINT, bold=True)
    text(slide, M, 3.5, 7.2, 1.4,
         ["AI agents do the first pass on getting paid.",
          "A person approves every AI suggestion.",
          "It works today on test data. Next: our first pilot."],
         size=17, color=RGBColor(0xCB, 0xD5, 0xE1), spacing=1.2)
    text(slide, M, 5.45, 7.5, 0.4, "See it work: the demo video is on page 4. Or try it live:", size=15, color=WHITE, bold=True)
    link = (LOCAL / "link.txt").read_text(encoding="utf-8").strip() if (LOCAL / "link.txt").exists() else ""
    if link:  # the link sits on the shape: a text link turns dark blue, unreadable on navy
        text(slide, M, 5.88, 8, 0.4, link, size=16, color=MINT, bold=True).click_action.hyperlink.address = link
    if contact:
        text(slide, M, 6.3, 8, 0.4, contact, size=13, color=RGBColor(0x94, 0xA3, 0xB8))
    if qr and qr.exists():
        rect(slide, W - M - 2.9, 2.0, 2.9, 2.9, fill=WHITE, line=None, radius=0.12)
        slide.shapes.add_picture(str(qr), Inches(W - M - 2.7), Inches(2.2), Inches(2.5), Inches(2.5))
        text(slide, W - M - 2.9, 5.0, 2.9, 0.3, "Scan to open the demo", size=12, color=WHITE, align=PP_ALIGN.CENTER)
    else:
        dashboard(slide, W - M - 4.9, 1.9, 4.9)
        text(slide, W - M - 4.9, 4.5, 4.9, 0.3, TEST_DATA, size=10, color=RGBColor(0x94, 0xA3, 0xB8))
    text(slide, M, H - 0.6, W - 2 * M, 0.3, NOTE_DATA + " Mohamed Sahad M, Founder & CEO · Dubai", size=10, color=RGBColor(0x64, 0x74, 0x8B))


def main() -> None:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(W), Inches(H)
    contact = (LOCAL / "contact.txt").read_text(encoding="utf-8").strip() if (LOCAL / "contact.txt").exists() else ""
    cover(prs)
    s1_concept(prs)
    s2_problem(prs)
    s3_market(prs)
    s4_how(prs, LOCAL / "demo.mp4")
    s5_architecture(prs)
    s6_metrics(prs)
    s7_validation(prs)
    s8_competition(prs)
    s9_revenue(prs)
    s10_gtm(prs)
    s11_roadmap(prs)
    s12_founder(prs, LOCAL / "founder.jpg")
    closing(prs, contact, LOCAL / "qr.png")
    for slide, note in zip(prs.slides, NOTES, strict=True):
        slide.notes_slide.notes_text_frame.text = note
    meta = prs.core_properties  # else the library's author stays in the file
    meta.author = meta.last_modified_by = "Mohamed Sahad M"
    meta.title = "Cashflow Copilot: pitch deck"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(OUT))
    print(f"wrote {OUT} ({len(prs.slides)} slides)")


if __name__ == "__main__":
    main()
