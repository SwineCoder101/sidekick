"""The ElevenLabs tools the prototype's agent uses, on top of Sidekick's state machine.

  start_search      -> start_clinic_search (note_request + accept_plan) and the agent fan-out
  update_request    -> update_summary, one field at a time
  get_options       -> the orchestrator's results, read out as numbered options
  prepare_booking   -> records the read-back the caller is about to hear (no state change)
  book              -> confirm_booking (choose + confirm guards), only after a spoken yes
  check_booking     -> booking status
  stop / emergency  -> cancel / emergency, and stop every agent

Every route needs X-Sidekick-Secret and answers 200 with a "status" and an "instruction"
telling the voice agent what to say next. The voice agent never supplies a slot or a price:
the server holds exactly what was read back, and book() refuses unless the caller said yes.
"""

import logging
import re
import uuid
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import JsonValue

from app.clinics import CLINICS
from app.demo import begin_demo_session, current_session, latest, stop_session, yes_heard_after
from app.models import CallSession, EventKind, SessionState, SummaryField
from app.orchestrator import Pick, select_options
from app.safety import is_yes
from app.services import Services, ServicesDep, require_secret
from app.state import GuardError, GuardReason
from app.summary import UK, WEEKDAYS, parse_window, spoken_reference, spoken_slot, summary_sentence
from app.triage import SAY, TAXI_SAY, TriageAnswers, TriageOutcome, age_on, decide
from app.triage_actions import OUTCOME_HOOKS
from app.wrapup import wrap_up_triage

log = logging.getLogger(__name__)

router = APIRouter(prefix="/tools", dependencies=[Depends(require_secret)])

Body = dict[str, JsonValue]
OPEN_SESSION_LOOKBACK = timedelta(hours=1)

EMERGENCY_INSTRUCTION = (
    "Tell her this sounds urgent: hang up and call 999 now, or 111 if it is urgent but not "
    "life-threatening. Say you have let Sarah know. Do not continue the booking."
)
PAYMENT_WORDS = {
    "at_visit": "you pay at the clinic on the day",
    "prepay": "it is paid in advance",
    "unknown": "the clinic will tell you how to pay",
}


async def _json(request: Request) -> dict[str, JsonValue]:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def _session(services: Services, *, create: bool = False) -> CallSession | None:
    session = await current_session(services)
    if session is None:
        since = services.clock() - OPEN_SESSION_LOOKBACK
        open_sessions = await services.repo.list_open_sessions(since=since)
        if len(open_sessions) == 1:
            services.current_session_id = open_sessions[0].id
            session = open_sessions[0]
    if session is None and create:
        session = await begin_demo_session(services)
    return session


def _no_call() -> Body:
    return {
        "status": "no_call",
        "instruction": "Something went wrong on my side. Apologise and ask her to ring again.",
    }


async def _emergency(services: Services, session_id: UUID, phrase: str) -> Body:
    await stop_session(services, session_id, emergency=phrase)
    return {"status": "emergency", "instruction": EMERGENCY_INSTRUCTION}


def _price(value: float | None) -> str:
    return f"{value:g} pounds" if value is not None else "a price the clinic will confirm"


def _time_text(moment: datetime) -> str:
    local = moment.astimezone(UK)
    suffix = "am" if local.hour < 12 else "pm"
    hour = local.hour % 12 or 12
    return f"{hour}{suffix}" if local.minute == 0 else f"{hour}:{local.minute:02d}{suffix}"


def _option_rows(picks: list[Pick]) -> list[dict[str, JsonValue]]:
    rows: list[dict[str, JsonValue]] = []
    for number, pick in enumerate(picks, start=1):
        option, start = pick.option, pick.slot_start
        local = start.astimezone(UK)
        rows.append(
            {
                "number": number,
                "option_id": str(option.id),
                "slot_start": start.isoformat(),
                "clinic_name": option.clinic_name,
                "day_text": f"{local:%A} {local.day} {local:%B}",
                "time_text": _time_text(start),
                "price": option.price_gbp,
                "payment": PAYMENT_WORDS[option.payment],
                "visit_type": option.visit_type,
                "distance_miles": option.distance_miles,
                "phone": option.phone,
                "clinic_note": option.notes,
                "say": f"Option {number}: {option.clinic_name}, {VISIT_WORDS[option.visit_type]}, "
                f"{spoken_slot(start)}, {_price(option.price_gbp)}.",
            }
        )
    return rows


PUBLIC_OPTION_KEYS = (
    "number",
    "clinic_name",
    "day_text",
    "time_text",
    "price",
    "payment",
    "visit_type",
    "distance_miles",
    "clinic_note",
    "say",
)
VISIT_WORDS = {"in_person": "in person", "phone": "by phone", "video": "by video"}


# ---------------------------------------------------------------------------
# start_search
# ---------------------------------------------------------------------------


@router.post("/start_search")
async def start_search(request: Request, services: ServicesDep) -> Body:
    body = await _json(request)
    problem = str(body.get("problem") or "").strip()
    session = await _session(services, create=True)
    assert session is not None
    if session.is_terminal:  # a fresh start after a stop
        session = await begin_demo_session(services)

    if session.state in (SessionState.searching, SessionState.callback_pending):
        return {
            "status": "already_searching",
            "instruction": "A search is already running. Keep asking your questions, then call "
            "get_options.",
        }
    if session.state not in (SessionState.greeting, SessionState.readback):
        return {
            "status": "already_searched",
            "instruction": "The search is done. Call get_options.",
        }

    try:
        await services.machine.start_clinic_search(session.id, problem)
    except GuardError as error:
        if error.reason == GuardReason.emergency:
            return await _emergency(services, session.id, error.detail)
        if error.reason == GuardReason.empty_problem:
            return {
                "status": "error",
                "instruction": "Ask her, in her own words, why she wants to see a doctor.",
            }
        if error.reason == GuardReason.not_registered:
            return {
                "status": "not_registered",
                "instruction": "Say this phone is not set up with Sidekick yet and a family member "
                "can set it up. Do not start a search.",
            }
        if error.reason == GuardReason.not_face_to_face:
            if session.triage_outcome is None:
                return {
                    "status": "not_triaged",
                    "instruction": "Do not search yet. Ask the screening questions in order and "
                    "call triage first.",
                }
            return {
                "status": "not_face_to_face",
                "outcome": session.triage_outcome,
                "instruction": "Do not search: Sidekick only books face-to-face appointments, and "
                "this call was routed elsewhere. Repeat where to go next: "
                + SAY[TriageOutcome(session.triage_outcome)],
            }
        return {"status": "error", "instruction": "Apologise and try again in a moment."}

    started = await services.orchestrator.start_search(session.id)
    return {
        "status": "searching",
        "clinics_being_checked": started,
        "instruction": f"Tell her you are checking {started} clinic websites now. While you "
        "wait, ask your questions one at a time and call update_request after each answer. "
        "Then call get_options.",
    }


# ---------------------------------------------------------------------------
# update_request
# ---------------------------------------------------------------------------


def _days(value: JsonValue) -> list[int]:
    items = value if isinstance(value, list) else re.split(r"[,\s]+", str(value or ""))
    found: list[int] = []
    for item in items:
        word = str(item).strip().lower()
        for index, name in enumerate(WEEKDAYS):
            if (
                word
                and (word == name or (len(word) >= 3 and name.startswith(word)))
                and index not in found
            ):
                found.append(index)
    return sorted(found)


def _window_text(session: CallSession, days: JsonValue, time_of_day: JsonValue) -> str | None:
    """Merge new days and/or time of day with what was said before, as preferred_window text."""
    current = parse_window(session.preferred_window, session.started_at.astimezone(UK).date())
    day_list = _days(days) if days not in (None, "", []) else sorted(current.weekdays or [])
    part = current.part
    if time_of_day not in (None, ""):
        tod = str(time_of_day).strip().lower()
        part = tod if tod in ("morning", "afternoon") else None  # type: ignore[assignment]
    words = " or ".join(WEEKDAYS[d].capitalize() for d in day_list)
    text = f"{words} {part}".strip() if part else words
    if not day_list and part:
        text = f"any {part}"
    return text or None


@router.post("/update_request")
async def update_request(request: Request, services: ServicesDep) -> Body:
    body = await _json(request)
    session = await _session(services)
    if session is None:
        return _no_call()

    updates: list[tuple[SummaryField, str]] = []
    if body.get("preferred_days") not in (None, "", []) or body.get("time_of_day") not in (
        None,
        "",
    ):
        window = _window_text(session, body.get("preferred_days"), body.get("time_of_day"))
        updates.append((SummaryField.preferred_window, window or "as soon as possible"))
    simple = {
        "visit_type": SummaryField.visit_type,
        "max_distance_miles": SummaryField.max_travel_miles,
        "max_price": SummaryField.max_price_gbp,
        "notes": SummaryField.notes_for_doctor,
    }
    for key, field in simple.items():
        value = body.get(key)
        if value not in (None, "", "null"):
            updates.append((field, str(value)))

    research = False
    try:
        for field, value in updates:
            update = await services.machine.update_summary(session.id, field, value)
            research = research or update.research
    except GuardError as error:
        if error.reason == GuardReason.emergency:
            return await _emergency(services, session.id, error.detail)
        if error.reason == GuardReason.invalid_value:
            return {
                "status": "error",
                "instruction": "I could not use that answer. Ask again, and send numbers as "
                "digits.",
            }
        return {"status": "error", "instruction": "Apologise; that could not be saved. Carry on."}
    if research:
        await services.orchestrator.restart_search(session.id)

    session = await services.repo.get_session(session.id)
    assert session is not None
    return {
        "status": "saved",
        "summary": summary_sentence(session),
        "searching_again": research,
        "instruction": "Recap this summary to the caller in one short sentence."
        + (" Say you are looking again with the new days." if research else ""),
    }


# ---------------------------------------------------------------------------
# get_options
# ---------------------------------------------------------------------------


@router.post("/get_options")
async def get_options(request: Request, services: ServicesDep) -> Body:
    session = await _session(services)
    if session is None:
        return _no_call()
    try:
        view = await services.orchestrator.results(session.id)
    except GuardError:
        return {"status": "no_search", "instruction": "Call start_search first."}

    if view.status == "pending":
        return {
            "status": "still_searching",
            "clinics_checked": view.checked,
            "clinics_total": view.total,
            "instruction": "Not ready. Say you are still looking at the clinic websites, or ask "
            "your "
            "next question, then call get_options again in a few seconds. Never stay silent.",
        }

    session = await services.repo.get_session(session.id)
    assert session is not None
    options = await services.repo.list_options(session.id)
    now = services.clock()
    demo = services.settings.demo_mode
    picks = select_options(session, options, demo=demo, now=now)
    relaxed: list[str] = []
    if not picks:
        # Nothing fits. Relax one thing at a time, keeping price and distance:
        # 1. her days and times, same appointment type; 2. the appointment type, same days;
        # 3. both.
        no_days = session.model_copy(update={"preferred_window": None})
        for candidate, what, match_type in (
            (no_days, ["days"], True),
            (session, ["type"], False),
            (no_days, ["days", "type"], False),
        ):
            picks = select_options(
                candidate, options, demo=demo, now=now, match_visit_type=match_type
            )
            if picks:
                relaxed = what
                break
    if not picks:
        phones = "; ".join(f"{c.name} {c.phone}" for c in CLINICS.values())
        return {
            "status": "none_found",
            "instruction": "Say you could not find a free appointment online that fits. Offer to "
            f"change the day, distance or price, or offer the clinic phone numbers: {phones}.",
        }

    rows = _option_rows(picks)
    await services.repo.add_event(
        session.id,
        EventKind.options_presented,
        {"options": rows, "relaxed": relaxed},  # type: ignore[dict-item]
    )
    wanted = VISIT_WORDS.get(session.visit_type or "", "")
    explain = ""
    if relaxed == ["days"]:
        explain = "Nothing matched her days and times, so say these are the earliest times. "
    elif relaxed == ["type"]:
        explain = f"There are no appointments {wanted} that fit, so say these are the other kind. "
    elif relaxed:
        explain = f"Nothing {wanted} matched her days, so say these are the earliest of any kind. "
    return {
        "status": "ready",
        "preferences_relaxed": relaxed,  # type: ignore[dict-item]
        "options": [{k: row[k] for k in PUBLIC_OPTION_KEYS} for row in rows],
        "instruction": explain
        + "Read each option's 'say' sentence, slowly, in order. If an option has a clinic_note, "
        "read it straight after that option, word for word, and add nothing of your own. Then "
        "ask which one she would like.",
    }


# ---------------------------------------------------------------------------
# prepare_booking and book
# ---------------------------------------------------------------------------


@router.post("/prepare_booking")
async def prepare_booking(request: Request, services: ServicesDep) -> Body:
    body = await _json(request)
    session = await _session(services)
    if session is None:
        return _no_call()
    try:
        number = int(str(body.get("option_number")))
    except ValueError:
        return {"status": "error", "instruction": "Ask which option she wants: one, two or three."}
    if session.state != SessionState.presenting:
        return {"status": "error", "instruction": "There is nothing to book yet. Call get_options."}

    events = await services.repo.list_events(session.id)
    presented = latest(events, EventKind.options_presented)
    rows = presented.payload.get("options", []) if presented else []
    row = next((r for r in rows if isinstance(r, dict) and r.get("number") == number), None)  # type: ignore[union-attr]
    if row is None:
        return {
            "status": "error",
            "instruction": "That option does not exist. Read the options again.",
        }

    option = await services.repo.get_option(UUID(str(row["option_id"])))
    if option is None:
        return {"status": "error", "instruction": "That option has gone. Call get_options again."}
    start = datetime.fromisoformat(str(row["slot_start"]))
    kind = "a phone appointment" if option.visit_type == "phone" else "an appointment in person"
    read_back = (
        f"{option.clinic_name}, {kind}, {spoken_slot(start)}. It costs "
        f"{_price(option.price_gbp)}, and {PAYMENT_WORDS[option.payment]}. Shall I book it?"
    )
    confirmation_id = uuid.uuid4().hex[:8]
    await services.repo.add_event(
        session.id,
        EventKind.confirmation_prepared,
        {
            "confirmation_id": confirmation_id,
            "number": number,
            "option_id": str(option.id),
            "slot_start": start.isoformat(),
            "price_gbp": option.price_gbp,
            "read_back": read_back,
        },
    )
    return {
        "status": "awaiting_yes",
        "confirmation_id": confirmation_id,
        "read_back": read_back,
        "instruction": "Read 'read_back' word for word, then wait. Only call book after she "
        "clearly "
        "says yes. If she says no or wants a change, do not book.",
    }


BLOCKED_REASONS = {
    GuardReason.details_mismatch: "Those details have changed. Call get_options and read them "
    "again.",
    GuardReason.stale_option: "Those options are out of date. Call get_options and read them "
    "again.",
    GuardReason.unknown_option: "That option has gone. Call get_options and read them again.",
    GuardReason.host_not_allowed: "That clinic cannot be booked online by Sidekick. Offer its "
    "phone number.",
    GuardReason.prepay_not_supported: "That clinic wants payment in advance, which Sidekick "
    "never takes. "
    "Offer another option or the clinic's phone number.",
}


@router.post("/book")
async def book(request: Request, services: ServicesDep) -> Body:
    body = await _json(request)
    session = await _session(services)
    if session is None:
        return _no_call()
    if session.state == SessionState.cancelled:
        return {
            "status": "blocked",
            "instruction": "She asked to stop. Do not book. Ask what she would like to do.",
        }
    if session.state in (SessionState.booking, SessionState.done):
        return {
            "status": "blocked",
            "instruction": "A booking is already under way. Call check_booking.",
        }

    events = await services.repo.list_events(session.id)
    conf = latest(events, EventKind.confirmation_prepared)
    if conf is None or body.get("confirmation_id") != conf.payload.get("confirmation_id"):
        return {
            "status": "blocked",
            "instruction": "Call prepare_booking first and read the details back.",
        }

    # Code-enforced confirmation. With a live transcript, a spoken yes must have been heard after
    # the read-back was prepared. Without one (dashboard tests), the caller's words must be a yes.
    has_transcript = any(
        e.kind == EventKind.transcript and e.payload.get("role") == "user" for e in events
    )
    if has_transcript:
        if not yes_heard_after(events, conf.id):
            return {
                "status": "blocked",
                "instruction": "I have not heard a clear yes. Ask: 'Shall I book it? Please say "
                "yes or no.'",
            }
    elif not is_yes(str(body.get("caller_said") or "")):
        return {
            "status": "blocked",
            "instruction": "Put the caller's exact words in caller_said. Only book after a "
            "clear yes.",
        }

    price = conf.payload.get("price_gbp")
    try:
        await services.machine.confirm_booking(
            session.id,
            option_id=UUID(str(conf.payload["option_id"])),
            slot_start=datetime.fromisoformat(str(conf.payload["slot_start"])),
            price_spoken=float(price) if isinstance(price, int | float) else -1.0,
        )
    except GuardError as error:
        instruction = BLOCKED_REASONS.get(
            error.reason, "That could not be booked. Call get_options again."
        )
        return {"status": "blocked", "reason": error.reason.value, "instruction": instruction}
    await services.orchestrator.start_booking(session.id)
    return {
        "status": "booking",
        "instruction": "Say you are filling in the clinic's booking form now and it takes a "
        "moment. "
        "Then call check_booking every few seconds. Never say it is booked until check_booking "
        "says success.",
    }


# ---------------------------------------------------------------------------
# check_booking
# ---------------------------------------------------------------------------


@router.post("/check_booking")
async def check_booking(request: Request, services: ServicesDep) -> Body:
    session = await _session(services)
    if session is None:
        return _no_call()
    if session.state == SessionState.booking:
        return {
            "status": "booking",
            "instruction": "Still filling in the form. Say 'nearly there' and check again shortly.",
        }

    if session.state == SessionState.done:
        record = await services.repo.get_booking_for_session(session.id)
        option = await services.repo.get_option(record.option_id) if record else None
        if record is None or option is None:
            return {"status": "no_booking"}
        return {
            "status": "success",
            "reference": record.reference,
            "message": "Booked",
            "instruction": f"Tell her it is booked: {option.clinic_name}, "
            f"{spoken_slot(record.slot_start)}, "
            f"{_price(option.price_gbp)}, and {PAYMENT_WORDS[option.payment]}. Her reference is "
            f"{spoken_reference(record.reference)}. Say an email with the details is on its way "
            "to her and to Sarah. Then ask whether she can get to the appointment on her own, "
            "and call triage with can_travel_alone set to her answer (yes, no or unsure). Then "
            "ask if there is anything else.",
        }

    events = await services.repo.list_events(session.id)
    failure = next(
        (e for e in reversed(events) if e.payload.get("transition") == "booking_failed"), None
    )
    confirmed = next(
        (e for e in reversed(events) if e.payload.get("transition") == "confirm"), None
    )
    if (
        session.state == SessionState.presenting
        and failure
        and confirmed
        and failure.id > confirmed.id
    ):
        reason = str(
            failure.payload.get("detail")
            or failure.payload.get("outcome")
            or "The booking could not be confirmed."
        )
        failed_option = (
            await services.repo.get_option(session.chosen_option_id)
            if session.chosen_option_id
            else None
        )
        phone = failed_option.phone if failed_option else ""
        return {
            "status": "failed",
            "reference": None,
            "message": reason,
            "instruction": "Tell her the booking did not go through: the slot may have just "
            "gone. Nothing "
            "was booked. Call get_options to offer the next option"
            + (f", or offer the clinic's phone number, {phone}." if phone else "."),
        }
    return {"status": "no_booking", "instruction": "Nothing is being booked."}


# ---------------------------------------------------------------------------
# stop and emergency
# ---------------------------------------------------------------------------


@router.post("/stop")
async def stop(request: Request, services: ServicesDep) -> Body:
    session = await _session(services)
    if session is None:
        return {
            "status": "stopped",
            "instruction": "Say you have stopped and nothing has been booked.",
        }
    if session.state == SessionState.done:
        return {
            "status": "already_booked",
            "instruction": "The appointment is already booked. Do not say nothing was booked. "
            "Offer the "
            "clinic's phone number to cancel it.",
        }
    await stop_session(services, session.id)
    return {
        "status": "stopped",
        "instruction": "Say you have stopped and nothing has been booked. Ask what she would "
        "like to do.",
    }


@router.post("/emergency")
async def emergency(request: Request, services: ServicesDep) -> Body:
    body = await _json(request)
    session = await _session(services, create=True)
    assert session is not None
    return await _emergency(
        services, session.id, str(body.get("what") or "unspecified").strip()[:200]
    )


# ---------------------------------------------------------------------------
# triage: the call decision tree (backend logic in app/triage.py)
# ---------------------------------------------------------------------------

ANSWER_WORDS = {
    "yes": "yes",
    "y": "yes",
    "yeah": "yes",
    "true": "yes",
    "no": "no",
    "n": "no",
    "nope": "no",
    "false": "no",
    "unsure": "unsure",
    "not sure": "unsure",
    "dont know": "unsure",
    "maybe": "unsure",
}
SCREENING_KEYS = ("life_threatening", "needs_care_today", "pharmacy_condition", "needs_in_person")


def _answer(value: JsonValue) -> str | None:
    """A screening answer as "yes", "no" or "unsure". Missing stays None (not asked yet).
    Anything unrecognised counts as "unsure", so the tree escalates."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    word = str(value).strip().lower().replace("'", "").replace("’", "")
    return ANSWER_WORDS.get(word, "unsure")


async def _session_for(services: Services, raw: JsonValue) -> CallSession | None:
    if raw:
        try:
            found = await services.repo.get_session(UUID(str(raw)))
        except ValueError:
            found = None
        if found is not None:
            services.current_session_id = found.id
            return found
    return await _session(services, create=True)


@router.post("/triage")
async def triage(request: Request, services: ServicesDep) -> Body:
    """Store the decision tree's outcome and say where to go next. Call before any search.

    Body: session_id (optional), caller_words, and "yes" / "no" / "unsure" for
    life_threatening, needs_care_today, pharmacy_condition, needs_in_person and, after a
    face-to-face booking, can_travel_alone. The backend decides the branch.
    """
    body = await _json(request)
    session = await _session_for(services, body.get("session_id"))
    if session is None:
        return _no_call()
    words = str(body.get("caller_words") or "").strip()

    # Question 5 after a face-to-face booking: record travel only, never re-triage.
    travel = _answer(body.get("can_travel_alone"))
    asked_screening = any(body.get(k) not in (None, "") for k in SCREENING_KEYS)
    if (
        travel is not None
        and not asked_screening
        and not words
        and session.triage_outcome == TriageOutcome.face_to_face
    ):
        needs_taxi = travel != "yes"
        try:
            await services.machine.record_travel(session.id, needs_taxi=needs_taxi)
        except GuardError:
            return {"status": "error", "instruction": "Carry on; that could not be saved."}
        return {
            "status": "travel_saved",
            "needs_taxi": needs_taxi,
            "say": TAXI_SAY if needs_taxi else "Good, I've noted you can get there on your own.",
            "instruction": "Say 'say' word for word. Do not book a taxi.",
        }

    if session.is_terminal:  # a new problem after a stop: a fresh call
        session = await begin_demo_session(services)

    age = None
    if session.profile_id is not None:
        profile = await services.repo.get_profile(session.profile_id)
        if profile is not None:
            age = age_on(profile.date_of_birth, services.clock().astimezone(UK).date())
    answers = TriageAnswers.model_validate(
        {
            "caller_words": words,
            **{k: _answer(body.get(k)) for k in (*SCREENING_KEYS, "can_travel_alone")},
            "age": age,
        }
    )
    decision = decide(answers)

    try:
        await services.machine.record_triage(session.id, decision)
    except GuardError:
        # Past the screening (a search is under way). A red flag still stops everything.
        if decision.outcome == TriageOutcome.emergency_999:
            return await _emergency(services, session.id, decision.matched_rule)
        return {
            "status": "already_triaged",
            "outcome": session.triage_outcome,
            "instruction": "The screening is done. Carry on with the call.",
        }

    result: Body = {
        "status": "decided",
        "outcome": decision.outcome.value,
        "matched_rule": decision.matched_rule,
        "needs_taxi": decision.needs_taxi,
        "say": SAY[decision.outcome],
    }

    if decision.outcome == TriageOutcome.emergency_999:
        await wrap_up_triage(services.repo, services.messenger, session.id, decision.outcome, words)
        emergency = await _emergency(services, session.id, decision.matched_rule)
        return result | {"instruction": emergency["instruction"]}

    if decision.outcome == TriageOutcome.face_to_face:
        return result | {
            "instruction": "Say 'say' word for word. Then read back the plan in two sentences and, "
            "when she agrees, call start_search with her problem in her own words.",
        }

    hook = OUTCOME_HOOKS[decision.outcome]
    await hook(session.id, decision)
    await wrap_up_triage(services.repo, services.messenger, session.id, decision.outcome, words)
    return result | {
        "instruction": "Say 'say' word for word. Do not search or book anything. Say a note of "
        "this call is on its way by email, then ask if there is anything else.",
    }
