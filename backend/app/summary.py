"""Words the voice agent says, built in the backend so the voice model never formats dates.

Also the small parser that turns the caller's preferred days and times into a search window
(implementation spec section 8.3).
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from app.models import CallSession

UK = ZoneInfo("Europe/London")

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WEEKDAY_SHORT = {name[:3]: i for i, name in enumerate(WEEKDAYS)} | {"tues": 1, "thurs": 3}
_NUMBER_WORDS = (
    "twelve",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
)
_VISIT_WORDS = {"in_person": "in person", "phone": "by phone", "video": "by video"}

DEFAULT_WINDOW_DAYS = 7


@dataclass(frozen=True)
class Window:
    """Dates to search, optionally limited to some weekdays and a part of the day."""

    start: date
    end: date
    weekdays: frozenset[int] | None = None
    part: Literal["morning", "afternoon"] | None = None

    def contains(self, moment: datetime) -> bool:
        local = (moment if moment.tzinfo else moment.replace(tzinfo=UK)).astimezone(UK)
        day = local.date()
        if not self.start <= day <= self.end:
            return False
        if self.weekdays is not None and day.weekday() not in self.weekdays:
            return False
        if self.part == "morning" and local.hour >= 12:
            return False
        if self.part == "afternoon" and local.hour < 12:
            return False
        return True


def _words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("'", "")).split()


def parse_window(text: str | None, today: date) -> Window:
    """Turn "Tuesday or Wednesday morning", "next week", "as soon as possible" into a Window.

    Anything it cannot read means the next seven days.
    """
    default = Window(today, today + timedelta(days=DEFAULT_WINDOW_DAYS))
    if not text:
        return default
    words = _words(text)
    padded = f" {' '.join(words)} "

    part: Literal["morning", "afternoon"] | None = None
    if "morning" in words and "afternoon" not in words:
        part = "morning"
    elif "afternoon" in words and "morning" not in words:
        part = "afternoon"

    days = sorted(
        {WEEKDAYS.index(w) for w in words if w in WEEKDAYS}
        | {_WEEKDAY_SHORT[w] for w in words if w in _WEEKDAY_SHORT}
    )
    next_monday = today + timedelta(days=7 - today.weekday())

    if " next week " in padded:
        if days:
            dates = [next_monday + timedelta(days=d) for d in days]
            return Window(min(dates), max(dates), frozenset(days), part)
        return Window(next_monday, next_monday + timedelta(days=6), None, part)
    if days:
        dates = [today + timedelta(days=(d - today.weekday()) % 7) for d in days]
        return Window(min(dates), max(dates), frozenset(days), part)
    if "tomorrow" in words:
        tomorrow = today + timedelta(days=1)
        return Window(tomorrow, tomorrow, None, part)
    if "today" in words:
        return Window(today, today, None, part)
    if " this week " in padded:
        return Window(today, today + timedelta(days=6 - today.weekday()), None, part)
    return Window(default.start, default.end, None, part)


def session_window(session: CallSession) -> Window:
    """The search window for a session, read relative to the day the call started."""
    return parse_window(session.preferred_window, session.started_at.astimezone(UK).date())


def _ordinal(n: int) -> str:
    if 11 <= n % 100 <= 13:
        return f"{n}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _part_of_day(hour: int) -> str:
    if hour < 12:
        return "in the morning"
    if hour < 18:
        return "in the afternoon"
    return "in the evening"


def spoken_time(moment: datetime) -> str:
    """10:30 -> "half past ten in the morning", 14:00 -> "two o'clock in the afternoon"."""
    local = moment.astimezone(UK)
    hour, minute = local.hour, local.minute
    if minute == 0 and hour == 12:
        return "midday"
    if minute == 0:
        core, ref = f"{_NUMBER_WORDS[hour % 12]} o'clock", hour
    elif minute == 15:
        core, ref = f"quarter past {_NUMBER_WORDS[hour % 12]}", hour
    elif minute == 30:
        core, ref = f"half past {_NUMBER_WORDS[hour % 12]}", hour
    elif minute == 45:
        core, ref = f"quarter to {_NUMBER_WORDS[(hour + 1) % 12]}", hour + 1
    else:
        core, ref = f"{hour % 12 or 12}:{minute:02d}", hour
    return f"{core} {_part_of_day(ref)}"


def spoken_slot(moment: datetime) -> str:
    """ "Tuesday the 1st of December at half past ten in the morning"."""
    local = moment.astimezone(UK)
    return f"{local:%A} the {_ordinal(local.day)} of {local:%B} at {spoken_time(local)}"


def spoken_reference(reference: str) -> str:
    """ "MC-48213" -> "M C, 4 8 2 1 3", so each character is read out separately."""
    groups = re.findall(r"[A-Za-z0-9]+", reference)
    return ", ".join(" ".join(group.upper()) for group in groups)


def _pounds(value: float) -> str:
    return f"{value:g} pounds"


def summary_sentence(session: CallSession) -> str:
    """One spoken sentence of what Sidekick has so far. Notes for the doctor are left out."""
    parts: list[str] = []
    if session.problem:
        parts.append(session.problem.rstrip(" ."))
    if session.preferred_window:
        parts.append(session.preferred_window.rstrip(" ."))
    if session.visit_type:
        parts.append(_VISIT_WORDS[session.visit_type])
    if session.max_travel_miles is not None:
        miles = session.max_travel_miles
        parts.append(f"within {miles} mile" + ("" if miles == 1 else "s"))
    if session.max_price_gbp is not None:
        parts.append(f"up to {_pounds(session.max_price_gbp)}")
    if not parts:
        return "I have nothing noted yet."
    return "So far: " + ", ".join(parts) + "."


def spoken_confirmation(clinic_name: str, slot_start: datetime, reference: str) -> str:
    return (
        f"You are booked at {clinic_name} on {spoken_slot(slot_start)}. "
        f"Your reference is {spoken_reference(reference)}."
    )
