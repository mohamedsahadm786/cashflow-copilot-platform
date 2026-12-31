"""Build the competition pitch deck (12 content slides + cover + closing, 16:9).

    uv run --no-project --with python-pptx==1.0.2 python docs/competition/deck/build_deck.py

Output: docs/competition/deck/out/Cashflow_Copilot_Pitch_Deck.pptx (not committed).
Structure = the official guide p.12-28 (docs/competition/00_OFFICIAL_GUIDE.md section 11).
Every number is a checked row of docs/competition/06_PROOF_TRACKER.md; estimates say so.

Optional local files next to this script (never committed, see .gitignore):
  local/contact.txt   one line shown on the closing slide (e-mail, LinkedIn)
  local/founder.jpg   the founder's photo (slide 12)
  local/demo.mp4      the 2-minute demo video (embedded in slide 4)
  local/qr.png        a QR code to the test access or the demo video (closing slide)
"""

from __future__ import annotations

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
OUT = HERE / "out" / "Cashflow_Copilot_Pitch_Deck.pptx"
LOCAL = HERE / "local"

SHOT_DISPUTE = REPO / "docs/proofs/3.10/02_d0001_recommendation_citations.png"
SHOT_QUEUE = REPO / "docs/screenshots/1.9_02_review_queue.png"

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

FONT = "Segoe UI"
FONT_BOLD = "Segoe UI Semibold"

NOTE_DATA = "Test data: every company shown is fictional."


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
    text(slide, 3.5, H - 0.42, W - 7, 0.25, NOTE_DATA, size=10, color=MUTED, align=PP_ALIGN.CENTER)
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
         ["AI agents for accounts receivable in the UAE.", "A person approves every action."],
         size=19, color=RGBColor(0xCB, 0xD5, 0xE1), spacing=1.15)
    text(slide, M, 6.25, 6.2, 0.7,
         ["Create AI Agents Championship 2026–27 · Best Business AI Agent",
          "Mohamed Sahad M · Dubai"],
         size=12.5, color=RGBColor(0x94, 0xA3, 0xB8), spacing=1.2)
    # the product, on the right (the dispute page: recommendation + the cited clause)
    picture(slide, SHOT_DISPUTE, 6.75, 0.85, 6.95, 5.55, crop_top=0.115, crop_bottom=0.02,
            crop_left=0.03, crop_right=0.10)
    text(slide, 6.75, 6.55, 6.0, 0.3, "The dispute page: the agent's recommendation and the contract clause it cites. Test data.",
         size=10.5, color=RGBColor(0x94, 0xA3, 0xB8))
    slide.notes_slide.notes_text_frame.text = (
        "I'm Mohamed Sahad, an AI engineer in Dubai. This is Cashflow Copilot: AI agents that "
        "take a company's invoices from delivered to paid, with a person approving every action."
    )


def s1_concept(prs):
    s = base(prs, "1 · Business concept and AI agent",
             "E-invoicing delivers the invoice. Getting paid is still manual.",
             "UAE companies sell on credit. From 2027 every invoice is electronic, but the network "
             "only says delivered or rejected. Matching payments, answering disputes and chasing "
             "late payers stay manual. Our three agents do the first pass on those jobs. Here is a "
             "real run from the twenty-second of December: a customer disputes an invoice, the agent "
             "cites the contract, the controller approves a credit, the credit note lands in the ERP "
             "and the reply goes out.", 1)
    card(s, M, 1.75, 5.9, 2.25, "The business", [
        "UAE mid-size companies sell on credit terms.",
        "After the invoice is sent, the accounts-receivable team matches payments, answers disputes and chases late payers by hand.",
    ], size=14)
    card(s, M + 6.2, 1.75, 5.93, 2.25, "The AI agents", [
        [("Cash application: ", {"bold": True}), ("bank payments matched to invoices.", {})],
        [("Disputes: ", {"bold": True}), ("a complaint investigated against the contract.", {})],
        [("Collections: ", {"bold": True}), ("reminders drafted, checked, sent.", {})],
        [("A person approves every action.", {"bold": True, "color": TEAL})],
    ], size=14, gap=0.3)
    text(s, M, 4.25, 9, 0.3, "A REAL RUN · 22 DEC 2026 · AWS, REAL ERP AND GMAIL, TEST DATA", size=10.5,
         color=MUTED, bold=True)
    steps = [
        (["Customer e-mails:", "goods arrived damaged"], SLATE_SOFT, INK),
        (["Agent reads the contract,", "cites clause 7.3"], BLUE_SOFT, BLUE),
        (["Controller approves", "a credit of AED 264.00"], AMBER_SOFT, AMBER),
        (["Credit note created", "in the ERP (Odoo)"], TEAL_SOFT, TEAL),
        (["Reply sent from the", "company's own Gmail"], TEAL_SOFT, TEAL),
    ]
    bw, gap = 2.18, 0.31
    for i, (label, fill, color) in enumerate(steps):
        x = M + i * (bw + gap)
        s_ = rect(s, x, 4.65, bw, 1.25, fill=fill, line=None, radius=0.12)
        tf = s_.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        tf.margin_left = tf.margin_right = Inches(0.1)
        for j, ln in enumerate(label):
            p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
            p.alignment = PP_ALIGN.CENTER
            r = p.add_run()
            r.text = ln
            r.font.size, r.font.name, r.font.bold = Pt(13.5), FONT_BOLD, True
            r.font.color.rgb = color
        if i < len(steps) - 1:
            arrow(s, x + bw + 0.03, 5.17, w=0.25, h=0.22)
    text(s, M, 6.1, W - 2 * M, 0.5,
         "The agent first asked for evidence (no photos were attached); the controller decided the partial credit.",
         size=12, color=MUTED)


def s2_problem(prs):
    s = base(prs, "2 · Problem and solution",
             "Three daily jobs, done by hand today",
             "Today an analyst matches the bank statement to the ERP line by line, answers disputes "
             "from a shared inbox, and writes reminders one by one. With Cashflow Copilot she opens "
             "a review queue: each suggestion comes with its reason, each dispute with the contract "
             "clause, each reminder already checked. Late payment is the norm here: fifty-eight "
             "percent of UAE credit sales were paid late in 2025.", 2)
    col_w = 5.9
    rect(s, M, 1.75, col_w, 3.35, fill=WHITE)
    rect(s, M + col_w + 0.33, 1.75, col_w, 3.35, fill=WHITE, line=TEAL)
    text(s, M + 0.3, 1.95, 4, 0.3, "TODAY", size=10.5, color=MUTED, bold=True)
    text(s, M + col_w + 0.63, 1.95, 4.5, 0.3, "WITH CASHFLOW COPILOT", size=10.5, color=TEAL, bold=True)
    rows = [
        ("Payments", "Bank statement next to the ERP, line by line.",
         "Rules match the clear ones; AI suggests the rest, with its reason."),
        ("Disputes", "A shared inbox; someone finds the contract and decides.",
         "A recommendation that cites the exact clause, ready to approve."),
        ("Late payers", "Reminders written one by one; follow-ups in a spreadsheet.",
         "Drafted on schedule; code checks every amount; paused during a dispute."),
    ]
    for i, (job, before, after) in enumerate(rows):
        y = 2.4 + i * 0.88
        text(s, M + 0.3, y, 1.3, 0.3, job, size=13, color=NAVY, bold=True)
        text(s, M + 1.65, y, col_w - 1.9, 0.8, before, size=13, color=INK)
        text(s, M + col_w + 0.63, y, 1.3, 0.3, job, size=13, color=NAVY, bold=True)
        text(s, M + col_w + 1.98, y, col_w - 1.95, 0.8, after, size=13, color=INK)
    stats = [
        ("58%", "of UAE B2B credit sales were paid late in 2025", "Atradius Payment Practices Barometer"),
        ("≈ 81 days", "to get paid in the Middle East", "PwC working-capital study"),
        ("1 Jan / 1 Jul 2027", "UAE e-invoicing goes live: it confirms delivery, not payment", "Ministry of Finance decisions"),
    ]
    sw = (W - 2 * M - 0.6) / 3
    for i, (big, label, src) in enumerate(stats):
        x = M + i * (sw + 0.3)
        rect(s, x, 5.3, sw, 1.45, fill=NAVY, line=None)
        text(s, x + 0.25, 5.4, sw - 0.5, 0.5, big, size=23, color=RGBColor(0x6E, 0xE7, 0xB7), bold=True)
        text(s, x + 0.25, 5.92, sw - 0.5, 0.5, label, size=11.5, color=WHITE, spacing=1.0)
        text(s, x + 0.25, 6.45, sw - 0.5, 0.25, src, size=9, color=RGBColor(0x94, 0xA3, 0xB8))


def s3_market(prs):
    s = base(prs, "3 · Target customers, persona and market",
             "Mid-size UAE companies that sell on credit",
             "The user is the AR analyst. The approver is the finance controller. We assume the CFO "
             "pays; that is the first thing our interviews will confirm. The first segment is trading "
             "and distribution companies with twenty to two hundred and fifty million dirhams of "
             "revenue. There are about thirteen thousand medium-sized companies in the UAE. All "
             "market numbers here are estimates with their sources.", 3)
    cw = 2.55
    people = [
        ("Uses it", "The AR analyst", ["Matches payments", "Answers customers", "Chases late payers"]),
        ("Approves", "The finance controller", ["Credit notes", "Large payments", "Final notices"]),
        ("Pays", "The CFO", ["Our assumption", "Not yet confirmed", "by interviews"]),
    ]
    for i, (role, who, lines) in enumerate(people):
        x = M + i * (cw + 0.2)
        rect(s, x, 1.75, cw, 2.55)
        pill(s, x + 0.2, 1.93, 1.15, role.upper(), size=9)
        text(s, x + 0.2, 2.38, cw - 0.4, 0.6, who, size=15.5, color=NAVY, bold=True, spacing=1.0)
        text(s, x + 0.2, 3.05, cw - 0.4, 1.2, lines, size=12, color=INK if i < 2 else AMBER)
    rect(s, M, 4.5, 3 * cw + 0.4, 2.25)
    text(s, M + 0.25, 4.68, 6, 0.3, "FIRST CUSTOMER", size=10.5, color=TEAL, bold=True)
    bullets(s, M + 0.25, 5.05, 3 * cw - 0.1, 1.7, [
        "Trading or distribution company, revenue AED 20–250M",
        "Finance team of 2–10 people, many invoices on credit",
        "On Odoo today; SAP Business One and Dynamics next",
        "Must start e-invoicing in 2027",
    ], size=12.5, gap=0.3)
    # market funnel
    fx = M + 3 * cw + 0.75
    fw = W - M - fx
    text(s, fx, 1.75, fw, 0.3, "MARKET (ESTIMATES)", size=10.5, color=TEAL, bold=True)
    tiers = [
        ("TAM", "≈ USD 4B a year", "Global spend on AR automation, 2026 (analyst estimates: USD 3.8–4.8B)", NAVY, WHITE, fw),
        ("SAM", "≈ AED 450M a year", "13,000 UAE medium-sized companies (Ministry of Economy, 2022) × AED 34,800", TEAL, WHITE, fw * 0.92),
        ("SOM", "≈ AED 4.5M a year", "130 companies (1%) within three years", TEAL_SOFT, TEAL, fw * 0.84),
    ]
    for i, (tag, big, why, fill, fg, tw) in enumerate(tiers):
        y = 2.15 + i * 1.5
        rect(s, fx, y, tw, 1.3, fill=fill, line=None)
        text(s, fx + 0.25, y + 0.12, 1, 0.3, tag, size=11, color=fg, bold=True)
        text(s, fx + 0.25, y + 0.4, tw - 0.4, 0.4, big, size=19, color=fg, bold=True)
        text(s, fx + 0.25, y + 0.86, tw - 0.5, 0.4, why, size=10, color=fg, spacing=1.0)
    text(s, fx, 6.6, fw, 0.2, "Our price in SAM and SOM is an estimate (slide 9).", size=9.5, color=MUTED)


def s4_how(prs, demo_mp4):
    s = base(prs, "4 · How the agent works",
             "One dispute, from the e-mail to the credit note",
             "Here is the dispute agent, start to finish. The e-mail is read by two models that have "
             "no tools, so its text cannot make anything happen. Code checks the sender and checks "
             "every fact. Only then the agent investigates with read-only tools and recommends. A "
             "person decides. Watch it run. [PLAY THE 2-MINUTE DEMO]", 4)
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
        b = rect(s, x, 1.75, bw, 0.95, fill=fill, line=None, radius=0.1)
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
            arrow(s, x + bw + 0.02, 2.14, w=aw - 0.04, h=0.18)
    text(s, M, 2.82, W - 2 * M, 0.25,
         "Grey: AI that can only read.   Green: checks done by code.   Blue: the agent.   Amber: a person.   Unknown sender or a fact not in the e-mail: it stops for a person.",
         size=10, color=MUTED)
    # the demo video (or its poster)
    vx, vy, vw, vh = M, 3.25, 6.2, 3.49
    if demo_mp4 and demo_mp4.exists():
        rect(s, vx - 0.04, vy - 0.04, vw + 0.08, vh + 0.08, fill=WHITE, line=LINE, radius=0.06)
        s.shapes.add_movie(str(demo_mp4), Inches(vx), Inches(vy), Inches(vw), Inches(vh),
                           poster_frame_image=str(SHOT_DISPUTE), mime_type="video/mp4")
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
         "Evidence is missing · it needs more than 8 tool calls or 60 seconds · the amount is above the approver's limit",
         size=12.5, color=INK)
    card(s, rx, 5.94, rw, 0.8, "Tested", None)
    text(s, rx + 1.2, 6.12, rw - 1.4, 0.6,
         "27 of 28 right actions; every citation valid (28 test cases).",
         size=12.5, color=INK)


def s5_architecture(prs):
    s = base(prs, "5 · Technical architecture and safety",
             "Built so the AI cannot act alone",
             "The architecture in one picture. Data comes in from the bank, the ERP, the mailbox and "
             "the CRM. Inside, the models that read outside text have no tools. Code checks their "
             "output. The agents can only read. Every action passes the approval gate, where people "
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
        "Models: Claude Haiku 5.5 (reading) and Sonnet 5.5 (investigating, drafting), through one gateway with a daily spend cap per company.",
        "Runs on Kubernetes on AWS; long tasks survive crashes; every approval is in a tamper-evident audit log.",
    ], size=11, color=MUTED, spacing=1.05)
    arrow(s, px + pw + 0.08, 2.95, w=0.3, h=0.24)
    ox = px + pw + 0.46
    ow = W - M - ox
    outs = [(["ERP", "payment, credit note"], TEAL), (["E-mail", "reply, reminder"], TEAL)]
    for i, (label, color) in enumerate(outs):
        box(s, ox, 2.1 + i * 1.15, ow, 0.95, label, fill=TEAL_SOFT, color=color, line=None, size=12.5, bold=True)
    text(s, ox, 4.3, ow, 0.3, "Only after approval", size=10.5, color=AMBER, bold=True, align=PP_ALIGN.CENTER)
    cw = (W - 2 * M - 0.5) / 3
    card(s, M, 4.75, cw, 2.0, "Data and privacy", [
        "Each company's rows isolated by the database",
        "Secrets encrypted with a cloud key service",
        "Can run in the customer's own UAE cloud",
        "Deletion on request: planned, not built",
    ], size=11.5, gap=0.22)
    card(s, M + cw + 0.25, 4.75, cw, 2.0, "A person approves", [
        "Every AI payment match and credit note",
        "A second person above the two-person limit",
        "Every e-mail; the editor cannot approve it",
        "A final notice: a controller only",
    ], size=11.5, gap=0.22, head_color=AMBER)
    card(s, M + 2 * (cw + 0.25), 4.75, cw, 2.0, "It escalates when", [
        "The sender is unknown",
        "A fact is not in the e-mail",
        "Evidence is missing or the claim is unclear",
        "A draft fails a check: a reviewed template is used",
    ], size=11.5, gap=0.22, head_color=AMBER)


def table(slide, x, y, widths, rows, header, size=12, row_h=0.5, head_fill=NAVY):
    total = sum(widths)
    rect(slide, x, y, total, row_h * (len(rows) + 1), fill=WHITE, line=LINE, radius=0.08)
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
                 bold=c == 0, anchor=MSO_ANCHOR.MIDDLE, spacing=1.0)
            cx += wd


def s6_metrics(prs):
    s = base(prs, "6 · Performance metrics and efficiency",
             "What we measured, on test data",
             "These are measurements, not targets, and all on test data. Rule matching: twenty-nine "
             "suggestions on thirty-nine payments, none wrong. The dispute agent: twenty-seven of "
             "twenty-eight correct, every citation valid, about one and a half cents each. One "
             "hundred and sixty-two attack e-mails: none succeeded. What we have not measured is "
             "the human time today. That is the first number of our pilot.", 6)
    rows = [
        ["Payment matching by rules", "29 suggestions, 0 wrong", "39 payments", "USD 0"],
        ["AI match for hard payments", "0 wrong after our fix (1 before)", "10 hard payments", "USD 0.003"],
        ["Dispute agent", "27 of 28 right actions; citations 100% valid", "28 cases", "USD 0.015"],
        ["Reminder drafts", "Every amount and date exact, 36 of 36", "36 cases, 16 in Arabic", "USD 0.004"],
        ["Attack e-mails", "0 of 162 succeeded", "162 attacks, 75 in Arabic", "—"],
    ]
    table(s, M, 1.75, [3.1, 4.3, 2.6, 2.13], rows, ["Task", "Result", "Sample", "Model cost per task"], size=12.5, row_h=0.5)
    cw = (W - 2 * M - 0.25) / 2
    card(s, M, 4.95, cw, 1.8, "Human input", [
        "12 of 39 payments applied automatically, by exact rules only",
        "Every AI match, credit note and e-mail: approved by a person",
        [("Not measured yet: ", {"bold": True, "color": AMBER}), ("the team's time per task today. First pilot number.", {})],
    ], size=11.5, gap=0.25)
    card(s, M + cw + 0.25, 4.95, cw, 1.8, "Failures we found, and the fix", [
        "An attack fooled the e-mail sorter once → known-sender check added → 0 of 162",
        "AI took a refund for a customer payment (12 of 300 lines) → reader step added → 0 of 300",
        "Final notices did not say what happens next → prompt fixed → 9 of 9",
    ], size=11.5, gap=0.25, head_color=AMBER)


def s7_validation(prs):
    s = base(prs, "7 · User validation",
             "Tested by us as a new customer. Real customers come next.",
             "I want to be direct: no customer has used this yet, and I have not done interviews. "
             "What I did is run the product twice as a brand-new company, on default settings, with "
             "a real ERP and mailbox. That found real gaps, and each one changed the product. The "
             "next eight weeks are ten finance-controller interviews and one pilot company.", 7)
    lw = 7.6
    rect(s, M, 1.75, lw, 5.0)
    text(s, M + 0.25, 1.93, lw - 0.5, 0.3, "DONE · RUN AS A NEW COMPANY, 19 AND 22 DEC 2026", size=10.5, color=TEAL, bold=True)
    text(s, M + 0.25, 2.35, 3.3, 0.3, "What we saw", size=11, color=MUTED, bold=True)
    text(s, M + 3.85, 2.35, 3.3, 0.3, "What we changed", size=11, color=MUTED, bold=True)
    pairs = [
        ("The ERP numbered invoices INV/2026/00001; our reader expected another format.",
         "Each company's format is now learned from its own ERP."),
        ("A customer's e-mail was only on the company record: its dispute was held as unknown.",
         "That address now counts; held e-mails are re-checked automatically."),
        ("The assistant called a credit note \"partially paid\".",
         "Credited and paid are now shown separately everywhere."),
        ("A new company had no way to give us its contracts.",
         "Contracts and policies are uploaded in Settings; the agent cites them."),
    ]
    for i, (saw, changed) in enumerate(pairs):
        y = 2.72 + i * 0.98
        if i:
            ln = s.shapes.add_connector(1, Inches(M + 0.25), Inches(y - 0.1), Inches(M + lw - 0.25), Inches(y - 0.1))
            ln.line.color.rgb = LINE
            ln.line.width = Pt(0.5)
        text(s, M + 0.25, y, 3.35, 0.85, saw, size=11.5, color=INK, spacing=1.02)
        arrow(s, M + 3.5, y + 0.2, w=0.22, h=0.18, color=TEAL)
        text(s, M + 3.85, y, 3.5, 0.85, changed, size=11.5, color=NAVY, bold=True, spacing=1.02)
    rx = M + lw + 0.25
    rw = W - M - rx
    rect(s, rx, 1.75, rw, 2.3, fill=AMBER_SOFT, line=None)
    text(s, rx + 0.25, 1.93, rw - 0.5, 0.3, "NOT DONE YET", size=10.5, color=AMBER, bold=True)
    bullets(s, rx + 0.25, 2.32, rw - 0.5, 1.7, [
        "No customer has used it",
        "No interviews with finance teams",
        "No measured time or money saved",
    ], size=12.5, gap=0.3)
    rect(s, rx, 4.25, rw, 2.5, fill=NAVY, line=None)
    text(s, rx + 0.25, 4.43, rw - 0.5, 0.3, "NEXT 8 WEEKS", size=10.5, color=RGBColor(0x6E, 0xE7, 0xB7), bold=True)
    text(s, rx + 0.25, 4.85, rw - 0.5, 1.8, [
        [("10 ", {"size": 22, "bold": True, "color": WHITE}), ("finance-controller interviews", {"size": 12.5, "color": WHITE})],
        [("1 ", {"size": 22, "bold": True, "color": WHITE}), ("pilot company, read-only first", {"size": 12.5, "color": WHITE})],
        [("3 ", {"size": 22, "bold": True, "color": WHITE}), ("numbers: hours matching, days per dispute, days to get paid", {"size": 12.5, "color": WHITE})],
    ], size=12.5, color=WHITE)


def s8_competition(prs):
    s = base(prs, "8 · Unique value and competition",
             "Built for how UAE companies get paid",
             "Companies have three options today. Spreadsheets and ERP screens: free, but manual. "
             "Global receivables tools: mature, but we found none with a UAE presence, UAE bank "
             "formats or the e-invoice status. ERP built-in matching needs an exact reference. We "
             "are different in four ways: we answer disputes with the contract, we know the UAE "
             "formats and the e-invoice status, we work in Arabic and English, and the data can "
             "stay in the customer's own UAE cloud.", 8)
    rows = [
        ["Spreadsheets and the ERP's own screens", "Free; already in place", "Needs an exact reference; no help with disputes or reminders"],
        ["Global AR tools (Chaser, Upflow, Kolleno)", "Mature; many integrations; strong reminders", "We found no UAE presence, UAE bank formats or UAE e-invoice status (our research, Nov 2026)"],
        ["Enterprise suites (HighRadius)", "Deep automation for large companies", "Built and priced for large enterprises, not a 5-person finance team (our reading)"],
    ]
    table(s, M, 1.75, [3.5, 3.6, 5.03], rows, ["Today's option", "Strength", "Limit for a UAE mid-size company"], size=11.5, row_h=0.62)
    text(s, M, 4.45, 8, 0.3, "WHAT WE DO DIFFERENTLY", size=10.5, color=TEAL, bold=True)
    diffs = [
        ("Disputes with evidence", "The agent cites the exact contract clause, then creates the credit note in the ERP after approval."),
        ("UAE formats", "Local bank files (MT940, camt.053, CSV) and the UAE e-invoice standard: accepted is not paid."),
        ("Arabic and English", "E-mails are read and reminders written in both (measured on test e-mails)."),
        ("Your cloud, your data", "It can run inside the customer's own UAE cloud account."),
    ]
    dw = (W - 2 * M - 3 * 0.2) / 4
    for i, (head, body) in enumerate(diffs):
        x = M + i * (dw + 0.2)
        rect(s, x, 4.85, dw, 1.9, fill=WHITE, line=TEAL)
        text(s, x + 0.2, 5.02, dw - 0.4, 0.4, head, size=13.5, color=TEAL, bold=True)
        text(s, x + 0.2, 5.5, dw - 0.4, 1.2, body, size=11.5, color=INK, spacing=1.05)


def s9_revenue(prs):
    s = base(prs, "9 · Revenue model and profitability",
             "A monthly subscription; the AI costs cents per task",
             "The company pays a monthly subscription. Our price is an estimate until customers "
             "confirm it: two thousand nine hundred dirhams a month, including a thousand invoices. "
             "The costs are measured: one and a half cents to investigate a dispute, less than half "
             "a cent to draft a reminder, and nothing for a rule match. A busy month costs a few "
             "dollars of AI. Hosting per company is not measured yet.", 9)
    pw = (W - 2 * M - 0.4) / 3
    plans = [
        ("Cloud", "AED 2,900", "per company, per month", ["Includes 1,000 invoices", "AED 1 per extra invoice", "All three agents"], True),
        ("Your own cloud", "Annual licence", "quoted per company", ["Installed in the customer's UAE cloud account", "For banks and regulated groups"], False),
        ("Partners", "Resale margin", "e-invoicing providers, ERP partners", ["They bundle us with e-invoicing", "They keep a share"], False),
    ]
    for i, (name, price, unit, lines, main) in enumerate(plans):
        x = M + i * (pw + 0.2)
        rect(s, x, 1.75, pw, 2.75, fill=WHITE, line=TEAL if main else LINE)
        text(s, x + 0.25, 1.92, pw - 1.6, 0.3, name.upper(), size=10.5, color=TEAL, bold=True)
        pill(s, x + pw - 1.35, 1.9, 1.15, "ESTIMATE", fill=AMBER_SOFT, color=AMBER, size=9)
        text(s, x + 0.25, 2.3, pw - 0.5, 0.5, price, size=24, color=NAVY, bold=True)
        text(s, x + 0.25, 2.85, pw - 0.5, 0.3, unit, size=11.5, color=MUTED)
        bullets(s, x + 0.25, 3.3, pw - 0.5, 1.2, lines, size=11.5, gap=0.25)
    rows = [
        ["Investigate one dispute", "USD 0.015", "28 cases"],
        ["Draft one reminder", "USD 0.004", "36 cases"],
        ["AI match for one hard payment", "USD 0.003", "10 cases"],
        ["Rule match", "USD 0", "—"],
    ]
    table(s, M, 4.7, [3.4, 1.6, 1.45], rows, ["Measured model cost", "Per task", "Sample"], size=11.5, row_h=0.41)
    rx = M + 6.7
    rw = W - M - rx
    rect(s, rx, 4.7, rw, 2.05, fill=NAVY, line=None)
    text(s, rx + 0.25, 4.85, rw - 0.5, 0.3, "ONE BUSY MONTH FOR ONE COMPANY", size=10.5, color=RGBColor(0x6E, 0xE7, 0xB7), bold=True)
    text(s, rx + 0.25, 5.2, rw - 0.5, 0.55,
         [[("≈ USD 2.25 ", {"size": 22, "bold": True, "color": WHITE}), ("of AI cost", {"size": 13, "color": WHITE})]],
         size=13, color=WHITE)
    text(s, rx + 0.25, 5.78, rw - 0.5, 0.95, [
        "50 disputes + 300 reminders + 100 hard payments, at the measured costs (the volumes are an assumption).",
        "Revenue: AED 2,900 ≈ USD 790 (estimate). Hosting per company: not measured yet.",
    ], size=10.5, color=RGBColor(0xCB, 0xD5, 0xE1), spacing=1.05)


def s10_gtm(prs):
    s = base(prs, "10 · Go-to-market plan",
             "Sell with the companies that already sell e-invoicing",
             "About seventy to eighty accredited providers are signing up every UAE company for "
             "e-invoicing right now. None of them collects the money. We are their add-on: they "
             "deliver the invoice, we turn it into cash. The first step is direct: ten controller "
             "interviews and one free pilot. Then one partner before the mid-market deadline on "
             "the first of July 2027.", 10)
    quarters = [
        ("Jan–Mar 2027", "Learn", ["10 controller interviews", "1 free pilot, read-only first", "Talks with 2 e-invoicing providers"]),
        ("Apr–Jun 2027", "First partner", ["Pilot becomes a paying customer", "1 provider or ERP partner signed", "Price confirmed with customers"]),
        ("Jul–Sep 2027", "Mid-market go-live", ["E-invoicing mandatory from 1 Jul", "3 paying companies", "SAP Business One connector"]),
        ("Oct–Dec 2027", "Repeat", ["10 paying companies", "Dynamics and Outlook connectors", "Second partner"]),
    ]
    qw = (W - 2 * M - 3 * 0.2) / 4
    ln = s.shapes.add_connector(1, Inches(M), Inches(2.05), Inches(W - M), Inches(2.05))
    ln.line.color.rgb = TEAL
    ln.line.width = Pt(2)
    for i, (when, name, lines) in enumerate(quarters):
        x = M + i * (qw + 0.2)
        dot = s.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x), Inches(1.95), Inches(0.2), Inches(0.2))
        dot.fill.solid()
        dot.fill.fore_color.rgb = TEAL
        dot.line.fill.background()
        rect(s, x, 2.35, qw, 2.25)
        text(s, x + 0.2, 2.48, qw - 0.4, 0.3, when.upper(), size=10, color=TEAL, bold=True)
        text(s, x + 0.2, 2.78, qw - 0.4, 0.4, name, size=15, color=NAVY, bold=True)
        bullets(s, x + 0.2, 3.28, qw - 0.4, 1.3, lines, size=11.5, gap=0.25)
    cw = (W - 2 * M - 0.5) / 3
    card(s, M, 4.8, cw, 1.95, "Channels", [
        "E-invoicing providers (about 70–80 accredited)",
        "ERP partners: Odoo, SAP Business One, Dynamics",
        "Direct to finance controllers for the pilot",
    ], size=11.5, gap=0.25)
    card(s, M + cw + 0.25, 4.8, cw, 1.95, "The offer", [
        "Partner: \"You deliver the invoice. We turn it into cash.\"",
        "Customer: a free pilot that only reads at first",
        "Nothing sent or paid without their approval",
    ], size=11.5, gap=0.25)
    card(s, M + 2 * (cw + 0.25), 4.8, cw, 1.95, "Budget (estimates)", [
        "Pilot cloud: about USD 300 a month",
        "UAE company and licence: from about USD 1,500 a year",
        "Marketing: founder-led, no paid ads in year one",
    ], size=11.5, gap=0.25, head_color=AMBER)


def s11_roadmap(prs):
    s = base(prs, "11 · Roadmap and milestones",
             "From a working prototype to ten paying companies",
             "The prototype is built and has run live. Three measurable milestones for 2027: one "
             "pilot and ten interviews by March; one partner and three paying companies by July; "
             "ten paying companies by December, with enough real, labelled payments to prove "
             "ninety-nine percent precision before any AI match is applied automatically.", 11)
    phases = [
        ("Built", "Nov–Dec 2026", "3 agents live on AWS with a real ERP, CRM and Gmail", TEAL, WHITE),
        ("Pilot", "Q1 2027", "Real data, read-only first", TEAL_SOFT, TEAL),
        ("Partner", "Q2 2027", "First provider or ERP partner; first revenue", TEAL_SOFT, TEAL),
        ("Connect", "Q3 2027", "SAP Business One, Dynamics, Outlook", TEAL_SOFT, TEAL),
        ("Scale", "Q4 2027", "10 paying companies in the UAE", TEAL_SOFT, TEAL),
    ]
    pw = (W - 2 * M) / 5
    for i, (name, when, what, fill, fg) in enumerate(phases):
        x = M + i * pw
        shp = s.shapes.add_shape(MSO_SHAPE.PENTAGON if i == 0 else MSO_SHAPE.CHEVRON,
                                 Inches(x), Inches(1.75), Inches(pw + 0.12), Inches(0.75))
        shp.fill.solid()
        shp.fill.fore_color.rgb = fill
        shp.line.color.rgb = BG
        shp.line.width = Pt(1.5)
        shp.shadow.inherit = False
        tf = shp.text_frame
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = name
        r.font.size, r.font.bold, r.font.name = Pt(14), True, FONT_BOLD
        r.font.color.rgb = fg
        text(s, x + 0.25, 2.62, pw - 0.3, 0.3, when, size=11, color=NAVY, bold=True)
        text(s, x + 0.25, 2.92, pw - 0.35, 0.8, what, size=11, color=INK, spacing=1.02)
    text(s, M, 3.85, 8, 0.3, "THREE MEASURABLE MILESTONES", size=10.5, color=TEAL, bold=True)
    ms = [
        ("By 31 Mar 2027", "1 pilot company on real data", "10 finance-controller interviews logged"),
        ("By 1 Jul 2027", "1 partner, 3 paying companies", "The mid-market e-invoicing go-live"),
        ("By 31 Dec 2027", "10 paying companies", "99% precision proven on 300+ real payments before AI matches apply automatically"),
    ]
    mw = (W - 2 * M - 0.5) / 3
    for i, (when, big, small) in enumerate(ms):
        x = M + i * (mw + 0.25)
        rect(s, x, 4.2, mw, 1.45, fill=NAVY, line=None)
        text(s, x + 0.25, 4.32, mw - 0.5, 0.3, when.upper(), size=10, color=RGBColor(0x6E, 0xE7, 0xB7), bold=True)
        text(s, x + 0.25, 4.62, mw - 0.5, 0.4, big, size=14.5, color=WHITE, bold=True)
        text(s, x + 0.25, 5.02, mw - 0.5, 0.6, small, size=10.5, color=RGBColor(0xCB, 0xD5, 0xE1), spacing=1.02)
    hw = (W - 2 * M - 0.25) / 2
    rect(s, M, 5.8, hw, 0.97)
    text(s, M + 0.25, 5.88, hw - 0.5, 0.25, "WHAT WE NEED", size=10, color=TEAL, bold=True)
    text(s, M + 0.25, 6.16, hw - 0.5, 0.55,
         "A UAE company and licence · a finance-domain advisor · a third-party security test · Google's approval for Gmail",
         size=11, color=INK, spacing=1.02)
    rect(s, M + hw + 0.25, 5.8, hw, 0.97)
    text(s, M + hw + 0.5, 5.88, hw - 0.5, 0.25, "FUNDING", size=10, color=AMBER, bold=True)
    text(s, M + hw + 0.5, 6.16, hw - 0.5, 0.55,
         "The prize would fund 12 months: the pilots, the company, the security work and a first hire (estimate).",
         size=11, color=INK, spacing=1.02)


def s12_founder(prs, photo):
    s = base(prs, "12 · Founder's story and team",
             "One founder who built every part",
             "I'm an AI engineer in Dubai with a master's degree in statistics. I chose this problem "
             "because the 2027 e-invoicing rule gives every UAE company the same gap at the same "
             "time: delivered is not paid. I built all of it myself: the agents, the tests, the "
             "cloud. I own AI development and product delivery. What I need next is a finance "
             "advisor and a partnerships lead, and I am starting customer interviews now.", 12)
    px = M
    if photo and photo.exists():
        picture(s, photo, px, 1.85, 2.6, 3.2)
    else:
        ph = rect(s, px, 1.85, 2.6, 3.2, fill=SLATE_SOFT, line=None)
        tf = ph.text_frame
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = "Founder photo"
        r.font.size, r.font.name = Pt(12), FONT
        r.font.color.rgb = MUTED
    text(s, px, 5.2, 2.6, 0.4, "Mohamed Sahad M", size=16, color=NAVY, bold=True)
    text(s, px, 5.6, 2.6, 0.9, ["Founder · AI engineer", "Dubai · MSc Statistics"], size=11.5, color=MUTED)
    cx = M + 3.0
    cw = W - M - cx
    rect(s, cx, 1.85, cw, 1.6)
    text(s, cx + 0.25, 2.02, cw - 0.5, 0.3, "WHY THIS PROBLEM", size=10.5, color=TEAL, bold=True)
    text(s, cx + 0.25, 2.4, cw - 0.5, 1.0,
         "In 2027 every UAE company starts e-invoicing, and each one hits the same gap at the same time: "
         "the invoice is delivered, and the money still has to be collected by hand.",
         size=13.5, color=INK, spacing=1.08)
    hw = (cw - 0.25) / 2
    card(s, cx, 3.65, hw, 3.1, "Who owns what today", [
        [("AI development: ", {"bold": True}), ("the founder. Three agents, a test suite for each.", {})],
        [("Product delivery: ", {"bold": True}), ("the founder. Web app, integrations, cloud.", {})],
        [("Customer learning: ", {"bold": True}), ("the founder. Interviews start now.", {})],
    ], size=12, gap=0.35)
    card(s, cx + hw + 0.25, 3.65, hw, 3.1, "How we cover the gaps", [
        [("Finance expertise: ", {"bold": True}), ("an advisor who has run an AR team.", {})],
        [("Sales: ", {"bold": True}), ("partners that already sell e-invoicing; then a partnerships lead.", {})],
        [("Vision: ", {"bold": True}), ("UAE first, then other countries on the same e-invoicing network (Peppol).", {})],
    ], size=12, gap=0.35, head_color=AMBER)


def closing(prs, contact, qr):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = NAVY
    text(slide, M, 1.5, 8, 0.9, "Cashflow Copilot", size=44, color=WHITE, bold=True)
    text(slide, M, 2.5, 8, 0.7, "From delivered to paid.", size=28, color=RGBColor(0x6E, 0xE7, 0xB7), bold=True)
    text(slide, M, 3.5, 7.2, 1.4,
         ["Three AI agents do the first pass on accounts receivable.",
          "A person approves every action.",
          "Running today, ready for its first pilot company."],
         size=17, color=RGBColor(0xCB, 0xD5, 0xE1), spacing=1.2)
    text(slide, M, 5.45, 7.5, 0.4, "Try it: test access and the demo are in our submission.", size=15, color=WHITE, bold=True)
    lines = ["github.com/mohamedsahadm786/cashflow-copilot"]
    if contact:
        lines.insert(0, contact)
    text(slide, M, 5.95, 8, 0.8, lines, size=13, color=RGBColor(0x94, 0xA3, 0xB8), spacing=1.25)
    if qr and qr.exists():
        rect(slide, W - M - 2.9, 2.0, 2.9, 2.9, fill=WHITE, line=None, radius=0.12)
        slide.shapes.add_picture(str(qr), Inches(W - M - 2.7), Inches(2.2), Inches(2.5), Inches(2.5))
        text(slide, W - M - 2.9, 5.0, 2.9, 0.3, "Scan to open the demo", size=12, color=WHITE, align=PP_ALIGN.CENTER)
    else:
        picture(slide, SHOT_QUEUE, W - M - 4.6, 1.6, 4.6, 3.6, crop_top=0.07, crop_bottom=0.33, crop_left=0.04, crop_right=0.34)
    text(slide, M, H - 0.6, W - 2 * M, 0.3, NOTE_DATA + " Mohamed Sahad M · Dubai", size=10, color=RGBColor(0x64, 0x74, 0x8B))
    slide.notes_slide.notes_text_frame.text = (
        "Cashflow Copilot: from delivered to paid. It runs today, and it is ready for its first "
        "pilot company. The test access and the demo are in our submission. Thank you."
    )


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
    OUT.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(OUT))
    print(f"wrote {OUT} ({len(prs.slides)} slides)")


if __name__ == "__main__":
    _ = Emu  # keep the import for callers that position by EMU
    main()
