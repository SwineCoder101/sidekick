"""Runs H agent sessions for a call: availability fan-out, booking, cancellation, callbacks.

Tool handlers call in here and return at once. Work runs in background tasks on the event loop,
held per call session so they can be drained in tests and on shutdown. All state changes go
through SessionStateMachine; this module never writes call_sessions.state.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from pydantic import JsonValue

from app.config import Settings
from app.h_agents import HAgentsError
from app.models import (
    AgentRun,
    Availability,
    BookingResult,
    CallSession,
    ClinicCandidate,
    ClinicOption,
    EventKind,
    HSession,
    SessionState,
    Slot,
    SpokenOption,
    SummaryField,
    VisitType,
    answer_schema,
    utcnow,
)
from app.repo import Repo
from app.safety import is_booking_host_allowed
from app.state import GuardError, GuardReason, SessionStateMachine
from app.summary import Window, session_window, spoken_slot, summary_sentence
from app.tasks import (
    AVAILABILITY_MAX_STEPS,
    BOOKING_MAX_STEPS,
    TaskParseError,
    build_availability_task,
    build_booking_task,
    parse_availability,
    parse_booking,
)

log = logging.getLogger(__name__)
UK = ZoneInfo("Europe/London")

PARTIAL_RESULTS_AFTER_S = 60
SEARCH_HORIZON_DAYS = 7
PARTIAL_RESULTS_MIN_OPTIONS = 2
MAX_OPTIONS = 3
# H ends a session 60 seconds after max_time_s at the latest. Poll a little past the cap so
# the agent can give its final answer before Sidekick gives up and cancels.
POLL_GRACE_S = 30

RESULTS_STATES = frozenset(
    {
        SessionState.searching,
        SessionState.callback_pending,
        SessionState.presenting,
        SessionState.confirming,
        SessionState.booking,
    }
)

AVAILABILITY_SCHEMA = answer_schema(Availability)
BOOKING_SCHEMA = answer_schema(BookingResult)

OnChange = Callable[[HSession], Awaitable[None]]


class HClient(Protocol):
    """The parts of HAgentsClient the orchestrator uses. Tests pass a fake."""

    async def create_session(
        self,
        *,
        task: str,
        answer_schema: dict[str, object],
        max_time_s: int,
        max_steps: int,
        group_id: str,
        idempotency_key: str,
        start_url: str | None = None,
        agent: str | None = None,
    ) -> HSession: ...

    async def wait_for_terminal(
        self,
        session_id: str,
        *,
        budget_s: float,
        poll_interval_s: float = 3.0,
        on_change: OnChange | None = None,
    ) -> HSession: ...

    async def cancel(self, session_id: str) -> None: ...


class Notifier(Protocol):
    """Tells people what happened: confirmation messages after a booking."""

    async def booked(self, session_id: UUID) -> None: ...


BookingVerifier = Callable[[str, datetime, str], bool]


class CallbackDialer(Protocol):
    """Places the outbound callback call (FR-12). Returns the new conversation ID."""

    async def call_back(self, session: CallSession, summary: str) -> str | None: ...


ResultsStatus = Literal["pending", "ready", "none"]


@dataclass(frozen=True)
class ResultsView:
    status: ResultsStatus
    checked: int
    total: int
    options: list[SpokenOption]


@dataclass(frozen=True)
class Pick:
    option: ClinicOption
    slot_start: datetime


def _by_visit_type(
    availability: Availability,
) -> list[tuple[VisitType, list[Slot], float | None]]:
    """Split an agent's answer into one group per appointment type, each with its own price."""
    groups: dict[VisitType, list[Slot]] = {}
    for slot in availability.slots:
        groups.setdefault(slot.type, []).append(slot)
    if not groups:
        return [("in_person", [], availability.price_gbp)]
    out: list[tuple[VisitType, list[Slot], float | None]] = []
    for visit_type, slots in groups.items():
        price = next(
            (s.price_gbp for s in slots if s.price_gbp is not None), availability.price_gbp
        )
        out.append((visit_type, slots, price))
    return out


def select_options(
    session: CallSession,
    options: list[ClinicOption],
    *,
    demo: bool,
    now: datetime,
    window: Window | None = None,
    match_visit_type: bool = True,
) -> list[Pick]:
    """One pick per clinic and appointment type: its earliest slot in the window. At most three,
    by slot time.

    The visit-type decision table: a stated preference ("in person" or "phone") keeps only that
    type; no preference offers both. Never decided from symptoms. Also drops clinics over the
    caller's distance or price limits, clinics with no known price (the price must be read out
    before booking), and prepay clinics in demo mode.
    """
    window = window or session_window(session)
    best: dict[tuple[str, str], Pick] = {}
    for option in options:
        if option.generation != session.search_generation:
            continue
        if match_visit_type and session.visit_type and option.visit_type != session.visit_type:
            continue
        if option.price_gbp is None:
            continue
        if session.max_price_gbp is not None and option.price_gbp > session.max_price_gbp:
            continue
        if (
            session.max_travel_miles is not None
            and option.distance_miles is not None
            and option.distance_miles > session.max_travel_miles
        ):
            continue
        if demo and option.payment == "prepay":
            continue
        starts = sorted(s.start for s in option.slots if s.start > now and window.contains(s.start))
        if not starts:
            continue
        key = (option.clinic_name.strip().lower(), option.visit_type)
        if key not in best or starts[0] < best[key].slot_start:
            best[key] = Pick(option=option, slot_start=starts[0])
    return sorted(best.values(), key=lambda p: p.slot_start)[:MAX_OPTIONS]


def to_spoken(picks: list[Pick]) -> list[SpokenOption]:
    return [
        SpokenOption(
            option_id=p.option.id,
            position=i,
            clinic_name=p.option.clinic_name,
            spoken_slot=spoken_slot(p.slot_start),
            slot_start=p.slot_start,
            price_gbp=p.option.price_gbp,
            payment=p.option.payment,
            distance_miles=p.option.distance_miles,
        )
        for i, p in enumerate(picks, start=1)
    ]


class Orchestrator:
    def __init__(
        self,
        repo: Repo,
        machine: SessionStateMachine,
        h: HClient | None,
        settings: Settings,
        candidates: list[ClinicCandidate],
        *,
        dialer: CallbackDialer | None = None,
        notifier: Notifier | None = None,
        verify_booking: BookingVerifier | None = None,
        clock: Callable[[], datetime] = utcnow,
        poll_interval_s: float = 3.0,
    ) -> None:
        self._repo = repo
        self._machine = machine
        self._h = h
        self._settings = settings
        self._candidates = candidates
        self._dialer = dialer
        self._notifier = notifier
        self._verify_booking = verify_booking
        self._clock = clock
        self._poll_interval_s = poll_interval_s
        self._tasks: dict[UUID, set[asyncio.Task[None]]] = {}

    # ------------------------------------------------------------------ task handling

    def spawn(self, session_id: UUID, coro: Coroutine[object, object, None]) -> None:
        """Run work for a call in the background."""
        task = asyncio.create_task(coro)
        self._tasks.setdefault(session_id, set()).add(task)

        def done(t: asyncio.Task[None]) -> None:
            tasks = self._tasks.get(session_id)
            if tasks is not None:
                tasks.discard(t)
                if not tasks:
                    self._tasks.pop(session_id, None)
            if not t.cancelled() and t.exception() is not None:
                log.error("background task failed", exc_info=t.exception())

        task.add_done_callback(done)

    async def drain(self, session_id: UUID | None = None) -> None:
        """Wait until no background work is left (for one call, or all calls)."""
        while True:
            if session_id is None:
                tasks = {t for ts in self._tasks.values() for t in ts}
            else:
                tasks = set(self._tasks.get(session_id, set()))
            tasks.discard(asyncio.current_task())  # type: ignore[arg-type]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    async def shutdown(self) -> None:
        for tasks in list(self._tasks.values()):
            for task in tasks:
                task.cancel()
        await self.drain()

    # ------------------------------------------------------------------ search

    def search_size(self) -> int:
        return min(len(self._candidates), self._settings.hai_max_concurrent)

    def search_window(self, session: CallSession) -> Window:
        """Dates to search: the next SEARCH_HORIZON_DAYS, widened to cover the caller's window.

        Searching a wide window once means later answers about days and times only filter
        what was found, instead of starting new agent sessions.
        """
        wanted = session_window(session)
        today = self._clock().astimezone(UK).date()
        return Window(
            start=min(today, wanted.start),
            end=max(today + timedelta(days=SEARCH_HORIZON_DAYS), wanted.end),
        )

    async def searched_window(self, session: CallSession) -> Window | None:
        """The window the current search generation covers, if it has started."""
        for event in reversed(await self._repo.list_events(session.id)):
            if (
                event.kind == EventKind.search_started
                and event.payload.get("generation") == session.search_generation
            ):
                return Window(
                    start=date.fromisoformat(str(event.payload["start"])),
                    end=date.fromisoformat(str(event.payload["end"])),
                )
        return None

    async def needs_research(self, session: CallSession, field: SummaryField) -> bool:
        """Research policy: search again only when the caller's window is not yet covered.

        Visit type and travel distance only filter results, so they never re-search.
        """
        if field != SummaryField.preferred_window:
            return False
        searched = await self.searched_window(session)
        if searched is None:
            return False
        wanted = session_window(session)
        return wanted.start < searched.start or wanted.end > searched.end

    async def start_search(self, session_id: UUID) -> int:
        """Start one get_availability run per candidate clinic, up to the concurrency cap."""
        session = await self._repo.get_session(session_id)
        if session is None or session.state != SessionState.searching:
            return 0
        window = self.search_window(session)
        candidates = self._candidates[: self.search_size()]
        await self._repo.add_event(
            session_id,
            EventKind.search_started,
            {
                "generation": session.search_generation,
                "start": window.start.isoformat(),
                "end": window.end.isoformat(),
                "clinics": len(candidates),
            },
        )
        for index, candidate in enumerate(candidates):
            self.spawn(
                session_id,
                self._availability_run(session, candidate, index, window),
            )
        return len(candidates)

    async def restart_search(self, session_id: UUID) -> int:
        """After a search-relevant change: stop older runs, then search again."""
        session = await self._repo.get_session(session_id)
        if session is None:
            return 0
        await self._cancel_runs(
            session_id, lambda r: r.generation < session.search_generation, reason="superseded"
        )
        return await self.start_search(session_id)

    async def _availability_run(
        self, session: CallSession, candidate: ClinicCandidate, index: int, window: Window
    ) -> None:
        generation = session.search_generation
        run = await self._repo.add_run(
            AgentRun(
                session_id=session.id,
                task="get_availability",
                h_session_id="",
                target_url=candidate.url,
                status="starting",
                generation=generation,
                started_at=self._clock(),
            )
        )
        task = build_availability_task(
            clinic_name=candidate.name,
            clinic_url=candidate.url,
            window_start=window.start,
            window_end=window.end,
            visit_type=session.visit_type or "in_person",
        )
        final = await self._run_h(
            run,
            task=task,
            schema=AVAILABILITY_SCHEMA,
            max_time_s=self._settings.search_max_time_s,
            max_steps=AVAILABILITY_MAX_STEPS,
            idempotency_key=f"{session.id}:search:{generation}:{index}",
        )
        if final is None:
            await self.refresh(session.id)
            return

        availability: Availability | None = None
        run = await self._reload_run(run)
        if run.is_finished:  # cancelled while the agent was working
            await self.refresh(session.id)
            return
        if final.status == "completed":
            try:
                availability = parse_availability(
                    final.latest_answer,
                    window_start=window.start,
                    window_end=window.end,
                    now=self._clock(),
                )
            except TaskParseError as exc:
                log.info("availability answer did not parse: %s", exc)
        await self._finish_run(
            run,
            final,
            result=availability.model_dump(mode="json") if availability else None,
            parse_failed=final.status == "completed" and availability is None,
        )

        current = await self._repo.get_session(session.id)
        if (
            availability is not None
            and current is not None
            and not current.is_terminal
            and current.search_generation == generation
        ):
            for visit_type, slots, price in _by_visit_type(availability):
                option = await self._repo.add_option(
                    ClinicOption(
                        session_id=session.id,
                        generation=generation,
                        clinic_name=availability.clinic_name or candidate.name,
                        address=availability.address,
                        phone=availability.phone,
                        booking_url=availability.booking_url,
                        price_gbp=price,
                        payment=availability.payment,
                        visit_type=visit_type,
                        slots=slots,
                        distance_miles=candidate.distance_miles,
                        notes=availability.notes if visit_type == "phone" else "",
                        created_at=self._clock(),
                    )
                )
                await self._repo.add_event(
                    session.id,
                    EventKind.option_added,
                    {
                        "option_id": str(option.id),
                        "clinic_name": option.clinic_name,
                        "visit_type": visit_type,
                        "slots": len(option.slots),
                        "price_gbp": option.price_gbp,
                        "generation": generation,
                    },
                )
        await self.refresh(session.id)

    # ------------------------------------------------------------------ results

    async def results(self, session_id: UUID) -> ResultsView:
        """What get_clinic_results reports. Applies results_ready or no_results when due."""
        await self.refresh(session_id)
        session = await self._repo.get_session(session_id)
        if session is None:
            raise GuardError(GuardReason.unknown_session, str(session_id))
        if session.state not in RESULTS_STATES:
            raise GuardError(GuardReason.wrong_state, f"no search in state {session.state}")
        return await self._view(session)

    async def _view(self, session: CallSession) -> ResultsView:
        runs = [
            r
            for r in await self._repo.list_runs(session.id)
            if r.task == "get_availability" and r.generation == session.search_generation
        ]
        options = await self._repo.list_options(session.id)
        now = self._clock()
        picks = select_options(session, options, demo=self._settings.demo_mode, now=now)
        checked = sum(1 for r in runs if r.is_finished)
        total = (
            max(len(runs), self.search_size())
            if session.state == SessionState.searching
            else len(runs)
        )

        if session.state in (SessionState.searching, SessionState.callback_pending):
            status = self._readiness(runs, picks, now)
        else:
            status = "ready" if picks else "none"
        return ResultsView(
            status=status,
            checked=checked,
            total=total,
            options=to_spoken(picks) if status == "ready" else [],
        )

    def _readiness(self, runs: list[AgentRun], picks: list[Pick], now: datetime) -> ResultsStatus:
        all_done = (
            bool(runs) and len(runs) >= self.search_size() and all(r.is_finished for r in runs)
        )
        if all_done:
            return "ready" if picks else "none"
        if runs and len(picks) >= PARTIAL_RESULTS_MIN_OPTIONS:
            started = min(r.started_at for r in runs)
            if now - started >= timedelta(seconds=PARTIAL_RESULTS_AFTER_S):
                return "ready"
        return "pending"

    async def refresh(self, session_id: UUID) -> None:
        """Move a searching session on when its results are ready, and ring back if asked."""
        session = await self._repo.get_session(session_id)
        if session is None or session.state not in (
            SessionState.searching,
            SessionState.callback_pending,
        ):
            return
        view = await self._view(session)
        if view.status == "pending":
            return
        try:
            if session.state == SessionState.searching:
                has_any = any(
                    o.generation == session.search_generation and o.slots
                    for o in await self._repo.list_options(session_id)
                )
                if has_any:
                    await self._machine.results_ready(session_id)
                else:
                    await self._machine.no_results(session_id)
            else:
                await self._ring_back(session)
        except GuardError as exc:
            # Another task got there first, or the session moved on. Nothing to do.
            log.debug("refresh skipped: %s", exc)

    async def _ring_back(self, session: CallSession) -> None:
        if self._dialer is None:
            log.warning("callback requested for %s but no dialer is configured", session.id)
            return
        conversation_id = await self._dialer.call_back(session, summary_sentence(session))
        if conversation_id:
            await self._machine.resume_callback(session.id, conversation_id)

    # ------------------------------------------------------------------ booking

    async def start_booking(self, session_id: UUID) -> None:
        """Start the single book_slot run for a session that has passed confirm."""
        session = await self._repo.get_session(session_id)
        if session is None or session.state != SessionState.booking:
            return
        if session.triage_outcome != "face_to_face":
            # Defence in depth: the state machine already refuses to confirm otherwise.
            log.error(
                "refusing to book for %s: triage outcome %s", session_id, session.triage_outcome
            )
            return
        # Free concurrency slots held by availability runs before booking.
        await self._cancel_runs(
            session_id, lambda r: r.task == "get_availability", reason="booking_started"
        )
        self.spawn(session_id, self._booking_run(session))

    async def _booking_run(self, session: CallSession) -> None:
        payload = session.confirmed_payload or {}
        booking_url = str(payload.get("booking_url") or "")
        slot_text = str(payload.get("slot_start") or "")
        # Defence in depth: confirm already checked the host, check again before acting.
        if not booking_url or not slot_text:
            await self._booking_failed(session.id, None, "no_confirmed_payload")
            return
        if not is_booking_host_allowed(booking_url, self._machine.booking_hosts):
            await self._booking_failed(session.id, None, "host_not_allowed")
            return
        profile = await self._repo.get_profile(session.profile_id) if session.profile_id else None
        if profile is None or not profile.email:
            await self._booking_failed(session.id, None, "no_profile")
            return

        slot_start = datetime.fromisoformat(slot_text)
        run = await self._repo.add_run(
            AgentRun(
                session_id=session.id,
                task="book_slot",
                h_session_id="",
                target_url=booking_url,
                status="starting",
                generation=session.search_generation,
                started_at=self._clock(),
            )
        )
        task = build_booking_task(
            booking_url=booking_url,
            slot_start=slot_start,
            visit_type=str(payload.get("visit_type") or "in_person"),
            first_name=profile.first_name,
            last_name=profile.last_name,
            date_of_birth=profile.date_of_birth,
            phone=profile.phone_e164,
            email=profile.email,
            reason=session.problem or "GP consultation",
        )
        final = await self._run_h(
            run,
            task=task,
            schema=BOOKING_SCHEMA,
            max_time_s=self._settings.booking_max_time_s,
            max_steps=BOOKING_MAX_STEPS,
            idempotency_key=f"{session.id}:book:{payload.get('option_id')}:{slot_text}",
        )
        if final is None:
            await self._booking_failed(session.id, None, (await self._reload_run(run)).error_code)
            return

        result: BookingResult | None = None
        if final.status == "completed":
            try:
                result = parse_booking(final.latest_answer)
            except TaskParseError as exc:
                log.info("booking answer did not parse: %s", exc)
        run = await self._reload_run(run)
        run = await self._finish_run(
            run,
            final,
            result=result.model_dump(mode="json") if result else None,
            parse_failed=final.status == "completed" and result is None,
        )

        if (
            result is not None
            and result.outcome == "booked"
            and self._verify_booking is not None
            and not self._verify_booking(booking_url, slot_start, result.reference or "")
        ):
            # No false success: the clinic must hold the reference the agent reported.
            result = result.model_copy(
                update={
                    "outcome": "form_error",
                    "detail": "The reference was not found in the clinic's records.",
                }
            )
            run.error_code = "reference_not_verified"
            run = await self._repo.update_run(run)

        if result is not None and result.outcome == "booked":
            try:
                await self._machine.booked(session.id, result)
            except GuardError as exc:
                log.warning("booking finished but session moved on: %s", exc)
                return
            if self._notifier is not None:
                try:
                    await self._notifier.booked(session.id)
                except Exception:  # never let a message failure undo a booking
                    log.exception("could not send booking confirmation")
            return
        if result is not None and result.outcome == "slot_gone":
            await self._drop_slot(session, slot_start)
        await self._booking_failed(session.id, result, run.error_code)

    async def _booking_failed(
        self, session_id: UUID, result: BookingResult | None, error_code: str | None
    ) -> None:
        try:
            await self._machine.booking_failed(session_id, result=result, error_code=error_code)
        except GuardError as exc:
            log.warning("booking failure not applied: %s", exc)

    async def _drop_slot(self, session: CallSession, slot_start: datetime) -> None:
        """A slot the clinic says is gone is not offered again."""
        if session.chosen_option_id is None:
            return
        option = await self._repo.get_option(session.chosen_option_id)
        if option is None:
            return
        option.slots = [s for s in option.slots if s.start != slot_start]
        await self._repo.update_option(option)

    # ------------------------------------------------------------------ cancel

    async def cancel_all(self, session_id: UUID) -> None:
        """Cancel every unfinished H session for the call (on cancel and emergency)."""
        await self._cancel_runs(session_id, lambda r: True, reason="session_stopped")

    async def _cancel_runs(
        self, session_id: UUID, which: Callable[[AgentRun], bool], *, reason: str
    ) -> None:
        for run in await self._repo.list_runs(session_id):
            if run.is_finished or not which(run):
                continue
            if run.h_session_id and self._h is not None:
                try:
                    await self._h.cancel(run.h_session_id)
                except (HAgentsError, httpx.HTTPError) as exc:
                    log.warning("could not cancel H session %s: %s", run.h_session_id, exc)
            run.status = "interrupted"
            run.error_code = run.error_code or reason
            run.finished_at = self._clock()
            await self._repo.update_run(run)
            await self._repo.add_event(
                session_id,
                EventKind.agent_finished,
                {"run_id": str(run.id), "task": run.task, "status": run.status, "reason": reason},
            )

    # ------------------------------------------------------------------ H session plumbing

    async def _reload_run(self, run: AgentRun) -> AgentRun:
        return await self._repo.get_run(run.id) or run

    async def _run_h(
        self,
        run: AgentRun,
        *,
        task: str,
        schema: dict[str, object],
        max_time_s: int,
        max_steps: int,
        idempotency_key: str,
    ) -> HSession | None:
        """Create an H session for a run and wait for it. None when it never got going."""
        if self._h is None:
            await self._fail_run(run, "h_not_configured")
            return None
        try:
            created = await self._h.create_session(
                task=task,
                answer_schema=schema,
                start_url=run.target_url,
                max_time_s=max_time_s,
                max_steps=max_steps,
                group_id=str(run.session_id),
                idempotency_key=idempotency_key,
                agent=self._settings.agent_for(run.task),
            )
        except (HAgentsError, httpx.HTTPError) as exc:
            log.warning("could not create H session: %s", exc)
            await self._fail_run(run, "create_failed")
            return None

        run = await self._reload_run(run)
        if run.is_finished:
            # Cancelled while the session was being created.
            await self._h.cancel(created.id)
            run.h_session_id = created.id
            await self._repo.update_run(run)
            return None
        run.h_session_id = created.id
        run.status = created.status
        run.agent_view_url = created.agent_view_url
        await self._repo.update_run(run)
        await self._repo.add_event(
            run.session_id,
            EventKind.agent_started,
            {
                "run_id": str(run.id),
                "task": run.task,
                "agent": self._settings.agent_for(run.task),
                "target_url": run.target_url,
                "agent_view_url": run.agent_view_url,
            },
        )

        session = await self._repo.get_session(run.session_id)
        if session is None or session.is_terminal:
            await self._h.cancel(created.id)

        async def on_change(h_session: HSession) -> None:
            current = await self._reload_run(run)
            if current.is_finished:
                return
            current.status = h_session.status
            current.steps = h_session.steps if h_session.steps is not None else current.steps
            await self._repo.update_run(current)

        try:
            return await self._h.wait_for_terminal(
                created.id,
                budget_s=max_time_s + POLL_GRACE_S,
                poll_interval_s=self._poll_interval_s,
                on_change=on_change,
            )
        except (HAgentsError, httpx.HTTPError) as exc:
            log.warning("lost track of H session %s: %s", created.id, exc)
            await self._fail_run(await self._reload_run(run), "poll_failed")
            return None

    async def _fail_run(self, run: AgentRun, error_code: str) -> None:
        run.status = "failed"
        run.error_code = error_code
        run.finished_at = self._clock()
        await self._repo.update_run(run)
        await self._repo.add_event(
            run.session_id,
            EventKind.agent_finished,
            {"run_id": str(run.id), "task": run.task, "status": "failed", "error_code": error_code},
        )

    async def _finish_run(
        self,
        run: AgentRun,
        final: HSession,
        *,
        result: dict[str, JsonValue] | None,
        parse_failed: bool,
    ) -> AgentRun:
        if parse_failed:
            run.status, run.error_code = "failed", "parse_error"
        else:
            run.status = final.status
            run.error_code = run.error_code if run.status == "interrupted" else final.error_code
        run.result = result
        run.steps = final.steps if final.steps is not None else run.steps
        run.agent_view_url = run.agent_view_url or final.agent_view_url
        run.finished_at = self._clock()
        run = await self._repo.update_run(run)
        await self._repo.add_event(
            run.session_id,
            EventKind.agent_finished,
            {
                "run_id": str(run.id),
                "task": run.task,
                "status": run.status,
                "error_code": run.error_code,
                "steps": final.steps,
            },
        )
        return run
