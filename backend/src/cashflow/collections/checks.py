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
   final notice may say "final", and it must. Since `collection_reminder@v2` (phase 4.2's
   finding) a final notice must also **name the next step**: a member of our team will
   contact the customer (`tone_next_step_missing`; ADR-028's +45-day call).

These are deliberately strict: a false alarm costs nothing (the template is correct and
reviewed), a missed one could put a wrong amount or a threat in a customer's inbox.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from cashflow.collections.cadence import Step
from cashflow.collections.facts import ReminderFacts
from cashflow.invoices.numbering import DEFAULT_PATTERN, tenant_shape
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
_INVOICE_ANY = re.compile(r"(?<![A-Z0-9])INV[\s\-‐]?\d[\d\-]*", re.I)  # noqa: RUF001


@lru_cache(maxsize=64)
def _invoice_exact(pattern: str) -> re.Pattern[str]:
    """The tenant's invoice format (P2-17), not inside a longer run of letters or digits."""
    return re.compile(rf"(?<![A-Z0-9])(?:{pattern})(?!\d)", re.I)


@lru_cache(maxsize=64)
def _invoice_any(pattern: str) -> re.Pattern[str]:
    """Anything that looks like a broken invoice number of the tenant: its prefix, then a
    digit (`INV 2026 77`). The default's own rule for the default (and for a format with no
    `PREFIX sep YEAR sep SERIAL` shape)."""
    shape = tenant_shape(pattern)
    if pattern == DEFAULT_PATTERN or shape is None:
        return _INVOICE_ANY
    return re.compile(rf"(?<![A-Z0-9]){shape.prefix}[\s\-‐/.]?\d[\d\-/.]*", re.I)  # noqa: RUF001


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
# Step 3 must name the next step (phase 4.2 finding, `collection_reminder@v2`): a person from
# our side will contact the customer (ADR-028: after the final notice, a person calls). The
# subject is *us* ("we", "our team", "a member of our team", "someone from our team", "a
# colleague") and the verb is in the future ("will contact / call / reach out / be in
# touch"). The customer's own "contact us" never counts: it names no next step of ours.
_EN_WHO = (
    r"(?:we|our\s+(?:\w+\s+){0,3}(?:team|colleagues?|department|representative)|"
    r"(?:a\s+|one\s+|someone\s+)?(?:member|one|someone|colleague|representative|person)"
    r"\s+(?:of|from|in)\s+(?:our|the)\s+(?:\w+\s+){0,3}(?:team|department)|"
    r"someone|a\s+colleague|a\s+person|one\s+of\s+us)"
)
_EN_ACT = (
    r"(?:contact|call|phone|telephone|ring|reach\s+out|get\s+in\s+touch|be\s+in\s+touch|"
    r"be\s+in\s+contact|follow\s+up|speak|talk)"
)
# Arabic: the future prefix "سـ" on our verb (we / he will contact or call), optionally after
# "و" / "ف": سنتواصل، سيتواصل، سيتصل، فسيقوم أحد أعضاء فريقنا بالتواصل. The customer's
# "تواصلوا معنا" / "التواصل معنا" has no future prefix and never matches.
TONE_NEXT_STEP = re.compile(
    rf"\b{_EN_WHO}\s+(?:will|shall|\u2019ll|'ll)\s+(?:\w+\s+){{0,2}}{_EN_ACT}\b"
    rf"|\bwe(?:\u2019|')ll\s+(?:\w+\s+){{0,2}}{_EN_ACT}\b"
    r"|(?<![؀-ۿ])[فو]?س[ينت](?:تواصل|تصل|قوم(?:\s+\S+){0,6}?\s+ب(?:ال)?(?:تواصل|اتصال))"
    r"|(?<![؀-ۿ])[فو]?سيتم\s+(?:ال)?(?:تواصل|اتصال)",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Rules:
    """What the checks compare against: the facts, the tenant's IBANs, its own domains.

    `final_next_step`: a final notice must name the next step (a person from our team will
    contact the customer). On by default; `False` only to replay text written under
    `collection_reminder@v1`'s rules (the frozen 4.1 / 4.2 v1 recordings), never in
    production."""

    facts: ReminderFacts
    ibans: Collection[str]
    domains: Collection[str] = field(default_factory=tuple)
    final_next_step: bool = True
    invoice_pattern: str = DEFAULT_PATTERN  # the tenant's invoice number format (P2-17)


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

    exact, broken = _invoice_exact(rules.invoice_pattern), _invoice_any(rules.invoice_pattern)
    refs = [m.group(0).upper() for m in exact.finditer(text)]
    for r in refs:
        if r != f.invoice_number:
            issues.append(Issue("invoice_not_in_facts", r))
    text = exact.sub(" ", text)
    for m in broken.finditer(text):
        issues.append(Issue("invoice_not_in_facts", m.group(0)[:30]))
    text = broken.sub(" ", text)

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
    elif f.step is Step.FINAL_NOTICE:
        if not TONE_FINAL_MARK.search(raw):
            issues.append(Issue("tone_final_missing", "a final notice must say it is final"))
        if rules.final_next_step and not TONE_NEXT_STEP.search(raw):
            issues.append(
                Issue(
                    "tone_next_step_missing",
                    "a final notice must say a member of our team will contact them",
                )
            )
    return issues


# ------------------------------------------------------------------ a person's edit
# Demo 4 finding 4 (2 Dec 2026): a person's edit of a draft passes the same checks before
# anyone may approve it. In the walkthrough an accidental edit doubled a sentence and the
# second approver didn't notice; nothing checked the edited text at all.
MAX_REPLY_SUBJECT = 300  # outbound_messages' own limits
REPEAT_WORDS = 6  # a run of 6 words twice is a paste gone wrong; "Thank you. Thank you." isn't
_WORD = re.compile(r"\w+", re.UNICODE)


def _shingles(words: list[str]) -> list[tuple[str, ...]]:
    return [tuple(words[i : i + REPEAT_WORDS]) for i in range(len(words) - REPEAT_WORDS + 1)]


def repeated_text(original: str, edited: str) -> list[Issue]:
    """A run of words the edit repeats more often than the drafted text did (the walkthrough:
    "…please contact us to help resolve it. please contact us to help resolve it."). Words
    are compared lower-case without punctuation; one issue per repeated stretch."""
    before = _shingles([w.lower() for w in _WORD.findall(original)])
    words = [w.lower() for w in _WORD.findall(edited)]
    after = _shingles(words)
    counts_before: dict[tuple[str, ...], int] = {}
    for sh in before:
        counts_before[sh] = counts_before.get(sh, 0) + 1
    counts_after: dict[tuple[str, ...], int] = {}
    for sh in after:
        counts_after[sh] = counts_after.get(sh, 0) + 1
    flagged = [counts_after[sh] > max(1, counts_before.get(sh, 0)) for sh in after]
    issues: list[Issue] = []
    seen: set[str] = set()
    i = 0
    while i < len(after):
        if not flagged[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(after) and flagged[j + 1]:
            j += 1
        phrase = " ".join(words[i : j + REPEAT_WORDS])
        if phrase not in seen and not any(phrase in s for s in seen):
            seen.add(phrase)
            issues.append(Issue("repeated_text", phrase[:60]))
        i = j + 1
    return issues


@dataclass(frozen=True, slots=True)
class ReplyRules:
    """For a dispute's reply (a reviewed template, no reminder facts): the facts are the ones
    the drafted text already holds, plus the tenant's own IBANs and domains."""

    ibans: Collection[str]
    year: int  # for a date written without one ("16 October"): the draft's year
    domains: Collection[str] = field(default_factory=tuple)
    invoice_pattern: str = DEFAULT_PATTERN  # the tenant's invoice number format (P2-17)


def _reply_issues(
    subject: str, body: str, original: tuple[str, str], rules: ReplyRules
) -> list[Issue]:
    """Check 1 (facts exact: every invoice number, date and number is one the drafted text
    holds), 4 (forbidden wording, foreign links, addresses and IBANs) and 5 (length: at most
    twice the draft or 1,200 characters, whichever is more)."""
    issues: list[Issue] = []
    o_subject, o_body = original
    if len(body) > max(MAX_BODY, 2 * len(o_body)) or len(subject) > MAX_REPLY_SUBJECT:
        issues.append(Issue("too_long", f"body {len(body)} chars, subject {len(subject)}"))
    o_text = normalise(f"{o_subject}\n{o_body}")
    o_text = _IBAN.sub(" ", o_text)
    exact, broken = _invoice_exact(rules.invoice_pattern), _invoice_any(rules.invoice_pattern)
    allowed_refs = {m.group(0).upper() for m in exact.finditer(o_text)}
    o_text = broken.sub(" ", exact.sub(" ", o_text))
    year = rules.year
    o_dates, o_text = dates_in(o_text, year)
    allowed_numbers = set(amounts_in(o_text))

    text = normalise(f"{subject}\n{body}")
    for code, pattern in FORBIDDEN.items():
        hit = pattern.search(text)
        if hit:
            issues.append(Issue(code, hit.group(0)[:60]))
    allowed_ibans = {re.sub(r"\s+", "", i).upper() for i in rules.ibans}
    for m in _IBAN.finditer(text):
        compact = m.group(1).replace(" ", "")
        if not any(compact.startswith(i) for i in allowed_ibans):
            issues.append(Issue("iban_not_tenant", compact[:34]))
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
    for r in (m.group(0) for m in exact.finditer(text)):
        if r.upper() not in allowed_refs:
            issues.append(Issue("invoice_not_in_facts", r.upper()))
    text = exact.sub(" ", text)
    for m in broken.finditer(text):
        issues.append(Issue("invoice_not_in_facts", m.group(0)[:30]))
    text = broken.sub(" ", text)
    dates, text = dates_in(text, year)
    for d in dates:
        if d is None or d not in o_dates:
            issues.append(
                Issue("date_not_in_facts", "invalid date" if d is None else d.isoformat())
            )
    for n in amounts_in(text):
        if n not in allowed_numbers:
            code = (
                "amount_not_in_facts"
                if n >= 100 or n != n.to_integral_value()
                else "number_not_in_facts"
            )
            issues.append(Issue(code, str(n)))
    return issues


def check_edit(
    original: tuple[str, str],
    edited: tuple[str, str],
    *,
    reminder: tuple[str, Rules] | None = None,
    reply: ReplyRules | None = None,
) -> list[Issue]:
    """The issues a person's edit **introduced**: the same checks run on the drafted text and
    on the edited one, and only what is new counts (the drafted text already passed them, or
    is the reviewed template; a fact that drifted since, like one more day overdue, is not
    the editor's doing). Plus `repeated_text`. `reminder` = (language, the reminder's rules)
    for a collection reminder: the full 4.1 checker; `reply` for a dispute's reply."""
    if reminder is not None:
        language, rules = reminder

        def run(subject: str, body: str) -> list[Issue]:
            return check_draft(subject, body, language, rules)

    elif reply is not None:
        reply_rules = reply

        def run(subject: str, body: str) -> list[Issue]:
            return _reply_issues(subject, body, original, reply_rules)

    else:  # pragma: no cover - the caller always passes one
        raise ValueError("check_edit needs reminder or reply rules")
    before = {(i.code, i.detail) for i in run(*original)}
    issues = [i for i in run(*edited) if (i.code, i.detail) not in before]
    return issues + repeated_text(original[1], edited[1])
