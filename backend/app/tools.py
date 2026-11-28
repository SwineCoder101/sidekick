"""Webhook tools called by the ElevenLabs voice agent (implementation spec section 8).

Every route needs X-Sidekick-Secret and always answers 200 with a JSON body containing "ok".
A guard failure becomes {"ok": false, "reason": ...} so the agent can recover in speech.
Handlers never wait for an H session: agent work runs in the background.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, JsonValue, ValidationError

from app.models import EventKind, SessionState, SummaryField
from app.services import Services, ServicesDep, require_secret
from app.state import GuardError, GuardReason
from app.summary import spoken_confirmation, summary_sentence

log = logging.getLogger(__name__)

router = APIRouter(prefix="/tools", dependencies=[Depends(require_secret)])

EMERGENCY_SAY = "This sounds urgent. Please hang up and call 999 now."
OPEN_SESSION_LOOKBACK = timedelta(hours=1)

Body = dict[str, JsonValue]


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


class SessionRequest(BaseModel):
    session_id: str | None = None


class StartSearchRequest(SessionRequest):
    problem_in_her_words: str = ""


class UpdateSummaryRequest(SessionRequest):
    field: SummaryField | Literal["consent"]
    value: str = ""


class ConfirmBookingRequest(SessionRequest):
    option_id: UUID
    slot_start: datetime
    price_spoken: float


class FlagEmergencyRequest(SessionRequest):
    phrase: str = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _Rejected(Exception):
    def __init__(self, body: Body) -> None:
        self.body = body


async def _parse[M: SessionRequest](request: Request, model: type[M]) -> M:
    try:
        raw = await request.json()
    except ValueError as exc:
        raise _Rejected(
            {"ok": False, "reason": "bad_request", "detail": "body is not JSON"}
        ) from exc
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        raise _Rejected(
            {"ok": False, "reason": "bad_request", "detail": f"check {', '.join(fields)}"}
        ) from exc


async def _resolve_session(services: Services, raw: str | None) -> UUID:
    """The session for a tool call. A missing or malformed ID falls back to the single open
    session of the last hour (implementation spec section 8.11)."""
    if raw:
        try:
            session_id = UUID(raw.strip())
        except ValueError:
            session_id = None
        if session_id is not None and await services.repo.get_session(session_id) is not None:
            return session_id
    current = services.current_session_id
    if current is not None:
        session = await services.repo.get_session(current)
        if session is not None and not session.is_terminal:
            return current
    since = services.clock() - OPEN_SESSION_LOOKBACK
    open_sessions = await services.repo.list_open_sessions(since=since)
    if len(open_sessions) == 1:
        log.warning("tool call without a usable session_id: using the only open session")
        return open_sessions[0].id
    raise GuardError(GuardReason.unknown_session)


def _guard_body(error: GuardError) -> Body:
    body: Body = {"ok": False, "reason": error.reason.value}
    if error.reason == GuardReason.emergency:
        body["say"] = EMERGENCY_SAY
    return body


async def _handle[M: SessionRequest](
    request: Request,
    services: Services,
    model: type[M],
    action: Callable[[M, UUID], Awaitable[Body]],
) -> Body:
    try:
        payload = await _parse(request, model)
        session_id = await _resolve_session(services, payload.session_id)
        try:
            return await action(payload, session_id)
        except GuardError as error:
            if error.reason == GuardReason.emergency:
                services.orchestrator.spawn(
                    session_id, services.orchestrator.cancel_all(session_id)
                )
            return _guard_body(error)
    except _Rejected as rejected:
        return rejected.body
    except GuardError as error:
        return _guard_body(error)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("/start_clinic_search")
async def start_clinic_search(request: Request, services: ServicesDep) -> Body:
    async def action(body: StartSearchRequest, session_id: UUID) -> Body:
        await services.machine.start_clinic_search(session_id, body.problem_in_her_words)
        started = await services.orchestrator.start_search(session_id)
        return {"ok": True, "started": True, "clinics_being_checked": started}

    return await _handle(request, services, StartSearchRequest, action)


@router.post("/update_summary")
async def update_summary(request: Request, services: ServicesDep) -> Body:
    async def action(body: UpdateSummaryRequest, session_id: UUID) -> Body:
        if body.field == "consent":
            if body.value.strip().lower() not in ("yes", "y", "true"):
                return {"ok": False, "reason": "consent_not_given"}
            await services.machine.record_consent(session_id)
            session = await services.repo.get_session(session_id)
            assert session is not None
            return {"ok": True, "summary": summary_sentence(session), "research": False}

        update = await services.machine.update_summary(session_id, body.field, body.value)
        if update.research:
            await services.orchestrator.restart_search(session_id)
        return {
            "ok": True,
            "summary": summary_sentence(update.session),
            "research": update.research,
        }

    return await _handle(request, services, UpdateSummaryRequest, action)


@router.post("/get_clinic_results")
async def get_clinic_results(request: Request, services: ServicesDep) -> Body:
    async def action(body: SessionRequest, session_id: UUID) -> Body:
        view = await services.orchestrator.results(session_id)
        if view.status == "pending":
            return {"ok": True, "status": "pending", "checked": view.checked, "total": view.total}
        if view.status == "none":
            return {"ok": True, "status": "none"}
        return {
            "ok": True,
            "status": "ready",
            "options": [o.model_dump(mode="json") for o in view.options],
        }

    return await _handle(request, services, SessionRequest, action)


@router.post("/request_callback")
async def request_callback(request: Request, services: ServicesDep) -> Body:
    async def action(body: SessionRequest, session_id: UUID) -> Body:
        await services.machine.await_callback(session_id)
        # Results may already be in: ring back straight away in that case.
        services.orchestrator.spawn(session_id, services.orchestrator.refresh(session_id))
        return {"ok": True, "scheduled": True}

    return await _handle(request, services, SessionRequest, action)


@router.post("/confirm_booking")
async def confirm_booking(request: Request, services: ServicesDep) -> Body:
    async def action(body: ConfirmBookingRequest, session_id: UUID) -> Body:
        await services.machine.confirm_booking(
            session_id,
            option_id=body.option_id,
            slot_start=body.slot_start,
            price_spoken=body.price_spoken,
        )
        await services.orchestrator.start_booking(session_id)
        return {"ok": True, "accepted": True}

    return await _handle(request, services, ConfirmBookingRequest, action)


@router.post("/get_booking_status")
async def get_booking_status(request: Request, services: ServicesDep) -> Body:
    async def action(body: SessionRequest, session_id: UUID) -> Body:
        session = await services.repo.get_session(session_id)
        assert session is not None
        if session.state == SessionState.booking:
            return {"ok": True, "status": "pending"}
        if session.state == SessionState.done:
            booking = await services.repo.get_booking_for_session(session_id)
            option = await services.repo.get_option(booking.option_id) if booking else None
            if booking is None or option is None:
                return {"ok": False, "reason": "wrong_state"}
            return {
                "ok": True,
                "status": "booked",
                "reference": booking.reference,
                "spoken_confirmation": spoken_confirmation(
                    option.clinic_name, booking.slot_start, booking.reference
                ),
            }
        failure = await _last_booking_failure(services, session_id)
        if session.state == SessionState.presenting and failure is not None:
            option = (
                await services.repo.get_option(session.chosen_option_id)
                if session.chosen_option_id
                else None
            )
            return {
                "ok": True,
                "status": "failed",
                "reason": failure,
                "clinic_phone": option.phone if option else "",
            }
        return {"ok": False, "reason": "wrong_state"}

    return await _handle(request, services, SessionRequest, action)


async def _last_booking_failure(services: Services, session_id: UUID) -> str | None:
    """The reason of the latest booking_failed transition, if it came after the latest confirm."""
    reason: str | None = None
    for event in await services.repo.list_events(session_id):
        if event.kind != EventKind.state_changed:
            continue
        transition = event.payload.get("transition")
        if transition == "confirm":
            reason = None
        elif transition == "booking_failed":
            outcome = event.payload.get("outcome") or event.payload.get("error_code")
            reason = str(outcome) if outcome else "agent_failed"
    return reason


async def _stop(
    services: Services, session_id: UUID, stop: Callable[[], Awaitable[object]]
) -> Body:
    session = await services.repo.get_session(session_id)
    assert session is not None
    if session.state == SessionState.done:
        # Never tell the caller nothing was booked when something was.
        return {"ok": False, "reason": "already_booked"}
    if not session.is_terminal:
        await stop()
    services.orchestrator.spawn(session_id, services.orchestrator.cancel_all(session_id))
    return {"ok": True, "stopped": True}


@router.post("/flag_emergency")
async def flag_emergency(request: Request, services: ServicesDep) -> Body:
    async def action(body: FlagEmergencyRequest, session_id: UUID) -> Body:
        return await _stop(
            services, session_id, lambda: services.machine.emergency(session_id, body.phrase)
        )

    return await _handle(request, services, FlagEmergencyRequest, action)


@router.post("/cancel")
async def cancel(request: Request, services: ServicesDep) -> Body:
    async def action(body: SessionRequest, session_id: UUID) -> Body:
        return await _stop(services, session_id, lambda: services.machine.cancel(session_id))

    return await _handle(request, services, SessionRequest, action)
