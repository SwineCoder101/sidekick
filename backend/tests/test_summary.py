from datetime import date

import pytest

from app.models import CallSession
from app.summary import (
    parse_window,
    spoken_confirmation,
    spoken_reference,
    spoken_slot,
    spoken_time,
    summary_sentence,
)
from tests.fakes import uk

SATURDAY = date(2026, 11, 28)


@pytest.mark.parametrize(
    ("text", "start", "end", "weekdays", "part"),
    [
        (None, date(2026, 11, 28), date(2026, 12, 5), None, None),
        ("as soon as possible", date(2026, 11, 28), date(2026, 12, 5), None, None),
        ("whenever really", date(2026, 11, 28), date(2026, 12, 5), None, None),
        ("Tuesday", date(2026, 12, 1), date(2026, 12, 1), {1}, None),
        ("Tuesday or Wednesday morning", date(2026, 12, 1), date(2026, 12, 2), {1, 2}, "morning"),
        ("Friday or Monday afternoon", date(2026, 11, 30), date(2026, 12, 4), {0, 4}, "afternoon"),
        ("thurs", date(2026, 12, 3), date(2026, 12, 3), {3}, None),
        ("next week", date(2026, 11, 30), date(2026, 12, 6), None, None),
        ("Wednesday next week", date(2026, 12, 2), date(2026, 12, 2), {2}, None),
        ("this week", date(2026, 11, 28), date(2026, 11, 29), None, None),
        ("tomorrow morning", date(2026, 11, 29), date(2026, 11, 29), None, "morning"),
        ("any morning", date(2026, 11, 28), date(2026, 12, 5), None, "morning"),
        ("morning or afternoon", date(2026, 11, 28), date(2026, 12, 5), None, None),
        ("Saturday", date(2026, 11, 28), date(2026, 11, 28), {5}, None),
    ],
)
def test_parse_window(text, start, end, weekdays, part) -> None:
    window = parse_window(text, SATURDAY)
    assert (window.start, window.end) == (start, end)
    assert window.weekdays == (frozenset(weekdays) if weekdays else None)
    assert window.part == part


def test_window_contains_checks_day_weekday_and_part() -> None:
    window = parse_window("Friday or Monday morning", SATURDAY)
    assert window.contains(uk(2026, 11, 30, 9, 0))  # Monday morning
    assert not window.contains(uk(2026, 11, 30, 14, 0))  # Monday afternoon
    assert not window.contains(uk(2026, 12, 1, 9, 0))  # Tuesday
    assert window.contains(uk(2026, 12, 4, 11, 30))  # Friday morning
    assert not window.contains(uk(2026, 12, 7, 9, 0))  # next Monday, out of range


@pytest.mark.parametrize(
    ("hour", "minute", "words"),
    [
        (10, 30, "half past ten in the morning"),
        (9, 0, "nine o'clock in the morning"),
        (12, 0, "midday"),
        (14, 15, "quarter past two in the afternoon"),
        (11, 45, "quarter to twelve in the afternoon"),
        (16, 20, "4:20 in the afternoon"),
        (18, 30, "half past six in the evening"),
    ],
)
def test_spoken_time(hour: int, minute: int, words: str) -> None:
    assert spoken_time(uk(2026, 12, 1, hour, minute)) == words


def test_spoken_slot_uses_uk_time_and_ordinals() -> None:
    assert spoken_slot(uk(2026, 12, 1, 10, 30)) == (
        "Tuesday the 1st of December at half past ten in the morning"
    )
    assert spoken_slot(uk(2026, 12, 2, 9, 0)).startswith("Wednesday the 2nd of December")
    assert spoken_slot(uk(2026, 12, 3, 9, 0)).startswith("Thursday the 3rd")
    assert spoken_slot(uk(2026, 12, 11, 9, 0)).startswith("Friday the 11th")
    assert spoken_slot(uk(2026, 12, 22, 9, 0)).startswith("Tuesday the 22nd")
    # British Summer Time: 09:30 UTC is 10:30 in London in June.
    from datetime import UTC, datetime

    assert "half past ten" in spoken_slot(datetime(2026, 6, 2, 9, 30, tzinfo=UTC))


def test_spoken_reference() -> None:
    assert spoken_reference("MC-48213") == "M C, 4 8 2 1 3"
    assert spoken_reference("ab12") == "A B 1 2"


def test_spoken_confirmation() -> None:
    text = spoken_confirmation("Harbourside Example Clinic", uk(2026, 12, 1, 10, 30), "MC-48213")
    assert text == (
        "You are booked at Harbourside Example Clinic on Tuesday the 1st of December at half "
        "past ten in the morning. Your reference is M C, 4 8 2 1 3."
    )


def test_summary_sentence() -> None:
    assert summary_sentence(CallSession()) == "I have nothing noted yet."
    session = CallSession(
        problem="My knee has been hurting for a week.",
        preferred_window="Tuesday or Wednesday morning",
        visit_type="in_person",
        max_travel_miles=3,
        max_price_gbp=80,
        notes_for_doctor="It clicks when I walk",
    )
    assert summary_sentence(session) == (
        "So far: My knee has been hurting for a week, Tuesday or Wednesday morning, in person, "
        "within 3 miles, up to 80 pounds."
    )
    assert "within 1 mile," in summary_sentence(CallSession(max_travel_miles=1, max_price_gbp=50))
