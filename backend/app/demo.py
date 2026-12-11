"""The demo surface, ported from the prototype: phone page, dashboard and their small API.

  /phone              browser "phone" that talks to the ElevenLabs agent (WebRTC)
  /dashboard          big-screen view of the call, polled once a second
  /api/config         agent ID for the phone page
  /api/call/start     a new call: stops the previous one, starts a fresh session
  /api/transcript     live transcript lines from the phone page, checked server-side for
                      emergencies and "stop", and used for the spoken-yes lock
  /api/state          everything the dashboard shows, for the current call
  /api/reset, /api/flags   rehearsal controls

Everything here exists only in demo mode and returns 404 otherwise. These routes are public
(the phone page and dashboard are plain pages), so they never expose anything but the demo
call, and they cannot cause a booking: bookings only happen through the guarded tools.
"""

from datetime import datetime
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import JsonValue

from app.clinics import CLINICS, ClinicDirectory
from app.models import AgentRun, CallSession, Event, EventKind, SessionState
from app.safety import find_emergency, is_stop, is_yes
from app.seed import demo_profile
from app.services import Services, ServicesDep
from app.state import GuardError
from app.summary import summary_sentence

UK = ZoneInfo("Europe/London")
STATIC = Path(__file__).resolve().parent.parent / "static"

router = APIRouter()

Body = dict[str, JsonValue]


# ---------------------------------------------------------------------------
# The current demo call
# ---------------------------------------------------------------------------


async def current_session(services: Services) -> CallSession | None:
    if services.current_session_id is None:
        return None
    return await services.repo.get_session(services.current_session_id)


async def begin_demo_session(services: Services) -> CallSession:
    """Start a call for the demo profile (the browser phone has no caller number)."""
    session = await services.machine.begin(
        caller_number=demo_profile(services.settings).phone_e164, demo=True
    )
    services.current_session_id = session.id
    return session


async def stop_session(
    services: Services, session_id: UUID, *, emergency: str | None = None
) -> None:
    """Stop a call: cancel or flag the session, stop its agents, alert on an emergency."""
    session = await services.repo.get_session(session_id)
    if session is None:
        return
    if not session.is_terminal:
        try:
            if emergency is not None:
                await services.machine.emergency(session_id, emergency)
            else:
                await services.machine.cancel(session_id)
        except GuardError:
            pass
    services.orchestrator.spawn(session_id, services.orchestrator.cancel_all(session_id))
    if emergency is not None:
        services.orchestrator.spawn(session_id, services.messenger.emergency(session_id))


def _require_demo(services: Services) -> None:
    if not services.settings.demo_mode:
        raise HTTPException(404)


async def _json(request: Request) -> dict[str, JsonValue]:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


NO_STORE = {"Cache-Control": "no-store"}


def _page(name: str) -> FileResponse:
    """A demo page. no-store so browsers never show a copy from before the last deploy."""
    return FileResponse(STATIC / name, headers=NO_STORE)


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def index(services: ServicesDep) -> str:
    _require_demo(services)
    mode = "simulated agents" if services.agents_simulated else "H agents"
    clinics = "".join(
        f'<li><a href="/clinics/{slug}">{c.name}</a></li>' for slug, c in CLINICS.items()
    )
    agent = "set" if services.settings.elevenlabs_agent_id else "NOT SET (add ELEVENLABS_AGENT_ID)"
    return (
        '<!doctype html><html lang="en-GB"><head><meta charset="utf-8"><title>Sidekick</title>'
        '</head><body style="font-family:sans-serif;max-width:640px;margin:40px auto">'
        f"<h1>Sidekick</h1><p>Mode: <b>{mode}</b> · ElevenLabs agent: <b>{agent}</b><br>"
        f"Public URL: <code>{services.settings.base_url}</code></p>"
        '<ul><li><a href="/chat">Chat or call</a> (also at <a href="/phone">/phone</a>)</li>'
        '<li><a href="/dashboard">Dashboard</a></li>'
        '<li><a href="/mail">Demo mailbox</a></li>'
        f"{clinics}</ul></body></html>"
    )


@router.get("/phone", include_in_schema=False)
@router.get("/chat", include_in_schema=False)
async def phone(services: ServicesDep) -> FileResponse:
    """The caller's screen: speak, type, or both. /chat is the same page."""
    _require_demo(services)
    return _page("phone.html")


@router.get("/dashboard", include_in_schema=False)
async def dashboard(services: ServicesDep) -> FileResponse:
    _require_demo(services)
    return _page("dashboard.html")


# ---------------------------------------------------------------------------
# Phone page API
# ---------------------------------------------------------------------------


@router.get("/api/config")
async def config(services: ServicesDep) -> Body:
    _require_demo(services)
    return {
        "agent_id": services.settings.elevenlabs_agent_id or "",
        "caller_name": demo_profile(services.settings).first_name,
        "fake_agents": services.agents_simulated,
    }


@router.post("/api/call/start")
async def call_start(services: ServicesDep) -> Body:
    _require_demo(services)
    previous = await current_session(services)
    if previous is not None and not previous.is_terminal:
        await stop_session(services, previous.id)
    session = await begin_demo_session(services)
    return {"ok": True, "session_id": str(session.id)}


@router.post("/api/transcript")
async def transcript(request: Request, services: ServicesDep) -> Body:
    """One line of the live conversation, forwarded by the phone page."""
    _require_demo(services)
    body = await _json(request)
    text = str(body.get("message") or "").strip()
    session = await current_session(services)
    if not text or session is None:
        return {"ok": True}
    role = "user" if (body.get("source") or body.get("role")) == "user" else "agent"
    await services.repo.add_event(session.id, EventKind.transcript, {"role": role, "text": text})
    if role == "user" and not session.is_terminal:
        phrase = find_emergency(text)
        if phrase:
            await stop_session(services, session.id, emergency=phrase)
        elif is_stop(text) and session.state != SessionState.done:
            await stop_session(services, session.id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Demo mailbox: every email Sidekick sends, for the audience and for testing
# ---------------------------------------------------------------------------


@router.get("/mail", include_in_schema=False)
async def mail_page(services: ServicesDep) -> FileResponse:
    _require_demo(services)
    return _page("mail.html")


@router.get("/api/mail")
async def mail(services: ServicesDep) -> Body:
    _require_demo(services)
    return {
        "emails": [
            {
                "to": m.to,
                "subject": m.subject,
                "text": m.text,
                "status": m.status,
                "purpose": m.purpose,
                "at": m.at.strftime("%H:%M:%S"),
            }
            for m in reversed(services.messenger.mailbox.items)
        ]
    }


# ---------------------------------------------------------------------------
# Rehearsal controls
# ---------------------------------------------------------------------------


@router.post("/api/reset")
async def reset(services: ServicesDep) -> Body:
    _require_demo(services)
    session = await current_session(services)
    if session is not None and not session.is_terminal:
        await stop_session(services, session.id)
    services.current_session_id = None
    services.clinics.reset()
    services.messenger.mailbox.clear()
    return {"ok": True}


@router.post("/api/flags")
async def flags(request: Request, services: ServicesDep) -> Body:
    _require_demo(services)
    body = await _json(request)
    if "fail_next_booking" in body:
        services.clinics.fail_next_booking = bool(body["fail_next_booking"])
    return {"fail_next_booking": services.clinics.fail_next_booking}


# ---------------------------------------------------------------------------
# Dashboard state
# ---------------------------------------------------------------------------


def _t(moment: datetime) -> str:
    return moment.astimezone(UK).strftime("%H:%M:%S")


def _clinic_name(url: str | None) -> str:
    slug = ClinicDirectory.slug_for(url or "")
    if slug:
        return CLINICS[slug].name
    return url or "clinic"


def latest(events: list[Event], kind: EventKind) -> Event | None:
    return next((e for e in reversed(events) if e.kind == kind), None)


def yes_heard_after(events: list[Event], event_id: int) -> bool:
    """A clear spoken yes from the caller after the given event (the read-back)."""
    return any(
        e.kind == EventKind.transcript
        and e.id > event_id
        and e.payload.get("role") == "user"
        and is_yes(str(e.payload.get("text") or ""))
        for e in events
    )


def _agent(run: AgentRun, session: CallSession) -> dict[str, JsonValue]:
    status = "cancelled" if run.status == "interrupted" else run.status
    kind = "book" if run.task == "book_slot" else "search"
    result: JsonValue = None
    if run.result and kind == "search":
        result = {"slots": run.result.get("slots", []), "price_gbp": run.result.get("price_gbp")}
    elif run.result and kind == "book":
        result = {
            "success": run.result.get("outcome") == "booked" and run.error_code is None,
            "reference": run.result.get("reference"),
            "message": run.result.get("detail") or run.result.get("outcome"),
        }
    task = "Read available slots and price"
    if kind == "book":
        task = "Fill in the booking form"
    error = None
    if status == "failed":
        error = run.error_code or "failed"
    return {
        "id": str(run.id),
        "kind": kind,
        "clinic_name": _clinic_name(run.target_url),
        "task": task,
        "status": status,
        "steps": run.steps or 0,
        "view_url": run.agent_view_url,
        "result": result,
        "error": error,
        "started": run.started_at.timestamp(),
        "finished": run.finished_at.timestamp() if run.finished_at else None,
        "call_id": str(session.id),
    }


def _event_text(event: Event) -> str | None:
    p = event.payload
    match event.kind:
        case EventKind.state_changed:
            return f"State {p.get('from') or 'start'} → {p.get('to')} ({p.get('transition')})"
        case EventKind.search_started:
            return f"Search started: {p.get('clinics')} clinics, {p.get('start')} to {p.get('end')}"
        case EventKind.agent_started:
            return f"Agent started: {p.get('task')} on {_clinic_name(str(p.get('target_url')))}"
        case EventKind.agent_finished:
            extra = (
                f" ({p.get('error_code') or p.get('reason')})"
                if (p.get("error_code") or p.get("reason"))
                else ""
            )
            return f"Agent finished: {p.get('task')} {p.get('status')}{extra}"
        case EventKind.option_added:
            return f"Option found: {p.get('clinic_name')}, {p.get('slots')} slots"
        case EventKind.summary_updated:
            return f"Answer saved: {p.get('field')}"
        case EventKind.confirmation_prepared:
            return "Read-back prepared, waiting for a spoken yes"
        case EventKind.booking_confirmed:
            return f"Booking confirmed: {p.get('reference')}"
        case EventKind.message_sent:
            return f"Email to {p.get('to')}: {p.get('status')}"
        case EventKind.emergency:
            return f"EMERGENCY: {p.get('phrase')}"
        case EventKind.consent_recorded:
            return "Consent recorded"
        case EventKind.triage_decided:
            return f"Decision tree: {p.get('outcome')} ({p.get('matched_rule')})"
        case EventKind.travel_recorded:
            return "Needs help getting there (taxi)" if p.get("needs_taxi") else "Can travel alone"
        case EventKind.wrap_up:
            return f"Wrap-up written: {p.get('outcome')}"
        case _:
            return None


@router.get("/api/state")
async def state(services: ServicesDep) -> Body:
    _require_demo(services)
    base: Body = {
        "mode": "fake" if services.agents_simulated else "h",
        "flags": {"fail_next_booking": services.clinics.fail_next_booking},
        "bookings": [b.model_dump() for b in list(services.clinics.bookings.values())[-10:]],
        "profile_name": demo_profile(services.settings).first_name,
    }
    session = await current_session(services)
    if session is None:
        return base | {
            "call_id": None,
            "transcript": [],
            "request": {},
            "summary": "",
            "agents": {},
            "options": [],
            "confirmation": None,
            "booking": None,
            "alerts": [],
            "stopped": False,
            "emails": [],
            "events": [{"t": "", "text": n} for n in services.clinics.notices[-20:]],
            "state": None,
            "triage": None,
        }

    events = await services.repo.list_events(session.id)
    runs = await services.repo.list_runs(session.id)

    presented = latest(events, EventKind.options_presented)
    options: list[JsonValue] = list(presented.payload.get("options", [])) if presented else []  # type: ignore[arg-type]

    confirmation: JsonValue = None
    conf = latest(events, EventKind.confirmation_prepared)
    if conf is not None and session.state == SessionState.presenting:
        after_conf = [e for e in events if e.id > conf.id]
        failed_since = any(e.payload.get("transition") == "booking_failed" for e in after_conf)
        if not failed_since:
            confirmation = {
                "id": conf.payload.get("confirmation_id"),
                "option": {
                    "number": conf.payload.get("number"),
                    "say": conf.payload.get("read_back"),
                },
                "yes_heard": yes_heard_after(events, conf.id),
            }

    booking: JsonValue = None
    if session.confirmed_payload and session.state in (
        SessionState.booking,
        SessionState.done,
        SessionState.presenting,
    ):
        cp = session.confirmed_payload
        chosen = next(
            (
                o
                for o in options
                if isinstance(o, dict) and o.get("option_id") == cp.get("option_id")
            ),
            None,
        )
        option = chosen or {"number": None, "clinic_name": cp.get("clinic_name")}
        record = await services.repo.get_booking_for_session(session.id)
        failure = next(
            (e for e in reversed(events) if e.payload.get("transition") == "booking_failed"),
            None,
        )
        if session.state == SessionState.done and record is not None:
            booking = {
                "status": "success",
                "option": option,
                "reference": record.reference,
                "message": "Booked",
            }
        elif session.state == SessionState.booking:
            booking = {"status": "booking", "option": option, "reference": None, "message": ""}
        elif failure is not None:
            message = (
                failure.payload.get("detail")
                or failure.payload.get("outcome")
                or failure.payload.get("error_code")
            )
            booking = {
                "status": "failed",
                "option": option,
                "reference": None,
                "message": message or "not booked",
            }

    alerts = [
        {"t": _t(e.created_at), "text": f"Emergency: {e.payload.get('phrase')}"}
        for e in events
        if e.kind == EventKind.emergency
    ]
    log = [{"t": _t(e.created_at), "text": text} for e in events if (text := _event_text(e))]
    log += [{"t": "", "text": n} for n in services.clinics.notices[-10:]]

    return base | {
        "call_id": str(session.id),
        "state": session.state.value,
        "triage": {
            "outcome": session.triage_outcome,
            "matched_rule": session.triage_rule,
            "reason": session.triage_reason,
            "needs_taxi": session.needs_taxi,
        }
        if session.triage_outcome
        else None,
        "transcript": [
            {"who": e.payload.get("role"), "text": e.payload.get("text"), "t": _t(e.created_at)}
            for e in events
            if e.kind == EventKind.transcript
        ],
        "request": {"problem": session.problem},
        "summary": summary_sentence(session) if session.problem else "",
        "agents": {str(r.id): _agent(r, session) for r in runs},
        "options": options,
        "confirmation": confirmation,
        "booking": booking,
        "alerts": alerts,
        "stopped": session.state == SessionState.cancelled,
        "emails": [
            {
                "t": _t(e.created_at),
                "to": e.payload.get("to"),
                "subject": e.payload.get("subject"),
                "status": e.payload.get("status"),
            }
            for e in events
            if e.kind == EventKind.message_sent
        ],
        "events": log[-60:],
    }
