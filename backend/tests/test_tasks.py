from datetime import date, datetime

import pytest

from app.models import Availability, BookingResult, answer_schema
from app.tasks import (
    UK,
    TaskParseError,
    build_availability_task,
    build_booking_task,
    parse_availability,
    parse_booking,
)

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UK)
WINDOW = {"window_start": date(2026, 11, 30), "window_end": date(2026, 12, 4)}


def availability_answer(slots: list[dict]) -> dict:
    return {
        "clinic_name": "Harbourside Example Clinic",
        "address": "1 Example Quay, London",
        "phone": "020 7946 0000",
        "booking_url": "https://clinic.example/book.html",
        "price_gbp": 79,
        "payment": "at_visit",
        "slots": slots,
    }


def test_schemas_are_self_contained() -> None:
    for model in (Availability, BookingResult):
        text = str(answer_schema(model))
        assert "$ref" not in text
        assert "$defs" not in text


def test_availability_prompt_carries_inputs_and_rules() -> None:
    task = build_availability_task(
        clinic_name="Harbourside Example Clinic",
        clinic_url="https://clinic.example",
        **WINDOW,
    )
    assert "Harbourside Example Clinic" in task
    assert "https://clinic.example" in task
    assert "Monday 30 November 2026" in task
    assert "Read only" in task
    assert "do not submit any form" in task


def test_booking_prompt_carries_inputs_and_rules() -> None:
    task = build_booking_task(
        booking_url="https://clinic.example/book.html",
        slot_start=datetime(2026, 12, 1, 10, 30, tzinfo=UK),
        visit_type="in_person",
        first_name="Margaret",
        last_name="Example",
        date_of_birth=date(1948, 3, 14),
        phone="07700 900123",
        email="margaret@example.com",
        reason="Knee pain",
    )
    assert "Tuesday 1 December 2026 at 10:30" in task
    assert "14 March 1948" in task
    assert "Never enter payment or card details" in task
    assert "Do not pick a different time" in task


def test_parse_availability_keeps_future_slots_in_window_sorted() -> None:
    answer = availability_answer(
        [
            {"start": "2026-12-02T09:00:00+00:00", "type": "in_person"},
            {"start": "2026-12-01T10:30:00", "type": "in_person"},
            {"start": "2026-12-09T10:30:00+00:00", "type": "in_person"},
            {"start": "2026-11-27T10:30:00+00:00", "type": "in_person"},
        ]
    )
    result = parse_availability(answer, now=NOW, **WINDOW)
    assert [s.start.day for s in result.slots] == [1, 2]
    assert all(s.start.tzinfo is not None for s in result.slots)


def test_parse_availability_accepts_json_string() -> None:
    import json

    result = parse_availability(json.dumps(availability_answer([])), now=NOW, **WINDOW)
    assert result.slots == []


@pytest.mark.parametrize("bad", ["not json", 42, {"clinic_name": "x"}, None])
def test_parse_availability_rejects_bad_answers(bad: object) -> None:
    with pytest.raises(TaskParseError):
        parse_availability(bad, now=NOW, **WINDOW)


def test_parse_booking_booked() -> None:
    result = parse_booking(
        {"outcome": "booked", "reference": "MC-48213", "confirmed_start": "2026-12-01T10:30:00Z"}
    )
    assert result.outcome == "booked"
    assert result.reference == "MC-48213"


@pytest.mark.parametrize("reference", [None, "", "   "])
def test_parse_booking_without_reference_is_not_a_booking(reference: str | None) -> None:
    result = parse_booking({"outcome": "booked", "reference": reference})
    assert result.outcome == "form_error"


def test_parse_booking_rejects_unknown_outcome() -> None:
    with pytest.raises(TaskParseError):
        parse_booking({"outcome": "probably_fine"})
