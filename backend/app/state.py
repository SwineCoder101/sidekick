"""The call session state machine. Every change to call_sessions.state happens here.

Each transition loads the session, checks its guard, writes the new state and an events row of
kind state_changed, or raises GuardError(reason) and changes nothing. Tool handlers turn a
GuardError into {"ok": false, "reason": ...} so the voice agent can recover in speech.

Transitions for one session are serialised with an in-process lock. The service runs a single
Uvicorn worker (implementation spec section 3), so this is enough. PgRepo should still take a
row lock when it saves.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import JsonValue

from app.models import (
    SEARCH_RELEVANT_FIELDS,
    Booking,
    BookingResult,
    CallSession,
    ClinicOption,
    EventKind,
    Profile,
    RegistrationStatus,
    SessionState,
    SummaryField,
    normalise_phone_e164,
    utcnow,
)
from app.repo import Repo
from app.safety import find_emergency, is_booking_host_allowed
from app.triage import TriageDecision, TriageOutcome

UK = ZoneInfo("Europe/London")
S = SessionState


class GuardReason(StrEnum):
    unknown_session = "unknown_session"
    wrong_state = "wrong_state"
    no_profile = "no_profile"
    empty_problem = "empty_problem"
    emergency = "emergency"
    not_registered = "not_registered"
    invalid_value = "invalid_value"
    not_search_relevant = "not_search_relevant"
    no_options = "no_options"
    has_options = "has_options"
    runs_pending = "runs_pending"
    no_outbound_call = "no_outbound_call"
    unknown_option = "unknown_option"
    stale_option = "stale_option"
    details_mismatch = "details_mismatch"
    host_not_allowed = "host_not_allowed"
    prepay_not_supported = "prepay_not_supported"
    not_booked = "not_booked"
    booking_succeeded = "booking_succeeded"
    not_face_to_face = "not_face_to_face"


class GuardError(Exception):
    """A transition's guard failed. Nothing was written, except where a method says otherwise."""

    def __init__(self, reason: GuardReason, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else str(reason))
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class SummaryUpdate:
    session: CallSession
    changed: bool
    research: bool


Clock = Callable[[], datetime]
ResearchPolicy = Callable[[CallSession, SummaryField], Awaitable[bool]]

_UNKNOWN_ANSWERS = frozenset({"", "any", "anything", "none", "whatever"})
_UNKNOWN_PHRASES = ("dont know", "not sure", "no limit", "no preference", "doesnt matter")
_VISIT_TYPES: dict[str, Literal["in_person", "phone", "video"]] = {
    "in_person": "in_person",
    "in person": "in_person",
    "phone": "phone",
    "telephone": "phone",
    "video": "video",
}


def _as_uk(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UK)


class SessionStateMachine:
    def __init__(
        self,
        repo: Repo,
        *,
        booking_hosts: Iterable[str],
        clock: Clock = utcnow,
        research_policy: ResearchPolicy | None = None,
    ) -> None:
        self._repo = repo
        self._booking_hosts = frozenset(h.strip().lower() for h in booking_hosts if h.strip())
        self._clock = clock
        self._research_policy = research_policy
        self._locks: dict[UUID, asyncio.Lock] = {}

    def set_research_policy(self, policy: "ResearchPolicy | None") -> None:
        """Decide when a changed search-relevant answer starts a new search.

        Without a policy every change re-searches, as implementation spec section 8.3 says.
        """
        self._research_policy = policy

    @property
    def booking_hosts(self) -> frozenset[str]:
        return self._booking_hosts

    # ------------------------------------------------------------------ helpers

    @asynccontextmanager
    async def _locked(self, session_id: UUID) -> AsyncIterator[CallSession]:
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            session = await self._repo.get_session(session_id)
            if session is None:
                raise GuardError(GuardReason.unknown_session, str(session_id))
            yield session

    @staticmethod
    def _require(session: CallSession, *allowed: SessionState) -> None:
        if session.state not in allowed:
            raise GuardError(
                GuardReason.wrong_state,
                f"{session.state} is not one of {', '.join(s.value for s in allowed)}",
            )

    @staticmethod
    def _require_open(session: CallSession) -> None:
        if session.is_terminal:
            raise GuardError(GuardReason.wrong_state, f"{session.state} is terminal")

    async def _move(
        self,
        session: CallSession,
        transition: str,
        to: SessionState,
        **extra: JsonValue,
    ) -> CallSession:
        from_state = session.state
        session.state = to
        saved = await self._repo.update_session(session)
        payload: dict[str, JsonValue] = {
            "transition": transition,
            "from": from_state.value,
            "to": to.value,
            **extra,
        }
        await self._repo.add_event(session.id, EventKind.state_changed, payload)
        return saved

    @staticmethod
    def _require_face_to_face(session: CallSession) -> None:
        """Searching and booking exist only for the decision tree's FACE_TO_FACE outcome."""
        if session.triage_outcome != TriageOutcome.face_to_face:
            raise GuardError(
                GuardReason.not_face_to_face,
                f"triage outcome is {session.triage_outcome or 'not decided'}",
            )

    async def _is_registered(self, session: CallSession) -> bool:
        return await self._registration(session) == "true"

    async def _registration(self, session: CallSession) -> RegistrationStatus:
        if session.profile_id is None:
            return "false"
        profile = await self._repo.get_profile(session.profile_id)
        if profile is None:
            return "false"
        return "true" if profile.consent_given_at is not None else "needs_consent"

    async def _enter_emergency(self, session: CallSession, phrase: str) -> CallSession:
        await self._repo.add_event(session.id, EventKind.emergency, {"phrase": phrase})
        return await self._move(session, "emergency", S.emergency, phrase=phrase)

    async def _research(self, session: CallSession, field: SummaryField) -> CallSession:
        session.search_generation += 1
        session.chosen_option_id = None
        return await self._move(
            session,
            "research",
            S.searching,
            field=field.value,
            generation=session.search_generation,
        )

    async def _current_valid_options(self, session: CallSession) -> list[ClinicOption]:
        options = await self._repo.list_options(session.id)
        return [o for o in options if o.generation == session.search_generation and o.slots]

    @staticmethod
    def _check_option(session: CallSession, option: ClinicOption | None) -> ClinicOption:
        if option is None or option.session_id != session.id:
            raise GuardError(GuardReason.unknown_option)
        if option.generation != session.search_generation:
            raise GuardError(
                GuardReason.stale_option,
                f"option generation {option.generation}, search {session.search_generation}",
            )
        return option

    def _check_confirm(
        self, option: ClinicOption, slot_start: datetime, price_spoken: float
    ) -> datetime:
        """Check what was read back against the stored option. Returns the matched slot."""
        wanted = _as_uk(slot_start)
        matched = next((s.start for s in option.slots if _as_uk(s.start) == wanted), None)
        if matched is None:
            raise GuardError(GuardReason.details_mismatch, "slot is not one of the option's")
        if option.price_gbp is None or float(price_spoken) != float(option.price_gbp):
            raise GuardError(GuardReason.details_mismatch, "price does not match")
        if not is_booking_host_allowed(option.booking_url, self._booking_hosts):
            raise GuardError(GuardReason.host_not_allowed, option.booking_url)
        if option.payment == "prepay":
            raise GuardError(GuardReason.prepay_not_supported)
        return _as_uk(matched)

    async def _apply_confirm(
        self, session: CallSession, option: ClinicOption, slot: datetime
    ) -> CallSession:
        session.confirmed_at = self._clock()
        session.confirmed_payload = {
            "option_id": str(option.id),
            "clinic_name": option.clinic_name,
            "booking_url": option.booking_url,
            "slot_start": slot.isoformat(),
            "price_gbp": option.price_gbp,
            "payment": option.payment,
            "visit_type": option.visit_type,
        }
        return await self._move(session, "confirm", S.booking, option_id=str(option.id))

    # ------------------------------------------------------------------ begin

    async def begin(
        self,
        *,
        caller_number: str | None,
        conversation_id: str | None = None,
        direction: Literal["inbound", "outbound"] = "inbound",
        demo: bool = False,
    ) -> CallSession:
        """Create a session for a call. A known number links the caller's profile.

        Unknown callers get a session with no profile, so the rest of the call can only ever
        reach the sign-up message: accept_plan rejects sessions that are not registered.
        """
        phone = normalise_phone_e164(caller_number) if caller_number else None
        profile = await self._repo.get_profile_by_phone(phone) if phone else None
        session = CallSession(
            profile_id=profile.id if profile else None,
            caller_number=phone,
            elevenlabs_conversation_id=conversation_id,
            direction=direction,
            demo=demo,
            started_at=self._clock(),
        )
        saved = await self._repo.add_session(session)
        registration = await self._registration(saved)
        await self._repo.add_event(
            saved.id,
            EventKind.state_changed,
            {
                "transition": "begin",
                "from": None,
                "to": S.greeting.value,
                "registered": registration,
            },
        )
        return saved

    async def registration(self, session_id: UUID) -> RegistrationStatus:
        """The is_registered dynamic variable: "true", "false" or "needs_consent"."""
        session = await self._repo.get_session(session_id)
        if session is None:
            raise GuardError(GuardReason.unknown_session, str(session_id))
        return await self._registration(session)

    async def record_consent(self, session_id: UUID) -> Profile:
        """Record the caller's spoken consent on their profile."""
        async with self._locked(session_id) as session:
            self._require_open(session)
            profile = (
                await self._repo.get_profile(session.profile_id) if session.profile_id else None
            )
            if profile is None:
                raise GuardError(GuardReason.no_profile)
            if profile.consent_given_at is None:
                profile.consent_given_at = self._clock()
                profile = await self._repo.update_profile(profile)
            await self._repo.add_event(session.id, EventKind.consent_recorded, {})
            return profile

    # ------------------------------------------------------------------ decision tree

    async def record_triage(self, session_id: UUID, decision: TriageDecision) -> CallSession:
        """Store the decision tree's result, before any search (greeting or readback).

        Changes no state: an EMERGENCY_999 outcome then goes through the existing emergency
        path, and a FACE_TO_FACE outcome lets the search start. A face-to-face appointment means
        in person, so the visit type is set to in person.
        """
        async with self._locked(session_id) as session:
            self._require(session, S.greeting, S.readback)
            session.triage_outcome = decision.outcome.value
            session.triage_rule = decision.matched_rule
            session.triage_reason = decision.reason
            session.triaged_at = self._clock()
            session.needs_taxi = decision.needs_taxi
            if decision.outcome == TriageOutcome.face_to_face:
                session.visit_type = "in_person"
            saved = await self._repo.update_session(session)
            await self._repo.add_event(
                session.id,
                EventKind.triage_decided,
                {
                    "outcome": decision.outcome.value,
                    "matched_rule": decision.matched_rule,
                    "reason": decision.reason,
                    "needs_taxi": decision.needs_taxi,
                },
            )
            return saved

    async def record_travel(self, session_id: UUID, *, needs_taxi: bool) -> CallSession:
        """Question 5, asked after a face-to-face booking: can she get there alone?

        Only records the answer. Nothing is booked. Allowed after the booking is done.
        """
        async with self._locked(session_id) as session:
            self._require_face_to_face(session)
            if session.state in (S.cancelled, S.emergency, S.failed):
                raise GuardError(GuardReason.wrong_state, f"{session.state} is terminal")
            session.needs_taxi = needs_taxi
            saved = await self._repo.update_session(session)
            await self._repo.add_event(
                session.id, EventKind.travel_recorded, {"needs_taxi": needs_taxi}
            )
            return saved

    # ------------------------------------------------------------------ search

    async def note_request(self, session_id: UUID, problem: str) -> CallSession:
        """greeting -> readback. Emergency text moves the session to emergency and raises."""
        async with self._locked(session_id) as session:
            self._require(session, S.greeting)
            text = self._check_problem(problem)
            phrase = find_emergency(text)
            if phrase:
                await self._enter_emergency(session, phrase)
                raise GuardError(GuardReason.emergency, phrase)
            session.problem = text
            return await self._move(session, "note_request", S.readback)

    async def accept_plan(self, session_id: UUID) -> CallSession:
        """readback -> searching, only for a registered caller who has consented."""
        async with self._locked(session_id) as session:
            self._require(session, S.readback)
            if not await self._is_registered(session):
                raise GuardError(GuardReason.not_registered)
            self._require_face_to_face(session)
            session.readback_accepted_at = self._clock()
            return await self._move(session, "accept_plan", S.searching)

    async def start_clinic_search(self, session_id: UUID, problem: str) -> CallSession:
        """note_request then accept_plan, atomically.

        All guards are checked before anything is written, so a rejected call leaves the
        session where it was. An emergency is the exception: it always moves to emergency.
        From readback (a retry) the problem already stored is kept.
        """
        async with self._locked(session_id) as session:
            self._require(session, S.greeting, S.readback)
            text: str | None = None
            if session.state == S.greeting:
                text = self._check_problem(problem)
                phrase = find_emergency(text)
                if phrase:
                    await self._enter_emergency(session, phrase)
                    raise GuardError(GuardReason.emergency, phrase)
            if not await self._is_registered(session):
                raise GuardError(GuardReason.not_registered)
            self._require_face_to_face(session)
            if text is not None:
                session.problem = text
                session = await self._move(session, "note_request", S.readback)
            session.readback_accepted_at = self._clock()
            return await self._move(session, "accept_plan", S.searching)

    @staticmethod
    def _check_problem(problem: str) -> str:
        text = " ".join((problem or "").split())
        if not text:
            raise GuardError(GuardReason.empty_problem)
        return text

    async def results_ready(self, session_id: UUID) -> CallSession:
        """searching -> presenting when the current search has at least one usable option."""
        async with self._locked(session_id) as session:
            self._require(session, S.searching)
            if not await self._current_valid_options(session):
                raise GuardError(GuardReason.no_options)
            return await self._move(session, "results_ready", S.presenting)

    async def no_results(self, session_id: UUID) -> CallSession:
        """searching -> presenting when every run of the current search finished empty."""
        async with self._locked(session_id) as session:
            self._require(session, S.searching)
            runs = [
                r
                for r in await self._repo.list_runs(session.id)
                if r.task == "get_availability" and r.generation == session.search_generation
            ]
            if not runs or not all(r.is_finished for r in runs):
                raise GuardError(GuardReason.runs_pending)
            if await self._current_valid_options(session):
                raise GuardError(GuardReason.has_options)
            return await self._move(session, "no_results", S.presenting, options=0)

    # ------------------------------------------------------------------ summary

    async def update_summary(
        self, session_id: UUID, field: SummaryField, value: str
    ) -> SummaryUpdate:
        """Save one answer. A changed search-relevant field during a search starts a new one.

        Notes for the doctor are checked for emergency phrases, like the problem description.
        """
        async with self._locked(session_id) as session:
            self._require_open(session)
            parsed = self._parse_summary_value(field, value)
            if field == SummaryField.notes_for_doctor:
                phrase = find_emergency(value)
                if phrase:
                    await self._enter_emergency(session, phrase)
                    raise GuardError(GuardReason.emergency, phrase)

            changed = getattr(session, field.value) != parsed
            setattr(session, field.value, parsed)
            session = await self._repo.update_session(session)
            event: dict[str, JsonValue] = {"field": field.value}
            if field != SummaryField.notes_for_doctor:  # keep health detail out of events
                event["value"] = parsed
            await self._repo.add_event(session.id, EventKind.summary_updated, event)

            research = (
                changed
                and field in SEARCH_RELEVANT_FIELDS
                and session.state in (S.searching, S.presenting)
            )
            if research and self._research_policy is not None:
                research = await self._research_policy(session, field)
            if research:
                session = await self._research(session, field)
            return SummaryUpdate(session=session, changed=changed, research=research)

    @staticmethod
    def _parse_summary_value(field: SummaryField, value: str) -> str | int | None:
        text = " ".join((value or "").split())
        key = text.lower().replace("'", "").replace("’", "").strip(" .!")
        if field in (SummaryField.max_travel_miles, SummaryField.max_price_gbp):
            padded = f" {key} "
            if key in _UNKNOWN_ANSWERS or any(f" {p} " in padded for p in _UNKNOWN_PHRASES):
                return None
            digits = "".join(ch if ch.isdigit() or ch == "." else " " for ch in key).split()
            if not digits:
                raise GuardError(GuardReason.invalid_value, "send the number as digits")
            try:
                return round(float(digits[0]))
            except ValueError as exc:
                raise GuardError(GuardReason.invalid_value, text) from exc
        if field == SummaryField.visit_type:
            if (
                key in _UNKNOWN_ANSWERS
                or any(p in key for p in _UNKNOWN_PHRASES)
                or key
                in (
                    "either",
                    "both",
                    "no preference",
                )
            ):
                return None  # no preference: offer both types
            visit = _VISIT_TYPES.get(key)
            if visit is None:
                raise GuardError(GuardReason.invalid_value, "use in_person, phone or video")
            return visit
        return text or None

    async def research(self, session_id: UUID, field: SummaryField) -> CallSession:
        """presenting or searching -> searching, with a new search generation."""
        async with self._locked(session_id) as session:
            self._require(session, S.presenting, S.searching)
            if field not in SEARCH_RELEVANT_FIELDS:
                raise GuardError(GuardReason.not_search_relevant, field.value)
            return await self._research(session, field)

    # ------------------------------------------------------------------ callback

    async def await_callback(self, session_id: UUID) -> CallSession:
        """searching -> callback_pending."""
        async with self._locked(session_id) as session:
            self._require(session, S.searching)
            session.callback_requested = True
            return await self._move(session, "await_callback", S.callback_pending)

    async def resume_callback(self, session_id: UUID, outbound_conversation_id: str) -> CallSession:
        """callback_pending -> presenting, once the outbound call has been created."""
        async with self._locked(session_id) as session:
            self._require(session, S.callback_pending)
            if not (outbound_conversation_id or "").strip():
                raise GuardError(GuardReason.no_outbound_call)
            return await self._move(
                session,
                "resume_callback",
                S.presenting,
                outbound_conversation_id=outbound_conversation_id,
            )

    # ------------------------------------------------------------------ choose and confirm

    async def choose(self, session_id: UUID, option_id: UUID) -> CallSession:
        """presenting -> confirming for an option of this session's current search."""
        async with self._locked(session_id) as session:
            self._require(session, S.presenting)
            option = self._check_option(session, await self._repo.get_option(option_id))
            session.chosen_option_id = option.id
            return await self._move(session, "choose", S.confirming, option_id=str(option.id))

    async def confirm(
        self,
        session_id: UUID,
        *,
        option_id: UUID,
        slot_start: datetime,
        price_spoken: float,
    ) -> CallSession:
        """confirming -> booking when the read-back details match the chosen option."""
        async with self._locked(session_id) as session:
            self._require(session, S.confirming)
            self._require_face_to_face(session)
            if option_id != session.chosen_option_id:
                raise GuardError(GuardReason.details_mismatch, "not the chosen option")
            option = self._check_option(session, await self._repo.get_option(option_id))
            slot = self._check_confirm(option, slot_start, price_spoken)
            return await self._apply_confirm(session, option, slot)

    async def confirm_booking(
        self,
        session_id: UUID,
        *,
        option_id: UUID,
        slot_start: datetime,
        price_spoken: float,
    ) -> CallSession:
        """choose then confirm, atomically. On any failure the session stays at presenting."""
        async with self._locked(session_id) as session:
            self._require(session, S.presenting)
            self._require_face_to_face(session)
            option = self._check_option(session, await self._repo.get_option(option_id))
            slot = self._check_confirm(option, slot_start, price_spoken)
            session.chosen_option_id = option.id
            session = await self._move(session, "choose", S.confirming, option_id=str(option.id))
            return await self._apply_confirm(session, option, slot)

    # ------------------------------------------------------------------ booking outcome

    async def booked(self, session_id: UUID, result: BookingResult) -> CallSession:
        """booking -> done, only with outcome booked and a non-empty reference."""
        async with self._locked(session_id) as session:
            self._require(session, S.booking)
            reference = (result.reference or "").strip()
            if result.outcome != "booked" or not reference:
                raise GuardError(GuardReason.not_booked, result.outcome)
            payload = session.confirmed_payload or {}
            if session.chosen_option_id is None or not isinstance(payload.get("slot_start"), str):
                raise GuardError(GuardReason.wrong_state, "no confirmed option")
            price = payload.get("price_gbp")
            booking = await self._repo.add_booking(
                Booking(
                    session_id=session.id,
                    option_id=session.chosen_option_id,
                    slot_start=datetime.fromisoformat(str(payload["slot_start"])),
                    reference=reference,
                    price_gbp=float(price) if isinstance(price, int | float) else None,
                    confirmed_at=self._clock(),
                )
            )
            await self._repo.add_event(
                session.id,
                EventKind.booking_confirmed,
                {
                    "booking_id": str(booking.id),
                    "reference": reference,
                    "slot_start": booking.slot_start.isoformat(),
                    "confirmed_start": (
                        result.confirmed_start.isoformat() if result.confirmed_start else None
                    ),
                },
            )
            return await self._move(session, "booked", S.done, reference=reference)

    async def booking_failed(
        self,
        session_id: UUID,
        *,
        result: BookingResult | None = None,
        error_code: str | None = None,
    ) -> CallSession:
        """booking -> presenting after any outcome other than a referenced booking."""
        async with self._locked(session_id) as session:
            self._require(session, S.booking)
            if (
                result is not None
                and result.outcome == "booked"
                and (result.reference or "").strip()
            ):
                raise GuardError(GuardReason.booking_succeeded)
            return await self._move(
                session,
                "booking_failed",
                S.presenting,
                outcome=result.outcome if result else None,
                detail=result.detail if result else "",
                error_code=error_code,
            )

    # ------------------------------------------------------------------ stop

    async def cancel(self, session_id: UUID) -> CallSession:
        """Any non-terminal state -> cancelled. The orchestrator then cancels H sessions."""
        async with self._locked(session_id) as session:
            self._require_open(session)
            return await self._move(session, "cancel", S.cancelled)

    async def emergency(self, session_id: UUID, phrase: str) -> CallSession:
        """Any non-terminal state -> emergency. The orchestrator then cancels H sessions."""
        async with self._locked(session_id) as session:
            self._require_open(session)
            return await self._enter_emergency(session, (phrase or "").strip() or "unspecified")
