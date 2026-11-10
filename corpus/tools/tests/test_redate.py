from collections import Counter
from datetime import date

from redate import Shift, infer_year, shift_mt940, shift_text, snap_to_weeks

OLD_TODAY = date(2026, 4, 28)  # a Tuesday
SHIFT = Shift(days=196, old_today=OLD_TODAY)  # 28 weeks -> Tue 10 Nov 2026


def test_snap_to_weeks_keeps_weekday() -> None:
    assert snap_to_weeks(OLD_TODAY, date(2026, 11, 10)) == 196
    assert snap_to_weeks(OLD_TODAY, date(2026, 11, 9)) == 196  # snapped to the nearest week
    assert SHIFT.move(OLD_TODAY).weekday() == OLD_TODAY.weekday()


def test_iso_dates() -> None:
    assert shift_text('"due_date": "2026-04-25"', SHIFT) == '"due_date": "2026-11-07"'


def test_iso_timestamps() -> None:
    # Regression (BUILD_LOG #005): "T" after the day is a word character, so a plain \b
    # rule skipped every e-mail timestamp.
    assert shift_text('"date": "2026-04-07T11:00:00+04:00"', SHIFT) == (
        '"date": "2026-10-20T11:00:00+04:00"'
    )


def test_day_month_year_keeps_style() -> None:
    assert shift_text("Value Date: 28 April 2026", SHIFT) == "Value Date: 10 November 2026"
    assert shift_text("on 14 Sep 2025", SHIFT) == "on 29 Mar 2026"
    assert shift_text("the 1st Mar 2026", SHIFT) == "the 13th Sep 2026"


def test_whole_date_is_shifted_once_not_twice() -> None:
    # "14 Sep 2025" contains "Sep 2025"; only the full date may be shifted.
    counts: Counter[str] = Counter()
    shift_text("14 Sep 2025", SHIFT, counts)
    assert counts == Counter({"day month year": 1})


def test_month_year_and_uppercase() -> None:
    assert shift_text("D-004 (Nov 2025)", SHIFT) == "D-004 (May 2026)"
    # A month without a day is treated as the 15th: mid-April + 196 days = late October.
    assert shift_text("MONTHLY MAINTENANCE FEE APR 2026", SHIFT) == (
        "MONTHLY MAINTENANCE FEE OCT 2026"
    )


def test_day_month_without_year_uses_nearest_year() -> None:
    assert infer_year(28, 11, OLD_TODAY) == date(2025, 11, 28)
    assert infer_year(14, 4, OLD_TODAY) == date(2026, 4, 14)
    assert shift_text("we paid on 14 April", SHIFT) == "we paid on 27 October"


def test_quarter() -> None:
    assert shift_text("Q1 2026 promo", SHIFT) == "Q3 2026 promo"


def test_bank_reference_with_embedded_date() -> None:
    assert shift_text("SWIFT Reference: ENBD2604280047", SHIFT) == (
        "SWIFT Reference: ENBD2611100047"
    )


def test_invoice_numbers_are_not_dates() -> None:
    text = "INV-2026-0045 and MSA-TECHMART-2024"
    assert shift_text(text, SHIFT) == text


def test_mt940_statement() -> None:
    before = (
        ":20:STMT26042200001\n"
        ":60F:C260422AED1234567,89\n"
        ":61:260422260422C42387,00NTRFNONREF//2604220001\n"
        ":86:TT TRF - TechMart Electronics - INV-2026-0008\n"
        ":61:2604220422D250,00MSCMISREF//2604220008\n"
        ":62F:C260422AED1521630,89\n"
    )
    after = (
        ":20:STMT26110400001\n"
        ":60F:C261104AED1234567,89\n"
        ":61:261104261104C42387,00NTRFNONREF//2611040001\n"
        ":86:TT TRF - TechMart Electronics - INV-2026-0008\n"
        ":61:2611041104D250,00MSCMISREF//2611040008\n"
        ":62F:C261104AED1521630,89\n"
    )
    assert shift_mt940(before, SHIFT) == after


def test_shift_by_zero_changes_nothing() -> None:
    text = "28 April 2026, 2026-04-25, Q1 2026, ENBD2604280047"
    assert shift_text(text, Shift(days=0, old_today=OLD_TODAY)) == text


def test_uae_bank_csv_dates_are_day_first() -> None:
    assert shift_text("27/10/2026,Payment", SHIFT) == "11/05/2027,Payment"


def test_month_day_without_year() -> None:
    # Regression (BUILD_LOG #006): "April 20" in the dunning key phrases was never shifted.
    assert shift_text('"key_phrases_required": ["April 20"]', SHIFT) == (
        '"key_phrases_required": ["November 2"]'
    )
    assert shift_text("Sep 2025 and May 5", SHIFT) == "Mar 2026 and November 17"
