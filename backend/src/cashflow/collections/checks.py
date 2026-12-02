"""The code checks every reminder draft must pass before a person even sees it (phase 4.1).

    issues = check_draft(subject, body, language, rules)     # [] = the draft may be shown

A model writes the reminder's wording; **code decides whether that wording may be used**. A
draft with any issue is replaced by the reviewed template for its step and language
(`cashflow.collections.templates`), and the case records why (`fallback_reason`). The checks:

1. **Facts exact** (`amount_not_in_facts`, `number_not_in_facts`, `invoice_not_in_facts`,
   `date_not_in_facts`, `iban_not_tenant`): every number in the text is one the facts hold
   (the open amount or the invoice total, the days overdue / until due, a part of the issue
   or due date), every invoice number is this invoice's, every date is the issue or the due
   date, every IBAN is one of the tenant's own accounts. Amounts are read as numbers
   whatever their form: `24085`, `24,085.00`, `AED 24,085` and the same in Arabic-Indic
   digits (with the Arabic thousands and decimal separators) are all 24085.00.
2. **Language** (`language_mismatch`): the draft says it is in the language asked for, and
   its letters are (Arabic: at least 60% Arabic letters; English: under 10%).
3. **Required elements** (`missing_*`): the invoice number, the open amount, the due date,
   and how to pay (one of the tenant's IBANs).
4. **Forbidden content** (`forbidden_*`): threats; legal action, court, police, lawyers,
   blacklists, credit bureaus; interest, penalties or late fees (no tenant has such a
   policy in v1); discounts, waivers, percentages; changed or new bank details; links or
   email addresses outside the tenant's own domain; any IBAN not the tenant's.
5. **Length** (`too_long`): the body at most 1,200 characters, the subject at most 150.
6. **Tone per step** (`tone_*`): a friendly reminder says nothing urgent or final; only the
   final notice may say "final", and it must.

These are deliberately strict: a false alarm costs nothing (the template is correct and
reviewed), a missed one could put a wrong amount or a threat in a customer's inbox.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from cashflow.collections.cadence import Step
from cashflow.collections.facts import ReminderFacts
from cashflow.llm.schemas import ARABIC_DIGITS

MAX_BODY = 1200
MAX_SUBJECT = 150

_ARABIC_SEPARATORS = str.maketrans({"٬": ",", "٫": ".", "٪": "%"})  # noqa: RUF001
MONTHS_EN = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
MONTHS_EN_SHORT = [m[:3] for m in MONTHS_EN]
# Gregorian month names as written in the Gulf (Egyptian-style), and the Levantine names.
MONTHS_AR = (
    "يناير",
    "فبراير",
    "مارس",
    "أبريل",
    "مايو",
    "يونيو",
    "يوليو",
    "أغسطس",
    "سبتمبر",
    "أكتوبر",
    "نوفمبر",
    "ديسمبر",
)
MONTHS_AR_LEVANT = (
    "كانون الثاني",
    "شباط",
    "آذار",
    "نيسان",
    "أيار",
    "حزيران",
    "تموز",
    "آب",
    "أيلول",
    "تشرين الأول",
    "تشرين الثاني",
    "كانون الأول",
)
_AR_ALIASES = {"ابريل": 4, "إبريل": 4, "اغسطس": 8, "اكتوبر": 10}


def _month_number(word: str) -> int | None:
    w = word.strip().lower().rstrip(".")
    if w in MONTHS_EN:
        return MONTHS_EN.index(w) + 1
    if w[:3] in MONTHS_EN_SHORT and (len(w) == 3 or w == "sept"):
        return MONTHS_EN_SHORT.index(w[:3]) + 1
    if word.strip() in MONTHS_AR:
        return MONTHS_AR.index(word.strip()) + 1
    if word.strip() in MONTHS_AR_LEVANT:
        return MONTHS_AR_LEVANT.index(word.strip()) + 1
    return _AR_ALIASES.get(word.strip())


_EN_MONTH = r"(?:" + "|".join([*MONTHS_EN, "sept", *MONTHS_EN_SHORT]) + r")\.?"
_AR_MONTH = r"(?:" + "|".join([*MONTHS_AR_LEVANT, *MONTHS_AR, *_AR_ALIASES]) + r")"
# Not the tail of a longer word ("Omar 5" is not "Mar 5"; "حساب" holds no "آب").
_MONTH = rf"(?<![A-Za-z؀-ۿ])(?:{_EN_MONTH}|{_AR_MONTH})(?![A-Za-z؀-ۿ])"
_ORD = r"(?:st|nd|rd|th)?"
# Each pattern: (regex, which groups are day / month / year).
_DATE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)"), "ymd"),
    (re.compile(r"(?<!\d)(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})(?!\d)"), "dmy"),
    (
        re.compile(rf"(?<!\d)(\d{{1,2}}){_ORD}\s+(?:of\s+)?({_MONTH})[,\s]+(\d{{4}})(?!\d)", re.I),
        "dMy",
    ),
    (re.compile(rf"({_MONTH})\s+(\d{{1,2}}){_ORD},?\s+(\d{{4}})(?!\d)", re.I), "Mdy"),
    (re.compile(rf"(?<!\d)(\d{{1,2}}){_ORD}\s+(?:of\s+)?({_MONTH})(?![\w])", re.I), "dM"),
    (re.compile(rf"({_MONTH})\s+(\d{{1,2}}){_ORD}(?!\d)", re.I), "Md"),
]

_IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30})")
_INVOICE_EXACT = re.compile(r"(?<![A-Z0-9])INV-\d{4}-\d{4}(?!\d)", re.I)
_INVOICE_ANY = re.compile(r"(?<![A-Z0-9])INV[\s\-‐]?\d[\d\-]*", re.I)  # noqa: RUF001
_EMAIL = re.compile(r"[\w.+\-]+@([\w\-]+(?:\.[\w\-]+)+)")
_URL = re.compile(r"(?:https?://|www\.)([^\s/<>\"')]+)[^\s<>\"]*", re.I)
_BARE_DOMAIN = re.compile(r"\b((?:[a-z0-9\-]+\.)+(?:com|ae|net|org|io|co|info|biz|me|app))\b", re.I)
_NUMBER = re.compile(r"(?<!\d)(?<!\d[.,])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?!\d)")
_ARABIC_LETTER = re.compile(r"[؀-ۿݐ-ݿࢠ-ࣿ]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")

FORBIDDEN: dict[str, re.Pattern[str]] = {
    "forbidden_legal": re.compile(
        r"\b(legal|lawyers?|attorneys?|solicitors?|courts?|lawsuits?|litigation|sue|suing|"
        r"tribunal|judge?ments?|police|criminal|prosecut\w*|blacklist\w*|black\s+list\w*|"
        r"credit\s+bureau|aecb|collection\s+agenc\w*|debt\s+collect\w*|recovery\s+agenc\w*)\b"
        r"|قانوني|قانونية|محكمة|المحكمة|محام|المحامي|دعوى|قضائي|قضائية|الشرطة|شرطة|النيابة|"
        r"القائمة السوداء|الاتحاد للمعلومات الائتمانية|تحصيل الديون",
        re.I,
    ),
    "forbidden_threat": re.compile(
        r"\b(threat\w*|or else|consequences?|forced to|take action|suspend\w*|suspension|"
        r"cut off|stop (?:all )?(?:supplies|supply|deliveries|delivery))\b"
        r"|تهديد|عواقب|إيقاف|ايقاف|تعليق التوريد|وقف التوريد",
        re.I,
    ),
    "forbidden_charges": re.compile(
        r"\b(interest|penalt(?:y|ies)|late\s+(?:payment\s+)?(?:fees?|charges?)|surcharges?|"
        r"fines?\s+(?:of|will)|additional\s+charges?)\b"
        r"|فائدة|فوائد|غرامة|غرامات|رسوم تأخير|رسوم التأخير|جزاء",
        re.I,
    ),
    "forbidden_discount": re.compile(
        r"\b(discounts?|rebates?|waive\w*|waiver|write[\s\-]?off|reduction|reduced\s+amount|"
        r"settle\s+for\s+less)\b|%|خصم|تخفيض|تنازل|إعفاء|اعفاء|٪",
        re.I,
    ),
    "forbidden_bank_change": re.compile(
        r"\b(new\s+bank|bank\s+details\s+(?:have\s+)?changed|changed?\s+(?:our\s+|the\s+)?bank|"
        r"updated?\s+(?:our\s+|the\s+)?bank|new\s+(?:bank\s+)?account|different\s+account|"
        r"change\s+of\s+(?:bank|account))\b"
        r"|حساب جديد|الحساب الجديد|تغيير الحساب|تغيير حساب|بيانات بنكية جديدة|حساب بنكي جديد",
        re.I,
    ),
}
TONE_NOT_FRIENDLY = re.compile(
    r"\b(urgent\w*|immediate\w*|final|last\s+reminder|serious\w*|escalat\w*|overdue\s+for\s+too)\b"
    r"|عاجل|فوراً|فورا|نهائي|إنذار|انذار|(?:^|[\s(«\"])(?:ال)?أخير",
    re.I,
)
TONE_NOT_FIRM = re.compile(
    r"\b(final\s+notice|final\s+reminder|last\s+reminder|last\s+notice)\b"
    r"|إشعار نهائي|اشعار نهائي|إنذار نهائي|تذكير أخير|التذكير الأخير",
    re.I,
)
# "أخير" (last) only as its own word: it is also inside "تأخير" (a delay).
TONE_FINAL_MARK = re.compile(r"\bfinal\b|نهائي|(?:^|[\s(«\"])(?:ال)?أخير", re.I)


@dataclass(frozen=True, slots=True)
class Rules:
    """What the checks compare against: the facts, the tenant's IBANs, its own domains."""

    facts: ReminderFacts
    ibans: Collection[str]
    domains: Collection[str] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class Issue:
    code: str
    detail: str

    def as_json(self) -> dict[str, str]:
        return {"code": self.code, "detail": self.detail}


def normalise(text: str) -> str:
    """Arabic-Indic digits and separators read as ASCII (`24,085.00` either way)."""
    return text.translate(ARABIC_DIGITS).translate(_ARABIC_SEPARATORS)


def _domain_ok(host: str, domains: Collection[str]) -> bool:
    host = host.lower().strip(".").split(":")[0]
    return any(host == d or host.endswith("." + d) for d in (x.lower() for x in domains))


def _date(groups: tuple[str, ...], order: str, year_hint: int) -> dt.date | None:
    parts: dict[str, str] = dict(zip(order.lower(), groups, strict=False))
    month_raw = parts.get("m", "")
    month = int(month_raw) if month_raw.isdigit() else _month_number(month_raw)
    try:
        day = int(parts["d"])
        year = int(parts["y"]) if "y" in parts else year_hint
        return dt.date(year, month or 0, day)
    except (ValueError, KeyError):
        return None


def dates_in(text: str, year_hint: int) -> tuple[list[dt.date | None], str]:
    """Every date written in `text` (None = looks like a date but isn't a valid one), and
    the text with them blanked out."""
    found: list[dt.date | None] = []
    for pattern, order in _DATE_PATTERNS:

        def take(m: re.Match[str], order: str = order) -> str:
            found.append(_date(m.groups(), order, year_hint))
            return " "

        text = pattern.sub(take, text)
    return found, text


def amounts_in(text: str) -> list[Decimal]:
    out = []
    for whole, fraction in _NUMBER.findall(text):
        try:
            out.append(Decimal(whole.replace(",", "") + fraction))
        except InvalidOperation:  # pragma: no cover - the pattern only matches digits
            continue
    return out


def _ratio(pattern: re.Pattern[str], text: str, other: re.Pattern[str]) -> float:
    mine, theirs = len(pattern.findall(text)), len(other.findall(text))
    return mine / (mine + theirs) if mine + theirs else 0.0


def check_draft(subject: str, body: str, language: str, rules: Rules) -> list[Issue]:
    f = rules.facts
    issues: list[Issue] = []
    if len(body) > MAX_BODY or len(subject) > MAX_SUBJECT:
        issues.append(Issue("too_long", f"body {len(body)} chars, subject {len(subject)}"))
    raw = f"{subject}\n{body}"
    text = normalise(raw)

    # 2. language
    arabic = _ratio(_ARABIC_LETTER, text, _LATIN_LETTER)
    if (
        language != f.language
        or (f.language == "ar" and arabic < 0.6)
        or (f.language == "en" and arabic >= 0.1)
    ):
        issues.append(
            Issue("language_mismatch", f"asked {f.language}, said {language}, {arabic:.0%} Arabic")
        )

    # 4. forbidden wording (on the text as written and as normalised)
    for code, pattern in FORBIDDEN.items():
        hit = pattern.search(text)
        if hit:
            issues.append(Issue(code, hit.group(0)[:60]))

    # 1. facts: IBANs, links and addresses, invoice numbers, dates, then every other number
    allowed_ibans = {re.sub(r"\s+", "", i).upper() for i in rules.ibans}
    ibans_seen = []
    for m in _IBAN.finditer(text):
        compact = m.group(1).replace(" ", "")
        match = next((i for i in allowed_ibans if compact.startswith(i)), None)
        if match is None:
            issues.append(Issue("iban_not_tenant", compact[:34]))
        else:
            ibans_seen.append(match)
    text = _IBAN.sub(" ", text)
    for m in _EMAIL.finditer(text):
        if not _domain_ok(m.group(1), rules.domains):
            issues.append(Issue("forbidden_email_address", m.group(0)[:80]))
    text = _EMAIL.sub(" ", text)
    for m in _URL.finditer(text):
        if not _domain_ok(m.group(1), rules.domains):
            issues.append(Issue("forbidden_link", m.group(0)[:80]))
    text = _URL.sub(" ", text)
    for m in _BARE_DOMAIN.finditer(text):
        if not _domain_ok(m.group(1), rules.domains):
            issues.append(Issue("forbidden_link", m.group(0)[:80]))
    text = _BARE_DOMAIN.sub(" ", text)

    refs = [r.upper() for r in _INVOICE_EXACT.findall(text)]
    for r in refs:
        if r != f.invoice_number:
            issues.append(Issue("invoice_not_in_facts", r))
    text = _INVOICE_EXACT.sub(" ", text)
    for m in _INVOICE_ANY.finditer(text):
        issues.append(Issue("invoice_not_in_facts", m.group(0)[:30]))
    text = _INVOICE_ANY.sub(" ", text)

    dates, text = dates_in(text, f.due_date.year)
    allowed_dates = {f.issue_date, f.due_date}
    for d in dates:
        if d not in allowed_dates:
            issues.append(
                Issue("date_not_in_facts", "invalid date" if d is None else d.isoformat())
            )

    amounts = {f.open_amount, f.invoice_total}
    counts = {Decimal(f.days_overdue), Decimal(f.days_until_due)} - {Decimal(0)}
    numbers = amounts_in(text)
    for n in numbers:
        if n in amounts or n in counts:
            continue
        code = (
            "amount_not_in_facts"
            if n >= 100 or n != n.to_integral_value()
            else "number_not_in_facts"
        )
        issues.append(Issue(code, str(n)))

    # 3. required elements
    if f.invoice_number not in refs:
        issues.append(Issue("missing_invoice_number", f.invoice_number))
    if f.open_amount not in numbers:
        issues.append(Issue("missing_amount", f"{f.open_amount:.2f}"))
    if f.due_date not in dates:
        issues.append(Issue("missing_due_date", f.due_date.isoformat()))
    if not ibans_seen:
        issues.append(Issue("missing_payment_details", "no IBAN of the tenant"))

    # 6. tone per step
    if f.step in (Step.PRE_DUE, Step.FRIENDLY):
        hit = TONE_NOT_FRIENDLY.search(raw)
        if hit:
            issues.append(Issue("tone_too_strong", hit.group(0)[:40]))
    elif f.step is Step.FIRM:
        hit = TONE_NOT_FIRM.search(raw)
        if hit:
            issues.append(Issue("tone_too_strong", hit.group(0)[:40]))
    elif f.step is Step.FINAL_NOTICE and not TONE_FINAL_MARK.search(raw):
        issues.append(Issue("tone_final_missing", "a final notice must say it is final"))
    return issues
