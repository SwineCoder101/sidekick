"""State machine tests: every row of implementation spec section 7, and every guard."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from app.models import (
    AgentRun,
    BookingResult,
    CallSession,
    ClinicOption,
    EventKind,
    Profile,
    SessionState,
    Slot,
    SummaryField,
)
from app.repo import MemoryRepo
from app.state import UK, GuardError, GuardReason, SessionStateMachine

S = SessionState
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
SLOT = datetime(2026, 12, 1, 10, 30, tzinfo=UK)
HOST = "mock.example"
PROBLEM = "My knee has been hurting for a week"
NON_TERMINAL = {
    S.greeting,
    S.readback,
    S.searching,
    S.presenting,
    S.callback_pending,
    S.confirming,
    S.booking,
}


@dataclass
class World:
    repo: MemoryRepo
    machine: SessionStateMachine
    profile: Profile
    sid: UUID
    option: ClinicOption


async def make_world(*, consent: bool = True, registered: bool = True) -> World:
    repo = MemoryRepo()
    machine = SessionStateMachine(repo, booking_hosts={HOST}, clock=lambda: NOW)
    profile = await repo.add_profile(
        Profile(
            first_name="Margaret",
            last_name="Example",
            date_of_birth=date(1948, 3, 14),
            address="1 Example Street, London",
            postcode="E16 1AA",
            phone_e164="+447700900123",
            email="margaret@example.com",
            consent_given_at=NOW if consent else None,
        )
    )
    session = await machine.begin(
        caller_number="07700 900123" if registered else "07700 900999",
        conversation_id="conv_1",
        demo=True,
    )
    option = await repo.add_option(
        ClinicOption(
            session_id=session.id,
            generation=0,
            clinic_name="Harbourside Example Clinic",
            address="1 Example Quay, London E16 1AA",
            phone="020 7946 0101",
            booking_url=f"https://{HOST}/book.html",
            price_gbp=79,
            payment="at_visit",
            slots=[Slot(start=SLOT), Slot(start=SLOT + timedelta(hours=1))],
            distance_miles=1.2,
        )
    )
    # A fully loaded session, so that in the matrix below only the state can be wrong.
    stored = await repo.get_session(session.id)
    assert stored is not None
    stored.problem = PROBLEM
    stored.triage_outcome = "face_to_face"
    stored.chosen_option_id = option.id
    stored.confirmed_payload = {
        "option_id": str(option.id),
        "clinic_name": option.clinic_name,
        "booking_url": option.booking_url,
        "slot_start": SLOT.isoformat(),
        "price_gbp": 79,
        "payment": "at_visit",
    }
    await repo.update_session(stored)
    return World(repo=repo, machine=machine, profile=profile, sid=session.id, option=option)


async def force(w: World, state: SessionState, **fields: object) -> CallSession:
    """Test set-up only: put the stored session straight into a state."""
    session = await w.repo.get_session(w.sid)
    assert session is not None
    session.state = state
    for key, value in fields.items():
        setattr(session, key, value)
    return await w.repo.update_session(session)


async def stored(w: World) -> CallSession:
    session = await w.repo.get_session(w.sid)
    assert session is not None
    return session


async def last_event_id(w: World) -> int:
    events = await w.repo.list_events(w.sid)
    return events[-1].id if events else 0


async def add_run(w: World, *, generation: int, status: str) -> AgentRun:
    return await w.repo.add_run(
        AgentRun(
            session_id=w.sid,
            task="get_availability",
            h_session_id=f"h_{uuid4().hex[:8]}",
            status=status,
            generation=generation,
        )
    )


async def expect_guard(reason: GuardReason, call: Awaitable[object]) -> GuardError:
    with pytest.raises(GuardError) as caught:
        await call
    assert caught.value.reason == reason, caught.value
    return caught.value


# ---------------------------------------------------------------------------
# The transition table, one case per row. Each runs with otherwise valid inputs.
# ---------------------------------------------------------------------------


async def _nothing(w: World) -> None:
    return None


async def _no_options_in_current_search(w: World) -> None:
    await force(w, S.searching, search_generation=1)
    await add_run(w, generation=1, status="completed")


@dataclass
class Case:
    name: str
    sources: set[SessionState]
    target: SessionState
    run: Callable[[World], Awaitable[CallSession]]
    prepare: Callable[[World], Awaitable[None]] = field(default=_nothing)


CASES = [
    Case(
        "note_request", {S.greeting}, S.readback, lambda w: w.machine.note_request(w.sid, PROBLEM)
    ),
    Case("accept_plan", {S.readback}, S.searching, lambda w: w.machine.accept_plan(w.sid)),
    Case(
        "start_clinic_search",
        {S.greeting, S.readback},
        S.searching,
        lambda w: w.machine.start_clinic_search(w.sid, PROBLEM),
    ),
    Case("results_ready", {S.searching}, S.presenting, lambda w: w.machine.results_ready(w.sid)),
    Case(
        "no_results",
        {S.searching},
        S.presenting,
        lambda w: w.machine.no_results(w.sid),
        _no_options_in_current_search,
    ),
    Case(
        "research",
        {S.presenting, S.searching},
        S.searching,
        lambda w: w.machine.research(w.sid, SummaryField.preferred_window),
    ),
    Case(
        "await_callback",
        {S.searching},
        S.callback_pending,
        lambda w: w.machine.await_callback(w.sid),
    ),
    Case(
        "resume_callback",
        {S.callback_pending},
        S.presenting,
        lambda w: w.machine.resume_callback(w.sid, "conv_outbound_1"),
    ),
    Case("choose", {S.presenting}, S.confirming, lambda w: w.machine.choose(w.sid, w.option.id)),
    Case(
        "confirm",
        {S.confirming},
        S.booking,
        lambda w: w.machine.confirm(w.sid, option_id=w.option.id, slot_start=SLOT, price_spoken=79),
    ),
    Case(
        "confirm_booking",
        {S.presenting},
        S.booking,
        lambda w: w.machine.confirm_booking(
            w.sid, option_id=w.option.id, slot_start=SLOT, price_spoken=79
        ),
    ),
    Case(
        "booked",
        {S.booking},
        S.done,
        lambda w: w.machine.booked(w.sid, BookingResult(outcome="booked", reference="MC-48213")),
    ),
    Case(
        "booking_failed",
        {S.booking},
        S.presenting,
        lambda w: w.machine.booking_failed(w.sid, result=BookingResult(outcome="slot_gone")),
    ),
    Case("cancel", NON_TERMINAL, S.cancelled, lambda w: w.machine.cancel(w.sid)),
    Case(
        "emergency", NON_TERMINAL, S.emergency, lambda w: w.machine.emergency(w.sid, "chest pain")
    ),
]

SPEC_TABLE_ROWS = {
    "begin",
    "note_request",
    "accept_plan",
    "results_ready",
    "no_results",
    "research",
    "await_callback",
    "resume_callback",
    "choose",
    "confirm",
    "booked",
    "booking_failed",
    "cancel",
    "emergency",
}


def test_every_spec_row_is_covered() -> None:
    covered = {c.name for c in CASES} | {"begin"}  # begin has its own tests below
    assert SPEC_TABLE_ROWS <= covered


@pytest.mark.parametrize("state", list(S), ids=lambda s: s.value)
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
async def test_transition_allowed_only_from_its_sources(case: Case, state: SessionState) -> None:
    w = await make_world()
    await case.prepare(w)
    await force(w, state)
    mark = await last_event_id(w)

    if state in case.sources:
        result = await case.run(w)
        assert result.state == case.target
        assert (await stored(w)).state == case.target
        changes = [
            e
            for e in await w.repo.list_events(w.sid, after_id=mark)
            if e.kind == EventKind.state_changed
        ]
        assert changes, "every transition writes a state_changed event"
        assert changes[0].payload["from"] == state.value
        assert changes[-1].payload["to"] == case.target.value
    else:
        await expect_guard(GuardReason.wrong_state, case.run(w))
        assert (await stored(w)).state == state
        assert await w.repo.list_events(w.sid, after_id=mark) == []


async def test_unknown_session_is_rejected() -> None:
    w = await make_world()
    await expect_guard(GuardReason.unknown_session, w.machine.cancel(uuid4()))


# ---------------------------------------------------------------------------
# begin and consent
# ---------------------------------------------------------------------------


async def test_begin_links_known_caller_with_consent() -> None:
    w = await make_world()
    session = await stored(w)
    assert session.state == S.greeting
    assert session.profile_id == w.profile.id
    assert session.caller_number == "+447700900123"
    assert session.elevenlabs_conversation_id == "conv_1"
    assert await w.machine.registration(w.sid) == "true"
    first = (await w.repo.list_events(w.sid))[0]
    assert first.kind == EventKind.state_changed
    assert first.payload == {
        "transition": "begin",
        "from": None,
        "to": "greeting",
        "registered": "true",
    }


async def test_begin_unknown_caller_has_no_profile() -> None:
    w = await make_world(registered=False)
    session = await stored(w)
    assert session.profile_id is None
    assert await w.machine.registration(w.sid) == "false"


async def test_begin_without_caller_number() -> None:
    w = await make_world()
    session = await w.machine.begin(caller_number=None)
    assert session.profile_id is None
    assert await w.machine.registration(session.id) == "false"


async def test_begin_known_caller_without_consent_needs_consent() -> None:
    w = await make_world(consent=False)
    assert await w.machine.registration(w.sid) == "needs_consent"


async def test_record_consent_sets_consent_once() -> None:
    w = await make_world(consent=False)
    profile = await w.machine.record_consent(w.sid)
    assert profile.consent_given_at == NOW
    assert await w.machine.registration(w.sid) == "true"
    events = await w.repo.list_events(w.sid)
    assert events[-1].kind == EventKind.consent_recorded


async def test_record_consent_needs_a_profile() -> None:
    w = await make_world(registered=False)
    await expect_guard(GuardReason.no_profile, w.machine.record_consent(w.sid))


async def test_record_consent_rejected_after_session_ends() -> None:
    w = await make_world(consent=False)
    await force(w, S.cancelled)
    await expect_guard(GuardReason.wrong_state, w.machine.record_consent(w.sid))


# ---------------------------------------------------------------------------
# note_request, accept_plan, start_clinic_search
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("problem", ["", "   ", "\n\t"])
async def test_note_request_rejects_empty_problem(problem: str) -> None:
    w = await make_world()
    await force(w, S.greeting, problem=None)
    await expect_guard(GuardReason.empty_problem, w.machine.note_request(w.sid, problem))
    assert (await stored(w)).state == S.greeting


async def test_note_request_stores_problem_in_her_words() -> None:
    w = await make_world()
    await force(w, S.greeting, problem=None)
    session = await w.machine.note_request(w.sid, "  My knee   has been hurting ")
    assert session.problem == "My knee has been hurting"


async def test_note_request_emergency_moves_to_emergency() -> None:
    w = await make_world()
    await force(w, S.greeting, problem=None)
    error = await expect_guard(
        GuardReason.emergency, w.machine.note_request(w.sid, "I've got chest pain")
    )
    assert error.detail == "chest pain"
    session = await stored(w)
    assert session.state == S.emergency
    assert session.problem is None, "health detail of an emergency is not stored"
    kinds = [e.kind for e in await w.repo.list_events(w.sid)]
    assert EventKind.emergency in kinds


async def test_accept_plan_requires_registered_caller() -> None:
    w = await make_world(registered=False)
    await force(w, S.readback)
    await expect_guard(GuardReason.not_registered, w.machine.accept_plan(w.sid))
    assert (await stored(w)).state == S.readback


async def test_accept_plan_requires_consent() -> None:
    w = await make_world(consent=False)
    await force(w, S.readback)
    await expect_guard(GuardReason.not_registered, w.machine.accept_plan(w.sid))


async def test_accept_plan_records_readback_time() -> None:
    w = await make_world()
    await force(w, S.readback)
    session = await w.machine.accept_plan(w.sid)
    assert session.readback_accepted_at == NOW


async def test_start_clinic_search_writes_both_transitions_in_order() -> None:
    w = await make_world()
    await force(w, S.greeting, problem=None)
    mark = await last_event_id(w)
    session = await w.machine.start_clinic_search(w.sid, PROBLEM)
    assert session.problem == PROBLEM
    assert session.readback_accepted_at == NOW
    transitions = [
        e.payload["transition"]
        for e in await w.repo.list_events(w.sid, after_id=mark)
        if e.kind == EventKind.state_changed
    ]
    assert transitions == ["note_request", "accept_plan"]


async def test_start_clinic_search_unregistered_changes_nothing() -> None:
    w = await make_world(registered=False)
    await force(w, S.greeting, problem=None)
    mark = await last_event_id(w)
    await expect_guard(GuardReason.not_registered, w.machine.start_clinic_search(w.sid, PROBLEM))
    session = await stored(w)
    assert session.state == S.greeting
    assert session.problem is None
    assert await w.repo.list_events(w.sid, after_id=mark) == []


async def test_start_clinic_search_emergency_wins_even_when_unregistered() -> None:
    w = await make_world(registered=False)
    await force(w, S.greeting, problem=None)
    await expect_guard(
        GuardReason.emergency,
        w.machine.start_clinic_search(w.sid, "my husband can't breathe properly"),
    )
    assert (await stored(w)).state == S.emergency


async def test_start_clinic_search_empty_problem() -> None:
    w = await make_world()
    await force(w, S.greeting, problem=None)
    await expect_guard(GuardReason.empty_problem, w.machine.start_clinic_search(w.sid, " "))


async def test_start_clinic_search_retry_from_readback_keeps_problem() -> None:
    w = await make_world(consent=False)
    await force(w, S.greeting, problem=None)
    await w.machine.note_request(w.sid, PROBLEM)
    await expect_guard(GuardReason.not_registered, w.machine.start_clinic_search(w.sid, PROBLEM))
    await w.machine.record_consent(w.sid)
    session = await w.machine.start_clinic_search(w.sid, "")
    assert session.state == S.searching
    assert session.problem == PROBLEM


# ---------------------------------------------------------------------------
# results_ready and no_results
# ---------------------------------------------------------------------------


async def test_results_ready_ignores_stale_options() -> None:
    w = await make_world()
    await force(w, S.searching, search_generation=1)
    await expect_guard(GuardReason.no_options, w.machine.results_ready(w.sid))


async def test_results_ready_ignores_options_without_slots() -> None:
    w = await make_world()
    await force(w, S.searching, search_generation=1)
    await w.repo.add_option(
        ClinicOption(session_id=w.sid, generation=1, clinic_name="Empty", booking_url="https://x")
    )
    await expect_guard(GuardReason.no_options, w.machine.results_ready(w.sid))


async def test_results_ready_ignores_other_sessions_options() -> None:
    w = await make_world()
    other = await w.machine.begin(caller_number="07700 900123")
    await force(w, S.searching, search_generation=1)
    await w.repo.add_option(
        ClinicOption(
            session_id=other.id,
            generation=1,
            clinic_name="Elsewhere",
            booking_url="https://x",
            slots=[Slot(start=SLOT)],
        )
    )
    await expect_guard(GuardReason.no_options, w.machine.results_ready(w.sid))


async def test_no_results_waits_for_runs() -> None:
    w = await make_world()
    await force(w, S.searching, search_generation=1)
    await expect_guard(GuardReason.runs_pending, w.machine.no_results(w.sid))  # no runs yet
    await add_run(w, generation=1, status="completed")
    await add_run(w, generation=1, status="running")
    await expect_guard(GuardReason.runs_pending, w.machine.no_results(w.sid))


async def test_no_results_ignores_runs_from_older_searches() -> None:
    w = await make_world()
    await add_run(w, generation=0, status="running")
    await force(w, S.searching, search_generation=1)
    await add_run(w, generation=1, status="failed")
    session = await w.machine.no_results(w.sid)
    assert session.state == S.presenting


async def test_no_results_rejected_when_options_exist() -> None:
    w = await make_world()
    await force(w, S.searching)
    await add_run(w, generation=0, status="completed")
    await expect_guard(GuardReason.has_options, w.machine.no_results(w.sid))


# ---------------------------------------------------------------------------
# update_summary and research
# ---------------------------------------------------------------------------


async def test_research_rejects_fields_that_do_not_affect_search() -> None:
    w = await make_world()
    await force(w, S.presenting)
    for f in (SummaryField.max_price_gbp, SummaryField.notes_for_doctor):
        await expect_guard(GuardReason.not_search_relevant, w.machine.research(w.sid, f))
    assert (await stored(w)).state == S.presenting


async def test_research_starts_a_new_generation_and_drops_the_choice() -> None:
    w = await make_world()
    await force(w, S.presenting)
    session = await w.machine.research(w.sid, SummaryField.visit_type)
    assert session.search_generation == 1
    assert session.chosen_option_id is None


@pytest.mark.parametrize(
    "field",
    [SummaryField.preferred_window, SummaryField.visit_type, SummaryField.max_travel_miles],
)
@pytest.mark.parametrize("state", [S.searching, S.presenting])
async def test_changed_search_field_during_search_researches(
    field: SummaryField, state: SessionState
) -> None:
    w = await make_world()
    await force(w, state)
    value = {"preferred_window": "Tuesday morning", "visit_type": "phone", "max_travel_miles": "3"}
    update = await w.machine.update_summary(w.sid, field, value[field.value])
    assert update.changed and update.research
    assert update.session.state == S.searching
    assert update.session.search_generation == 1


async def test_same_value_again_does_not_research() -> None:
    w = await make_world()
    await force(w, S.searching, preferred_window="Tuesday morning")
    update = await w.machine.update_summary(w.sid, SummaryField.preferred_window, "Tuesday morning")
    assert not update.changed and not update.research
    assert update.session.search_generation == 0


@pytest.mark.parametrize("field", [SummaryField.max_price_gbp, SummaryField.notes_for_doctor])
async def test_other_fields_do_not_research(field: SummaryField) -> None:
    w = await make_world()
    await force(w, S.presenting)
    update = await w.machine.update_summary(w.sid, field, "80")
    assert update.changed and not update.research
    assert update.session.state == S.presenting


async def test_search_field_before_search_is_stored_without_research() -> None:
    w = await make_world()
    await force(w, S.greeting)
    update = await w.machine.update_summary(w.sid, SummaryField.visit_type, "in person")
    assert update.session.visit_type == "in_person"
    assert not update.research
    assert update.session.state == S.greeting


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        (SummaryField.max_travel_miles, "5", 5),
        (SummaryField.max_travel_miles, "about 2.5 miles", 2),
        (SummaryField.max_price_gbp, "£80", 80),
        (SummaryField.max_price_gbp, "I don't know", None),
        (SummaryField.max_price_gbp, "no limit", None),
        (SummaryField.visit_type, "In person", "in_person"),
        (SummaryField.visit_type, "telephone", "phone"),
        (
            SummaryField.preferred_window,
            "  Tuesday or  Wednesday morning ",
            "Tuesday or Wednesday morning",
        ),
    ],
)
async def test_update_summary_parses_values(
    field: SummaryField, value: str, expected: object
) -> None:
    w = await make_world()
    await force(w, S.searching)
    update = await w.machine.update_summary(w.sid, field, value)
    assert getattr(update.session, field.value) == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (SummaryField.max_travel_miles, "five"),
        (SummaryField.max_price_gbp, "eighty pounds"),
        (SummaryField.visit_type, "by carrier pigeon"),
    ],
)
async def test_update_summary_rejects_unparseable_values(field: SummaryField, value: str) -> None:
    w = await make_world()
    await force(w, S.searching)
    mark = await last_event_id(w)
    await expect_guard(GuardReason.invalid_value, w.machine.update_summary(w.sid, field, value))
    assert await w.repo.list_events(w.sid, after_id=mark) == []


async def test_update_summary_notes_emergency() -> None:
    w = await make_world()
    await force(w, S.searching)
    await expect_guard(
        GuardReason.emergency,
        w.machine.update_summary(
            w.sid, SummaryField.notes_for_doctor, "I had a bad fall yesterday"
        ),
    )
    session = await stored(w)
    assert session.state == S.emergency
    assert session.notes_for_doctor is None


async def test_update_summary_keeps_doctor_notes_out_of_events() -> None:
    w = await make_world()
    await force(w, S.searching)
    await w.machine.update_summary(w.sid, SummaryField.notes_for_doctor, "It clicks when I walk")
    event = (await w.repo.list_events(w.sid))[-1]
    assert event.kind == EventKind.summary_updated
    assert event.payload == {"field": "notes_for_doctor"}
    assert (await stored(w)).notes_for_doctor == "It clicks when I walk"


@pytest.mark.parametrize("state", [S.done, S.cancelled, S.emergency, S.failed])
async def test_update_summary_rejected_after_session_ends(state: SessionState) -> None:
    w = await make_world()
    await force(w, state)
    await expect_guard(
        GuardReason.wrong_state, w.machine.update_summary(w.sid, SummaryField.visit_type, "phone")
    )


# ---------------------------------------------------------------------------
# Callback
# ---------------------------------------------------------------------------


async def test_await_callback_sets_flag() -> None:
    w = await make_world()
    await force(w, S.searching)
    session = await w.machine.await_callback(w.sid)
    assert session.callback_requested is True


@pytest.mark.parametrize("conversation_id", ["", "   "])
async def test_resume_callback_needs_outbound_call(conversation_id: str) -> None:
    w = await make_world()
    await force(w, S.callback_pending)
    await expect_guard(
        GuardReason.no_outbound_call, w.machine.resume_callback(w.sid, conversation_id)
    )
    assert (await stored(w)).state == S.callback_pending


# ---------------------------------------------------------------------------
# choose, confirm, confirm_booking
# ---------------------------------------------------------------------------


async def test_choose_rejects_unknown_option() -> None:
    w = await make_world()
    await force(w, S.presenting)
    await expect_guard(GuardReason.unknown_option, w.machine.choose(w.sid, uuid4()))


async def test_choose_rejects_another_sessions_option() -> None:
    w = await make_world()
    other = await w.machine.begin(caller_number="07700 900123")
    foreign = await w.repo.add_option(
        ClinicOption(
            session_id=other.id,
            clinic_name="Elsewhere",
            booking_url=f"https://{HOST}/book.html",
            price_gbp=79,
            payment="at_visit",
            slots=[Slot(start=SLOT)],
        )
    )
    await force(w, S.presenting)
    await expect_guard(GuardReason.unknown_option, w.machine.choose(w.sid, foreign.id))


async def test_choose_rejects_stale_option() -> None:
    w = await make_world()
    await force(w, S.presenting, search_generation=1)
    await expect_guard(GuardReason.stale_option, w.machine.choose(w.sid, w.option.id))


async def test_choose_records_the_choice() -> None:
    w = await make_world()
    await force(w, S.presenting, chosen_option_id=None)
    session = await w.machine.choose(w.sid, w.option.id)
    assert session.chosen_option_id == w.option.id


async def _option_with(w: World, **fields: object) -> ClinicOption:
    data = w.option.model_dump()
    data.update(id=uuid4(), **fields)
    return await w.repo.add_option(ClinicOption.model_validate(data))


async def _confirm_cases(w: World) -> list[tuple[str, GuardReason, dict[str, object]]]:
    """(label, expected reason, confirm kwargs). Each breaks exactly one confirm guard."""
    gone = SLOT + timedelta(days=1)
    elsewhere = await _option_with(w, booking_url="https://real-clinic.example.co.uk/book")
    subdomain = await _option_with(w, booking_url=f"https://evil.{HOST}/book")
    userinfo = await _option_with(w, booking_url=f"https://{HOST}@attacker.example/book")
    prepay = await _option_with(w, payment="prepay")
    unpriced = await _option_with(w, price_gbp=None)
    ok = {"option_id": w.option.id, "slot_start": SLOT, "price_spoken": 79}
    return [
        ("wrong slot", GuardReason.details_mismatch, {**ok, "slot_start": gone}),
        ("wrong price", GuardReason.details_mismatch, {**ok, "price_spoken": 59}),
        ("price unknown", GuardReason.details_mismatch, {**ok, "option_id": unpriced.id}),
        ("disallowed host", GuardReason.host_not_allowed, {**ok, "option_id": elsewhere.id}),
        ("subdomain host", GuardReason.host_not_allowed, {**ok, "option_id": subdomain.id}),
        ("userinfo trick", GuardReason.host_not_allowed, {**ok, "option_id": userinfo.id}),
        ("prepay", GuardReason.prepay_not_supported, {**ok, "option_id": prepay.id}),
    ]


async def test_confirm_booking_guards_leave_state_at_presenting() -> None:
    w = await make_world()
    for label, reason, kwargs in await _confirm_cases(w):
        await force(w, S.presenting, chosen_option_id=None, confirmed_payload=None)
        mark = await last_event_id(w)
        error = await expect_guard(reason, w.machine.confirm_booking(w.sid, **kwargs))
        session = await stored(w)
        assert session.state == S.presenting, label
        assert session.chosen_option_id is None, label
        assert session.confirmed_payload is None, label
        assert await w.repo.list_events(w.sid, after_id=mark) == [], (label, error)


async def test_confirm_guards_leave_state_at_confirming() -> None:
    w = await make_world()
    for label, reason, kwargs in await _confirm_cases(w):
        await force(w, S.confirming, chosen_option_id=kwargs["option_id"])
        await expect_guard(reason, w.machine.confirm(w.sid, **kwargs))
        assert (await stored(w)).state == S.confirming, label


async def test_confirm_booking_rejects_stale_and_foreign_options() -> None:
    w = await make_world()
    await force(w, S.presenting, search_generation=1)
    await expect_guard(
        GuardReason.stale_option,
        w.machine.confirm_booking(w.sid, option_id=w.option.id, slot_start=SLOT, price_spoken=79),
    )
    await expect_guard(
        GuardReason.unknown_option,
        w.machine.confirm_booking(w.sid, option_id=uuid4(), slot_start=SLOT, price_spoken=79),
    )


async def test_confirm_rejects_option_other_than_the_chosen_one() -> None:
    w = await make_world()
    second = await _option_with(w, clinic_name="Canal Street Example Practice")
    await force(w, S.confirming, chosen_option_id=w.option.id)
    await expect_guard(
        GuardReason.details_mismatch,
        w.machine.confirm(w.sid, option_id=second.id, slot_start=SLOT, price_spoken=79),
    )


async def test_confirm_booking_accepts_same_instant_in_any_offset() -> None:
    w = await make_world()
    await force(w, S.presenting)
    naive_uk = datetime(2026, 12, 1, 10, 30)  # UK is on GMT in December
    session = await w.machine.confirm_booking(
        w.sid, option_id=w.option.id, slot_start=naive_uk, price_spoken=79.0
    )
    assert session.state == S.booking

    w = await make_world()
    await force(w, S.presenting)
    in_paris = datetime.fromisoformat("2026-12-01T11:30:00+01:00")
    session = await w.machine.confirm_booking(
        w.sid, option_id=w.option.id, slot_start=in_paris, price_spoken=79
    )
    assert session.state == S.booking


async def test_confirm_booking_records_what_was_agreed() -> None:
    w = await make_world()
    await force(w, S.presenting, chosen_option_id=None, confirmed_payload=None)
    second_slot = SLOT + timedelta(hours=1)
    mark = await last_event_id(w)
    session = await w.machine.confirm_booking(
        w.sid, option_id=w.option.id, slot_start=second_slot, price_spoken=79
    )
    assert session.chosen_option_id == w.option.id
    assert session.confirmed_at == NOW
    assert session.confirmed_payload == {
        "option_id": str(w.option.id),
        "clinic_name": "Harbourside Example Clinic",
        "booking_url": f"https://{HOST}/book.html",
        "slot_start": second_slot.isoformat(),
        "price_gbp": 79.0,
        "payment": "at_visit",
        "visit_type": "in_person",
    }
    path = [
        (e.payload["from"], e.payload["to"])
        for e in await w.repo.list_events(w.sid, after_id=mark)
        if e.kind == EventKind.state_changed
    ]
    assert path == [("presenting", "confirming"), ("confirming", "booking")]


async def test_concurrent_confirm_booking_books_once() -> None:
    w = await make_world()
    await force(w, S.presenting)

    async def attempt() -> object:
        try:
            return await w.machine.confirm_booking(
                w.sid, option_id=w.option.id, slot_start=SLOT, price_spoken=79
            )
        except GuardError as exc:
            return exc.reason

    results = await asyncio.gather(attempt(), attempt())
    assert sum(isinstance(r, CallSession) for r in results) == 1
    assert GuardReason.wrong_state in results


async def test_booking_state_is_only_reached_through_confirming() -> None:
    """The end-to-end property from spec section 14, checked at the state machine level."""
    w = await make_world()
    await force(w, S.greeting, problem=None, chosen_option_id=None, confirmed_payload=None)
    await w.machine.start_clinic_search(w.sid, PROBLEM)
    await w.machine.update_summary(w.sid, SummaryField.preferred_window, "Tuesday morning")
    # The search restarted, so the generation-0 option is stale: add one for generation 1.
    fresh = await _option_with(w, generation=1)
    await w.machine.results_ready(w.sid)
    await w.machine.confirm_booking(w.sid, option_id=fresh.id, slot_start=SLOT, price_spoken=79)
    await w.machine.booked(w.sid, BookingResult(outcome="booked", reference="MC-48213"))

    path = [
        (e.payload["from"], e.payload["to"])
        for e in await w.repo.list_events(w.sid)
        if e.kind == EventKind.state_changed
    ]
    assert path == [
        (None, "greeting"),
        ("greeting", "readback"),
        ("readback", "searching"),
        ("searching", "searching"),
        ("searching", "presenting"),
        ("presenting", "confirming"),
        ("confirming", "booking"),
        ("booking", "done"),
    ]
    for i, (_, to) in enumerate(path):
        if to == "booking":
            assert path[i - 1][1] == "confirming"


# ---------------------------------------------------------------------------
# booked and booking_failed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "result",
    [
        BookingResult(outcome="booked", reference=None),
        BookingResult(outcome="booked", reference="   "),
        BookingResult(outcome="slot_gone"),
        BookingResult(outcome="needs_payment"),
        BookingResult(outcome="form_error", reference="MC-48213"),
    ],
    ids=["no-ref", "blank-ref", "slot_gone", "needs_payment", "form_error-with-ref"],
)
async def test_booked_requires_booked_outcome_and_reference(result: BookingResult) -> None:
    w = await make_world()
    await force(w, S.booking)
    await expect_guard(GuardReason.not_booked, w.machine.booked(w.sid, result))
    assert (await stored(w)).state == S.booking
    assert await w.repo.get_booking_for_session(w.sid) is None


async def test_booked_stores_booking() -> None:
    w = await make_world()
    await force(w, S.booking)
    session = await w.machine.booked(
        w.sid, BookingResult(outcome="booked", reference=" MC-48213 ", confirmed_start=SLOT)
    )
    assert session.state == S.done
    booking = await w.repo.get_booking_for_session(w.sid)
    assert booking is not None
    assert booking.reference == "MC-48213"
    assert booking.option_id == w.option.id
    assert booking.slot_start == SLOT
    assert booking.price_gbp == 79
    kinds = [e.kind for e in await w.repo.list_events(w.sid)]
    assert EventKind.booking_confirmed in kinds


async def test_booking_failed_rejects_a_real_booking() -> None:
    w = await make_world()
    await force(w, S.booking)
    await expect_guard(
        GuardReason.booking_succeeded,
        w.machine.booking_failed(
            w.sid, result=BookingResult(outcome="booked", reference="MC-48213")
        ),
    )


@pytest.mark.parametrize(
    ("result", "error_code"),
    [
        (None, "timeout"),
        (None, "parse_error"),
        (BookingResult(outcome="booked", reference=None), None),
        (BookingResult(outcome="needs_payment"), None),
        (BookingResult(outcome="form_error", detail="Date of birth is invalid"), None),
    ],
)
async def test_booking_failed_from_failed_run_or_other_outcome(
    result: BookingResult | None, error_code: str | None
) -> None:
    w = await make_world()
    await force(w, S.booking)
    session = await w.machine.booking_failed(w.sid, result=result, error_code=error_code)
    assert session.state == S.presenting
    event = (await w.repo.list_events(w.sid))[-1]
    assert event.payload["error_code"] == error_code


# ---------------------------------------------------------------------------
# cancel and emergency
# ---------------------------------------------------------------------------


async def test_emergency_records_phrase() -> None:
    w = await make_world()
    await force(w, S.presenting)
    await w.machine.emergency(w.sid, "trouble breathing")
    events = await w.repo.list_events(w.sid)
    assert events[-2].kind == EventKind.emergency
    assert events[-2].payload == {"phrase": "trouble breathing"}
    assert events[-1].payload["to"] == "emergency"


# ---------------------------------------------------------------------------
# The decision tree's outcome gates searching and booking
# ---------------------------------------------------------------------------

NOT_FACE_TO_FACE = [
    None,
    "urgent_same_day",
    "pharmacy",
    "telephone_appointment",
    "urgent_gp_callback",
    "emergency_999",
]


@pytest.mark.parametrize("outcome", NOT_FACE_TO_FACE)
async def test_booking_is_rejected_unless_face_to_face(outcome: str | None) -> None:
    w = await make_world()
    await force(
        w, S.presenting, triage_outcome=outcome, chosen_option_id=None, confirmed_payload=None
    )
    await expect_guard(
        GuardReason.not_face_to_face,
        w.machine.confirm_booking(w.sid, option_id=w.option.id, slot_start=SLOT, price_spoken=79),
    )
    assert (await stored(w)).state == S.presenting

    await force(w, S.confirming, triage_outcome=outcome, chosen_option_id=w.option.id)
    await expect_guard(
        GuardReason.not_face_to_face,
        w.machine.confirm(w.sid, option_id=w.option.id, slot_start=SLOT, price_spoken=79),
    )


@pytest.mark.parametrize("outcome", NOT_FACE_TO_FACE)
async def test_search_is_rejected_unless_face_to_face(outcome: str | None) -> None:
    w = await make_world()
    await force(w, S.greeting, triage_outcome=outcome, problem=None)
    mark = await last_event_id(w)
    await expect_guard(GuardReason.not_face_to_face, w.machine.start_clinic_search(w.sid, PROBLEM))
    assert (await stored(w)).state == S.greeting
    assert await w.repo.list_events(w.sid, after_id=mark) == []
    await force(w, S.readback, triage_outcome=outcome)
    await expect_guard(GuardReason.not_face_to_face, w.machine.accept_plan(w.sid))


async def test_record_triage_stores_the_decision_and_sets_in_person() -> None:
    from app.triage import TriageDecision, TriageOutcome

    w = await make_world()
    await force(w, S.greeting, triage_outcome=None, visit_type=None)
    decision = TriageDecision(
        TriageOutcome.face_to_face, "q4:yes", "A GP needs to see her.", needs_taxi=True
    )
    session = await w.machine.record_triage(w.sid, decision)
    assert (session.triage_outcome, session.triage_rule, session.needs_taxi) == (
        "face_to_face",
        "q4:yes",
        True,
    )
    assert session.visit_type == "in_person" and session.state == S.greeting
    event = (await w.repo.list_events(w.sid))[-1]
    assert event.kind == EventKind.triage_decided and event.payload["outcome"] == "face_to_face"


async def test_record_triage_only_before_a_search() -> None:
    from app.triage import TriageDecision, TriageOutcome

    w = await make_world()
    await force(w, S.searching)
    await expect_guard(
        GuardReason.wrong_state,
        w.machine.record_triage(w.sid, TriageDecision(TriageOutcome.pharmacy, "x", "y")),
    )


async def test_record_travel_needs_face_to_face_and_works_after_booking() -> None:
    w = await make_world()
    await force(w, S.done)
    session = await w.machine.record_travel(w.sid, needs_taxi=True)
    assert session.needs_taxi is True and session.state == S.done
    await force(w, S.done, triage_outcome="pharmacy")
    await expect_guard(
        GuardReason.not_face_to_face, w.machine.record_travel(w.sid, needs_taxi=True)
    )


async def test_red_flag_after_triage_still_moves_to_emergency() -> None:
    w = await make_world()
    await force(w, S.presenting)  # triaged face to face, options on the table
    await expect_guard(
        GuardReason.emergency,
        w.machine.update_summary(w.sid, SummaryField.notes_for_doctor, "and now my arm is weak"),
    )
    assert (await stored(w)).state == S.emergency
