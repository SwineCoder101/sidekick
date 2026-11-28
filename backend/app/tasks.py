"""Prompts and result parsing for the H agent tasks."""

import json
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from app.models import Availability, BookingResult

UK = ZoneInfo("Europe/London")

AVAILABILITY_MAX_STEPS = 40
BOOKING_MAX_STEPS = 50

VISIT_TYPE_WORDS = {"in_person": "in person", "phone": "phone", "video": "video"}

AVAILABILITY_TEMPLATE = """\
You are checking appointment availability on a private GP clinic's website for a patient's \
assistant.

Clinic: {clinic_name}
Start page: {clinic_url}

Goal: find the next available standard GP consultation slots between {window_start} and \
{window_end}, and the price of that consultation. The patient prefers {visit_type} \
appointments.

Steps:
1. If a cookie banner appears, choose the option that rejects non-essential cookies.
2. Find the online booking page for a standard GP appointment.
3. Open the calendar and read the earliest available slots in the date range, up to five for \
each appointment type the clinic offers. Some clinics offer both in-person and phone \
appointments; if so, read both and set each slot's type ("in_person" or "phone").
4. Read the consultation price and whether payment is taken online in advance or at the visit. \
If phone appointments have a different price, put that price on each phone slot (price_gbp).
5. Read the clinic's address and phone number from the site.

Rules:
- Read only. Do not select a slot, do not enter any personal details, do not submit any form.
- Do not create an account or log in. If booking requires a login before slots are visible, \
stop and say so in notes.
- Stay on this clinic's website and its booking provider.
- If there are no slots in the range, return an empty slots list.
- Times are UK local time. Return them as ISO 8601 with the UK offset.
- Set booking_url to the address of the page where a slot is chosen.
- If the clinic says when a phone appointment is not suitable, copy its words into notes. Do \
not add advice of your own.
"""

BOOKING_TEMPLATE = """\
You are booking a GP appointment on a clinic's website on behalf of a patient who has given \
explicit permission.

Booking page: {booking_url}
Appointment: {slot_start_human} ({slot_start_iso}), {visit_type}

Patient details to enter:
- First name: {first_name}
- Last name: {last_name}
- Date of birth: {date_of_birth}
- Phone: {phone}
- Email: {email}
- Reason for visit: {reason}

Steps:
1. If a cookie banner appears, choose the option that rejects non-essential cookies.
2. Choose the appointment type above (in person or phone) if the site asks, then select the \
appointment at exactly the date and time above. If it is no longer available, stop and return \
outcome "slot_gone". Do not pick a different time or type.
3. Fill in the patient details exactly as given.
4. Submit the booking.
5. Read the confirmation page and return the booking reference and the confirmed date and time.

Rules:
- Never enter payment or card details. If a payment page appears, stop and return outcome \
"needs_payment".
- Do not create an account beyond what the booking form itself requires.
- Tick boxes the form requires before it will book, such as agreeing to the clinic's terms or \
cancellation policy, or consenting to the clinic storing details for this appointment. Never \
tick marketing or newsletter boxes.
- If the form shows an error you cannot fix with the details given, return outcome "form_error" \
with the error text in detail.
- Only report outcome "booked" if you can see a confirmation page with a reference.
"""


class TaskParseError(ValueError):
    """The agent's answer did not match the expected shape."""


def human_datetime(value: datetime) -> str:
    """Format a datetime the way a clinic site would show it, in UK time."""
    local = value.astimezone(UK) if value.tzinfo else value.replace(tzinfo=UK)
    return f"{local:%A} {local.day} {local:%B %Y} at {local:%H:%M}"


def build_availability_task(
    *,
    clinic_name: str,
    clinic_url: str,
    window_start: date,
    window_end: date,
    visit_type: str = "in_person",
) -> str:
    return AVAILABILITY_TEMPLATE.format(
        clinic_name=clinic_name,
        clinic_url=clinic_url,
        window_start=f"{window_start:%A} {window_start.day} {window_start:%B %Y}",
        window_end=f"{window_end:%A} {window_end.day} {window_end:%B %Y}",
        visit_type=VISIT_TYPE_WORDS.get(visit_type, visit_type),
    )


def build_booking_task(
    *,
    booking_url: str,
    slot_start: datetime,
    visit_type: str,
    first_name: str,
    last_name: str,
    date_of_birth: date,
    phone: str,
    email: str,
    reason: str,
) -> str:
    local = slot_start.astimezone(UK) if slot_start.tzinfo else slot_start.replace(tzinfo=UK)
    return BOOKING_TEMPLATE.format(
        booking_url=booking_url,
        slot_start_human=human_datetime(local),
        slot_start_iso=local.isoformat(),
        visit_type=VISIT_TYPE_WORDS.get(visit_type, visit_type),
        first_name=first_name,
        last_name=last_name,
        date_of_birth=f"{date_of_birth:%d/%m/%Y} ({date_of_birth.day} {date_of_birth:%B %Y})",
        phone=phone,
        email=email,
        reason=reason,
    )


def _as_dict(answer: Any) -> dict[str, Any]:
    if isinstance(answer, dict):
        return answer
    if isinstance(answer, str):
        try:
            loaded = json.loads(answer)
        except json.JSONDecodeError as exc:
            raise TaskParseError("answer is not JSON") from exc
        if isinstance(loaded, dict):
            return loaded
    raise TaskParseError("answer is not a JSON object")


def parse_availability(
    answer: Any,
    *,
    window_start: date,
    window_end: date,
    now: datetime | None = None,
) -> Availability:
    """Validate an availability answer and keep only future slots inside the window."""
    try:
        result = Availability.model_validate(_as_dict(answer))
    except ValidationError as exc:
        raise TaskParseError(str(exc)) from exc

    now = now or datetime.now(UK)
    kept = []
    for slot in result.slots:
        start = slot.start if slot.start.tzinfo else slot.start.replace(tzinfo=UK)
        local_day = start.astimezone(UK).date()
        if start > now and window_start <= local_day <= window_end:
            kept.append(slot.model_copy(update={"start": start}))
    kept.sort(key=lambda s: s.start)
    return result.model_copy(update={"slots": kept})


def parse_booking(answer: Any) -> BookingResult:
    """Validate a booking answer. A 'booked' outcome without a reference is not a booking."""
    try:
        result = BookingResult.model_validate(_as_dict(answer))
    except ValidationError as exc:
        raise TaskParseError(str(exc)) from exc

    if result.outcome == "booked" and not (result.reference or "").strip():
        return result.model_copy(
            update={"outcome": "form_error", "detail": "No booking reference was returned."}
        )
    return result
