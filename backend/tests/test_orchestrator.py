"""Orchestrator tests with a scripted H client. No network."""

import asyncio
from collections.abc import Awaitable, Callable
from uuid import UUID

import pytest

from app.h_agents import HAgentsError
from app.models import (
    CallSession,
    ClinicCandidate,
    ClinicOption,
    SessionState,
    Slot,
    SummaryField,
)
from app.orchestrator import Orchestrator, select_options
from app.state import GuardError, GuardReason
from tests.fakes import (
    BOOKED,
    FACE_TO_FACE,
    MOCK,
    NOW,
    FakeH,
    Harness,
    availability_answer,
    make_harness,
    uk,
)

S = SessionState
PROBLEM = "My knee has been hurting for a week"


async def searching(hx: Harness) -> UUID:
    session = await hx.services.machine.begin(caller_number="07700 900123", demo=True)
    await hx.services.machine.record_triage(session.id, FACE_TO_FACE)
    await hx.services.machine.start_clinic_search(session.id, PROBLEM)
    return session.id


async def created(hx: Harness, count: int) -> None:
    """Wait until background tasks have created `count` H sessions."""
    for _ in range(1000):
        if len(hx.h.runs) >= count:
            return
        await asyncio.sleep(0)
    raise AssertionError(f"only {len(hx.h.runs)} H sessions were created")


async def until(check: Callable[[], Awaitable[bool]], what: str) -> None:
    for _ in range(1000):
        if await check():
            return
        await asyncio.sleep(0)
    raise AssertionError(f"timed out waiting for {what}")


async def _true_if(value: bool) -> bool:
    return value


async def options_count(hx: Harness, session_id: UUID, count: int) -> None:
    async def check() -> bool:
        return len(await hx.repo.list_options(session_id)) >= count

    await until(check, f"{count} options")


async def state(hx: Harness, session_id: UUID) -> SessionState:
    session = await hx.repo.get_session(session_id)
    assert session is not None
    return session.state


def custom_orchestrator(hx: Harness, candidates: list[ClinicCandidate]) -> Orchestrator:
    orch = Orchestrator(
        hx.repo,
        hx.services.machine,
        hx.h,
        hx.services.settings,
        candidates,
        clock=hx.clock,
        poll_interval_s=0,
    )
    hx.services.orchestrator = orch
    return orch


THREE = [
    ClinicCandidate(name="Harbourside", url=f"{MOCK}/index.html", distance_miles=1.2),
    ClinicCandidate(name="Canal Street", url=f"{MOCK}/index.html?clinic=b", distance_miles=2.4),
    ClinicCandidate(name="Third", url=f"{MOCK}/index.html?clinic=c", distance_miles=3.1),
]


def three_clinics(start_url: str | None) -> object:
    if start_url and "clinic=c" in start_url:
        answer = availability_answer(None)
        return {**answer, "clinic_name": "Third Example Surgery", "price_gbp": 60}
    return availability_answer(start_url)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


async def test_search_caps_parallel_runs_at_the_limit() -> None:
    hx = await make_harness(FakeH(auto=False), hai_max_concurrent=3)
    four = [*THREE, ClinicCandidate(name="Fourth", url=f"{MOCK}/four", distance_miles=4)]
    orch = custom_orchestrator(hx, four)
    sid = await searching(hx)

    assert await orch.start_search(sid) == 3
    for _ in range(5):  # let the background tasks create their sessions
        await asyncio.sleep(0)
    assert len(hx.h.runs) == 3
    assert {r.start_url for r in hx.h.runs} == {c.url for c in THREE}
    assert {r.group_id for r in hx.h.runs} == {str(sid)}
    assert len({r.idempotency_key for r in hx.h.runs}) == 3
    assert all(r.max_time_s == hx.services.settings.search_max_time_s for r in hx.h.runs)
    assert "Read only" in hx.h.runs[0].task
    hx.h.release_all()
    await orch.drain()


async def test_search_records_runs_options_and_events() -> None:
    hx = await make_harness()
    sid = await searching(hx)
    await hx.services.orchestrator.start_search(sid)
    await hx.services.orchestrator.drain()

    runs = await hx.repo.list_runs(sid)
    assert len(runs) == 2
    assert all(r.status == "completed" and r.finished_at for r in runs)
    assert all(r.agent_view_url and r.h_session_id for r in runs)
    options = await hx.repo.list_options(sid)
    assert {o.clinic_name for o in options} == {
        "Harbourside Example Clinic",
        "Canal Street Example Practice",
    }
    assert {o.distance_miles for o in options} == {1.2, 2.4}
    kinds = [e.kind.value for e in await hx.repo.list_events(sid)]
    assert kinds.count("agent_started") == 2
    assert kinds.count("agent_finished") == 2
    assert kinds.count("option_added") == 2
    assert await state(hx, sid) == S.presenting


async def test_partial_results_after_sixty_seconds() -> None:
    hx = await make_harness(FakeH(auto=False, availability=three_clinics))
    orch = custom_orchestrator(hx, THREE)
    sid = await searching(hx)
    await orch.start_search(sid)
    await created(hx, 3)
    hx.h.runs[0].release.set()
    hx.h.runs[1].release.set()
    await options_count(hx, sid, 2)

    view = await orch.results(sid)
    assert view.status == "pending"
    assert (view.checked, view.total) == (2, 3)

    hx.clock.advance(61)
    view = await orch.results(sid)
    assert view.status == "ready"
    assert [o.clinic_name for o in view.options] == [
        "Harbourside Example Clinic",
        "Canal Street Example Practice",
    ]
    assert await state(hx, sid) == S.presenting

    hx.h.runs[2].release.set()
    await orch.drain()
    view = await orch.results(sid)
    assert len(view.options) == 3  # the late clinic is still offered


async def test_one_option_is_not_enough_for_partial_results() -> None:
    hx = await make_harness(FakeH(auto=False, availability=three_clinics))
    orch = custom_orchestrator(hx, THREE)
    sid = await searching(hx)
    await orch.start_search(sid)
    await created(hx, 3)
    hx.h.runs[0].release.set()
    await options_count(hx, sid, 1)
    hx.clock.advance(120)
    assert (await orch.results(sid)).status == "pending"
    hx.h.release_all()
    await orch.drain()


async def test_research_cancels_older_runs_and_ignores_their_results() -> None:
    hx = await make_harness(FakeH(auto=False))
    orch = hx.services.orchestrator
    sid = await searching(hx)
    await orch.start_search(sid)
    await created(hx, 2)

    update = await hx.services.machine.update_summary(
        sid, SummaryField.preferred_window, "Wednesday morning"
    )
    assert update.research
    await orch.restart_search(sid)
    await created(hx, 4)
    assert set(hx.h.cancelled) == {"h_1", "h_2"}

    hx.h.release_all()
    await orch.drain()
    runs = await hx.repo.list_runs(sid)
    old = [r for r in runs if r.generation == 0]
    assert all(r.status == "interrupted" and r.error_code == "superseded" for r in old)
    options = await hx.repo.list_options(sid)
    assert {o.generation for o in options} == {1}
    # The new search covers the 7-day horizon, which includes the new window.
    assert "Saturday 28 November 2026" in hx.h.runs[2].task
    assert "Saturday 5 December 2026" in hx.h.runs[2].task


async def test_result_from_an_older_generation_is_stored_but_not_offered() -> None:
    hx = await make_harness(FakeH(auto=False))
    orch = hx.services.orchestrator
    sid = await searching(hx)
    await orch.start_search(sid)
    await created(hx, 2)
    session = await hx.repo.get_session(sid)
    assert session is not None
    session.search_generation = 1  # a re-search happened without cancelling these runs
    await hx.repo.update_session(session)

    hx.h.release_all()
    await orch.drain()
    runs = await hx.repo.list_runs(sid)
    assert all(r.status == "completed" and r.result for r in runs)
    assert await hx.repo.list_options(sid) == []
    assert await state(hx, sid) == S.searching


async def test_cancel_stops_every_run() -> None:
    hx = await make_harness(FakeH(auto=False))
    orch = hx.services.orchestrator
    sid = await searching(hx)
    await orch.start_search(sid)
    await created(hx, 2)
    await hx.services.machine.cancel(sid)
    await orch.cancel_all(sid)
    assert set(hx.h.cancelled) == {"h_1", "h_2"}
    await orch.drain()
    runs = await hx.repo.list_runs(sid)
    assert all(r.status == "interrupted" for r in runs)
    assert await hx.repo.list_options(sid) == []
    assert await state(hx, sid) == S.cancelled


async def test_all_runs_failing_gives_no_results() -> None:
    hx = await make_harness(FakeH(status="failed"))
    sid = await searching(hx)
    await hx.services.orchestrator.start_search(sid)
    await hx.services.orchestrator.drain()
    runs = await hx.repo.list_runs(sid)
    assert all(r.status == "failed" and r.error_code == "timeout" for r in runs)
    assert await state(hx, sid) == S.presenting
    assert (await hx.services.orchestrator.results(sid)).status == "none"


async def test_unparseable_answer_is_a_failed_run() -> None:
    hx = await make_harness(FakeH(availability=lambda url: {"nonsense": True}))
    sid = await searching(hx)
    await hx.services.orchestrator.start_search(sid)
    await hx.services.orchestrator.drain()
    runs = await hx.repo.list_runs(sid)
    assert all(r.status == "failed" and r.error_code == "parse_error" for r in runs)


async def test_create_failure_is_a_failed_run() -> None:
    class Failing(FakeH):
        async def create_session(self, **kwargs: object):  # type: ignore[override]
            raise HAgentsError("POST /sessions failed: 401")

    hx = await make_harness(Failing())
    sid = await searching(hx)
    await hx.services.orchestrator.start_search(sid)
    await hx.services.orchestrator.drain()
    runs = await hx.repo.list_runs(sid)
    assert all(r.status == "failed" and r.error_code == "create_failed" for r in runs)
    assert await state(hx, sid) == S.presenting


async def test_without_h_key_runs_fail_cleanly() -> None:
    hx = await make_harness()
    orch = Orchestrator(hx.repo, hx.services.machine, None, hx.services.settings, THREE[:2])
    sid = await searching(hx)
    await orch.start_search(sid)
    await orch.drain()
    runs = await hx.repo.list_runs(sid)
    assert all(r.error_code == "h_not_configured" for r in runs)
    assert await state(hx, sid) == S.presenting


async def test_results_rejected_before_a_search() -> None:
    hx = await make_harness()
    session = await hx.services.machine.begin(caller_number="07700 900123")
    with pytest.raises(GuardError) as caught:
        await hx.services.orchestrator.results(session.id)
    assert caught.value.reason == GuardReason.wrong_state


# ---------------------------------------------------------------------------
# Option selection
# ---------------------------------------------------------------------------


def option(
    name: str, price: float | None, *slots: tuple[int, int, int], **kw: object
) -> ClinicOption:
    return ClinicOption(
        session_id=kw.pop("session_id"),  # type: ignore[arg-type]
        clinic_name=name,
        booking_url=f"{MOCK}/book.html",
        price_gbp=price,
        payment=kw.pop("payment", "at_visit"),  # type: ignore[arg-type]
        distance_miles=kw.pop("distance", 1.0),  # type: ignore[arg-type]
        slots=[Slot(start=uk(2026, 12, d, h, m)) for d, h, m in slots],
    )


def test_select_options_filters_sorts_and_caps() -> None:
    session = CallSession(started_at=NOW, max_price_gbp=90, max_travel_miles=3)
    sid = session.id
    options = [
        option("Late", 50, (4, 9, 0), session_id=sid),
        option("Early", 79, (2, 9, 0), (1, 10, 30), session_id=sid),
        option("Dear", 95, (1, 9, 0), session_id=sid),
        option("Far", 60, (1, 9, 0), session_id=sid, distance=5.0),
        option("Prepay", 60, (1, 9, 0), session_id=sid, payment="prepay"),
        option("No price", None, (1, 9, 0), session_id=sid),
        option("Empty", 60, session_id=sid),
        option("Middle", 70, (3, 9, 0), session_id=sid),
        option("Fourth", 70, (5, 9, 0), session_id=sid),
    ]
    picks = select_options(session, options, demo=True, now=NOW)
    assert [p.option.clinic_name for p in picks] == ["Early", "Middle", "Late"]
    assert picks[0].slot_start == uk(2026, 12, 1, 10, 30)


def test_select_options_respects_window_part_and_generation() -> None:
    session = CallSession(started_at=NOW, preferred_window="Tuesday afternoon", search_generation=1)
    sid = session.id
    morning = option("Morning only", 79, (1, 9, 0), session_id=sid)
    morning.generation = 1
    afternoon = option("Afternoon", 79, (1, 9, 0), (1, 14, 0), session_id=sid)
    afternoon.generation = 1
    stale = option("Stale", 79, (1, 15, 0), session_id=sid)
    picks = select_options(session, [morning, afternoon, stale], demo=True, now=NOW)
    assert [(p.option.clinic_name, p.slot_start.hour) for p in picks] == [("Afternoon", 14)]


def test_select_options_one_per_clinic_and_no_past_slots() -> None:
    session = CallSession(started_at=NOW)
    sid = session.id
    a1 = option("Same Clinic", 79, (2, 9, 0), session_id=sid)
    a2 = option("same clinic ", 79, (1, 9, 0), session_id=sid)
    past = option("Past", 79, (27, 9, 0), session_id=sid)
    picks = select_options(session, [a1, a2, past], demo=True, now=NOW)
    assert len(picks) == 1 and picks[0].slot_start.day == 1


def test_prepay_allowed_outside_demo_selection() -> None:
    session = CallSession(started_at=NOW)
    prepay = option("Prepay", 60, (1, 9, 0), session_id=session.id, payment="prepay")
    assert select_options(session, [prepay], demo=False, now=NOW)


# ---------------------------------------------------------------------------
# Booking
# ---------------------------------------------------------------------------


async def presenting(hx: Harness) -> tuple[UUID, ClinicOption]:
    sid = await searching(hx)
    await hx.services.orchestrator.start_search(sid)
    await hx.services.orchestrator.drain()
    options = await hx.repo.list_options(sid)
    first = next(o for o in options if o.clinic_name.startswith("Harbourside"))
    return sid, first


async def test_booking_success() -> None:
    hx = await make_harness()
    sid, first = await presenting(hx)
    assert hx.h.of_kind("book_slot") == []

    await hx.services.machine.confirm_booking(
        sid, option_id=first.id, slot_start=uk(2026, 12, 1, 10, 30), price_spoken=79
    )
    await hx.services.orchestrator.start_booking(sid)
    await hx.services.orchestrator.drain()

    (booking_run,) = hx.h.of_kind("book_slot")
    assert booking_run.start_url == f"{MOCK}/book.html"
    assert "Margaret" in booking_run.task and "14 March 1948" in booking_run.task
    assert PROBLEM in booking_run.task
    assert booking_run.max_time_s == hx.services.settings.booking_max_time_s
    assert await state(hx, sid) == S.done
    booking = await hx.repo.get_booking_for_session(sid)
    assert booking is not None and booking.reference == "MC-48213"


async def test_booking_slot_gone_returns_to_presenting_and_drops_the_slot() -> None:
    hx = await make_harness(FakeH(booking={**BOOKED, "outcome": "slot_gone", "reference": None}))
    sid, first = await presenting(hx)
    await hx.services.machine.confirm_booking(
        sid, option_id=first.id, slot_start=uk(2026, 12, 1, 10, 30), price_spoken=79
    )
    await hx.services.orchestrator.start_booking(sid)
    await hx.services.orchestrator.drain()

    assert await state(hx, sid) == S.presenting
    updated = await hx.repo.get_option(first.id)
    assert updated is not None
    assert uk(2026, 12, 1, 10, 30) not in [s.start for s in updated.slots]
    view = await hx.services.orchestrator.results(sid)
    harbourside = next(o for o in view.options if o.option_id == first.id)
    assert harbourside.slot_start == uk(2026, 12, 2, 9, 0)


@pytest.mark.parametrize(
    ("h", "error_code"),
    [
        (FakeH(booking_status="failed"), "timeout"),
        (FakeH(booking={"outcome": "booked", "reference": None}), None),
        (FakeH(booking="not json at all"), "parse_error"),
    ],
)
async def test_booking_failures_return_to_presenting(h: FakeH, error_code: str | None) -> None:
    hx = await make_harness(h)
    sid, first = await presenting(hx)
    await hx.services.machine.confirm_booking(
        sid, option_id=first.id, slot_start=uk(2026, 12, 1, 10, 30), price_spoken=79
    )
    await hx.services.orchestrator.start_booking(sid)
    await hx.services.orchestrator.drain()
    assert await state(hx, sid) == S.presenting
    assert await hx.repo.get_booking_for_session(sid) is None
    events = [
        e for e in await hx.repo.list_events(sid) if e.payload.get("transition") == "booking_failed"
    ]
    assert events and events[-1].payload["error_code"] == error_code


async def test_booking_cancels_leftover_availability_runs() -> None:
    hx = await make_harness(FakeH(auto=False, availability=three_clinics))
    orch = custom_orchestrator(hx, THREE)
    sid = await searching(hx)
    await orch.start_search(sid)
    await created(hx, 3)
    hx.h.runs[0].release.set()
    hx.h.runs[1].release.set()
    await options_count(hx, sid, 2)
    hx.clock.advance(61)
    view = await orch.results(sid)
    first = view.options[0]

    await hx.services.machine.confirm_booking(
        sid, option_id=first.option_id, slot_start=first.slot_start, price_spoken=79
    )
    await orch.start_booking(sid)
    assert "h_3" in hx.h.cancelled
    await created(hx, 4)
    hx.h.release_all()
    await orch.drain()
    assert await state(hx, sid) == S.done


async def test_start_booking_does_nothing_outside_booking_state() -> None:
    hx = await make_harness()
    sid, _ = await presenting(hx)
    await hx.services.orchestrator.start_booking(sid)
    await hx.services.orchestrator.drain()
    assert hx.h.of_kind("book_slot") == []


async def test_booked_result_not_applied_after_cancel() -> None:
    hx = await make_harness(FakeH())
    sid, first = await presenting(hx)
    hx.h.auto = False
    await hx.services.machine.confirm_booking(
        sid, option_id=first.id, slot_start=uk(2026, 12, 1, 10, 30), price_spoken=79
    )
    await hx.services.orchestrator.start_booking(sid)
    await until(lambda: _true_if(bool(hx.h.of_kind("book_slot"))), "the booking run")
    await hx.services.machine.cancel(sid)
    await hx.services.orchestrator.cancel_all(sid)
    await hx.services.orchestrator.drain()
    assert await state(hx, sid) == S.cancelled
    assert await hx.repo.get_booking_for_session(sid) is None


# ---------------------------------------------------------------------------
# Callback
# ---------------------------------------------------------------------------


class Dialer:
    def __init__(self, conversation_id: str | None = "conv_outbound_1") -> None:
        self.calls: list[tuple[UUID, str]] = []
        self.conversation_id = conversation_id

    async def call_back(self, session: CallSession, summary: str) -> str | None:
        self.calls.append((session.id, summary))
        return self.conversation_id


async def test_callback_rings_back_when_results_are_ready() -> None:
    hx = await make_harness(FakeH(auto=False))
    dialer = Dialer()
    hx.services.orchestrator._dialer = dialer  # noqa: SLF001
    sid = await searching(hx)
    await hx.services.orchestrator.start_search(sid)
    await hx.services.machine.await_callback(sid)
    await created(hx, 2)
    hx.h.release_all()
    await hx.services.orchestrator.drain()

    assert len(dialer.calls) == 1
    assert dialer.calls[0][1].startswith("So far: My knee")
    assert await state(hx, sid) == S.presenting


async def test_callback_without_dialer_waits() -> None:
    hx = await make_harness(FakeH(auto=False))
    sid = await searching(hx)
    await hx.services.orchestrator.start_search(sid)
    await hx.services.machine.await_callback(sid)
    await created(hx, 2)
    hx.h.release_all()
    await hx.services.orchestrator.drain()
    assert await state(hx, sid) == S.callback_pending


async def test_each_task_uses_its_configured_agent() -> None:
    hx = await make_harness(
        hai_availability_agent="sidekick-availability-checker", hai_booking_agent="sidekick-booker"
    )
    sid, first = await presenting(hx)
    await hx.services.machine.confirm_booking(
        sid, option_id=first.id, slot_start=uk(2026, 12, 1, 10, 30), price_spoken=79
    )
    await hx.services.orchestrator.start_booking(sid)
    await hx.services.orchestrator.drain()
    assert {r.agent for r in hx.h.of_kind("get_availability")} == {"sidekick-availability-checker"}
    assert [r.agent for r in hx.h.of_kind("book_slot")] == ["sidekick-booker"]


async def test_without_custom_agents_the_default_agent_is_used() -> None:
    hx = await make_harness()
    sid = await searching(hx)
    await hx.services.orchestrator.start_search(sid)
    await hx.services.orchestrator.drain()
    assert {r.agent for r in hx.h.runs} == {"h/web-surfer-flash"}
