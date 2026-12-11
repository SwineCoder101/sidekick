"""The prototype integration: mock clinics, simulated agents, the prototype's voice tools, the
phone/dashboard API and email. Everything runs in-process; no network."""

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
import respx

from app.clinics import CLINICS, ClinicDirectory
from app.models import ClinicOption, EventKind, SessionState, Slot, SummaryField
from app.orchestrator import select_options
from app.seed import clinic_candidates
from app.simulated_agents import SimulatedAgents
from tests.fakes import (
    BOOKED,
    F2F_ANSWERS,
    HEADERS,
    NOW,
    Clock,
    FakeH,
    Harness,
    app_for,
    make_harness,
    make_settings,
    uk,
)

S = SessionState
CLINICS_URL = "https://mock.example/clinics"
PROBLEM = "My knee has been hurting for a week"


# ---------------------------------------------------------------------------
# Mock clinic records
# ---------------------------------------------------------------------------


def directory() -> ClinicDirectory:
    return ClinicDirectory(clock=Clock())


def test_clinic_days_skip_sunday_and_slots_are_repeatable() -> None:
    d = directory()
    days = d.days()
    assert days[0].isoformat() == "2026-11-30"  # Saturday today, Sunday closed
    assert all(day.weekday() != 6 for day in days) and len(days) == 6
    assert d.slots("harbour") == directory().slots("harbour")
    assert d.slots("harbour")


def test_clinic_booking_and_verification() -> None:
    d = directory()
    slot = d.slots("harbour")[0]
    ok, result = d.book(
        "harbour",
        {"date": slot.date, "time": slot.time, "name": "Margaret Example", "dob": "14/03/1948"},
    )
    assert ok and result["reference"].startswith("HHC-")
    assert slot not in d.slots("harbour")
    url = f"{CLINICS_URL}/harbour"
    assert d.verify(url, slot.start(), result["reference"])
    assert d.verify(url, slot.start(), result["reference"].lower())
    assert not d.verify(url, slot.start() + timedelta(minutes=15), result["reference"])
    assert not d.verify(f"{CLINICS_URL}/oldstreet", slot.start(), result["reference"])
    assert not d.verify(url, slot.start(), "HHC-NOPE00")
    assert d.verify("https://elsewhere.example/book", slot.start(), "anything")

    again, error = d.book(
        "harbour", {"date": slot.date, "time": slot.time, "name": "X", "dob": "1"}
    )
    assert not again and error["error"] == "slot_unavailable"


def test_clinic_failure_switch_takes_the_slot_once() -> None:
    d = directory()
    d.fail_next_booking = True
    slot = d.slots("shoreditch")[0]
    ok, error = d.book(
        "shoreditch", {"date": slot.date, "time": slot.time, "name": "M", "dob": "1"}
    )
    assert not ok and error["error"] == "slot_taken"
    assert not d.fail_next_booking
    assert slot not in d.slots("shoreditch")


def test_slug_for() -> None:
    assert ClinicDirectory.slug_for("https://x.example/clinics/harbour") == "harbour"
    assert ClinicDirectory.slug_for("https://x.example/clinics/harbour?x=1") == "harbour"
    assert ClinicDirectory.slug_for("https://x.example/clinics/nope") is None
    assert ClinicDirectory.slug_for("https://x.example/book.html") is None


# ---------------------------------------------------------------------------
# Simulated agents
# ---------------------------------------------------------------------------


def quick_agents(d: ClinicDirectory) -> SimulatedAgents:
    return SimulatedAgents(d, step_seconds=(0, 0), steps=(1, 1))


async def test_simulated_availability_matches_the_clinic() -> None:
    d = directory()
    agents = quick_agents(d)
    session = await agents.create_session(
        task="read",
        answer_schema={"title": "Availability"},
        max_time_s=60,
        max_steps=10,
        group_id="g",
        idempotency_key="k",
        start_url=f"{CLINICS_URL}/oldstreet",
    )
    final = await agents.wait_for_terminal(session.id, budget_s=60)
    assert final.status == "completed"
    answer = final.latest_answer
    assert answer["clinic_name"] == CLINICS["oldstreet"].name
    assert len(answer["slots"]) == len(d.slots("oldstreet"))


async def test_simulated_agent_refuses_non_mock_sites() -> None:
    agents = quick_agents(directory())
    session = await agents.create_session(
        task="read",
        answer_schema={"title": "Availability"},
        max_time_s=60,
        max_steps=10,
        group_id="g",
        idempotency_key="k",
        start_url="https://real-clinic.example.co.uk/",
    )
    final = await agents.wait_for_terminal(session.id, budget_s=60)
    assert final.status == "failed" and final.error_code == "not_a_mock_clinic"


async def test_simulated_agent_can_be_cancelled() -> None:
    agents = SimulatedAgents(directory(), step_seconds=(5, 5), steps=(3, 3))
    session = await agents.create_session(
        task="read",
        answer_schema={"title": "Availability"},
        max_time_s=60,
        max_steps=10,
        group_id="g",
        idempotency_key="k",
        start_url=f"{CLINICS_URL}/harbour",
    )
    await agents.cancel(session.id)
    final = await agents.wait_for_terminal(session.id, budget_s=60)
    assert final.status == "interrupted"


# ---------------------------------------------------------------------------
# The browser demo, end to end over HTTP
# ---------------------------------------------------------------------------


class Demo:
    def __init__(self, hx: Harness, client: httpx.AsyncClient, clinics: ClinicDirectory) -> None:
        self.hx = hx
        self.client = client
        self.clinics = clinics

    async def tool(self, name: str, **body: object) -> dict[str, object]:
        response = await self.client.post(f"/tools/{name}", json=body, headers=HEADERS)
        assert response.status_code == 200, response.text
        return response.json()

    async def api(self, path: str, body: dict[str, object] | None = None) -> dict[str, object]:
        if body is None and path in ("/api/state", "/api/config"):
            response = await self.client.get(path)
        else:
            response = await self.client.post(path, json=body or {})
        assert response.status_code == 200, response.text
        return response.json()

    async def say(self, text: str) -> None:
        await self.api("/api/transcript", {"source": "user", "message": text})

    async def drain(self) -> None:
        await self.hx.services.orchestrator.drain()

    async def session_state(self) -> SessionState:
        sid = self.hx.services.current_session_id
        assert sid is not None
        session = await self.hx.repo.get_session(sid)
        assert session is not None
        return session.state


async def make_demo(
    h: object | None = None, *, only: list[str] | None = None, **settings: object
) -> AsyncIterator[Demo]:
    clinics = directory()
    values: dict[str, object] = {"mock_clinic_url": CLINICS_URL, **settings}
    candidates = clinic_candidates(make_settings(**values))
    if only is not None:
        candidates = [c for c in candidates if c.url.rsplit("/", 1)[-1] in only]
    hx = await make_harness(
        h if h is not None else quick_agents(clinics),  # type: ignore[arg-type]
        clinics=clinics,
        candidates=candidates,
        research_when_needed=True,
        **values,
    )
    hx.services.agents_simulated = True
    transport = httpx.ASGITransport(app=app_for(hx))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield Demo(hx, client, clinics)
    await hx.services.orchestrator.shutdown()


@pytest.fixture
async def demo() -> AsyncIterator[Demo]:
    async for value in make_demo():
        yield value


async def start_call(demo: Demo) -> None:
    """A new browser call, screened by the decision tree as face to face."""
    await demo.api("/api/call/start")
    decided = await demo.tool("triage", caller_words=PROBLEM, **F2F_ANSWERS)
    assert decided["outcome"] == "face_to_face", decided


async def to_options(demo: Demo, **request: object) -> list[dict[str, object]]:
    await start_call(demo)
    started = await demo.tool("start_search", problem=PROBLEM)
    assert started["status"] == "searching" and started["clinics_being_checked"] == 3
    if request:
        saved = await demo.tool("update_request", **request)
        assert saved["status"] == "saved", saved
    await demo.drain()
    options = await demo.tool("get_options")
    assert options["status"] == "ready", options
    rows = options["options"]
    assert isinstance(rows, list)
    return rows


async def test_full_browser_call_books_and_verifies(demo: Demo) -> None:
    config = await demo.api("/api/config")
    assert config["caller_name"] == "Margaret"

    rows = await to_options(
        demo,
        preferred_days="Tuesday, Wednesday",
        time_of_day="morning",
        visit_type="in_person",
        max_distance_miles=2,
        max_price=100,
    )
    assert 1 <= len(rows) <= 3
    assert all(r["day_text"].startswith(("Tuesday", "Wednesday")) for r in rows)
    assert all(r["time_text"].endswith("am") for r in rows)
    assert rows[0]["say"].startswith("Option 1: ")

    prepared = await demo.tool("prepare_booking", option_number=1)
    assert prepared["status"] == "awaiting_yes"
    assert prepared["read_back"].endswith("Shall I book it?")

    # With a live transcript, the caller's own spoken yes is required.
    await demo.say("Hmm, let me think")
    blocked = await demo.tool(
        "book", confirmation_id=prepared["confirmation_id"], caller_said="yes"
    )
    assert blocked["status"] == "blocked"
    await demo.say("Yes please, book it")
    booking = await demo.tool(
        "book", confirmation_id=prepared["confirmation_id"], caller_said="yes"
    )
    assert booking["status"] == "booking"
    assert (await demo.tool("check_booking"))["status"] in ("booking", "success")

    await demo.drain()
    done = await demo.tool("check_booking")
    assert done["status"] == "success", done
    reference = str(done["reference"])
    assert reference in demo.clinics.bookings  # the clinic really holds it
    assert "Her reference is" in str(done["instruction"])
    assert await demo.session_state() == S.done

    state = await demo.api("/api/state")
    assert state["booking"]["status"] == "success"
    assert state["booking"]["reference"] == reference
    assert [m["who"] for m in state["transcript"]] == ["user", "user"]
    assert len(state["emails"]) == 2  # Margaret and Sarah, logged without a Resend key
    assert {e["status"] for e in state["emails"]} == {"in demo mailbox"}
    assert len(state["agents"]) == 4  # three searches and one booking
    assert state["mode"] == "fake"


async def test_book_without_transcript_needs_a_yes_in_caller_said(demo: Demo) -> None:
    await to_options(demo)
    prepared = await demo.tool("prepare_booking", option_number=2)
    no = await demo.tool(
        "book", confirmation_id=prepared["confirmation_id"], caller_said="no, wait"
    )
    assert no["status"] == "blocked"
    wrong = await demo.tool("book", confirmation_id="nope", caller_said="yes")
    assert wrong["status"] == "blocked"
    ok = await demo.tool(
        "book", confirmation_id=prepared["confirmation_id"], caller_said="Yes, book it"
    )
    assert ok["status"] == "booking"
    await demo.drain()
    assert (await demo.tool("check_booking"))["status"] == "success"


async def test_failure_switch_then_next_option(demo: Demo) -> None:
    rows = await to_options(demo)
    await demo.api("/api/flags", {"fail_next_booking": True})
    prepared = await demo.tool("prepare_booking", option_number=1)
    await demo.tool("book", confirmation_id=prepared["confirmation_id"], caller_said="yes")
    await demo.drain()
    failed = await demo.tool("check_booking")
    assert failed["status"] == "failed"
    assert "Nothing was booked" in str(failed["instruction"])
    assert await demo.session_state() == S.presenting

    again = await demo.tool("get_options")
    first_before = (rows[0]["clinic_name"], rows[0]["day_text"], rows[0]["time_text"])
    assert first_before not in [
        (o["clinic_name"], o["day_text"], o["time_text"]) for o in again["options"]
    ]


async def test_spoken_emergency_stops_everything(demo: Demo) -> None:
    await start_call(demo)
    await demo.tool("start_search", problem=PROBLEM)
    await demo.say("Oh, I've got a terrible chest pain")
    await demo.drain()
    assert await demo.session_state() == S.emergency
    state = await demo.api("/api/state")
    assert state["alerts"] and "chest pain" in state["alerts"][0]["text"]
    assert [e["to"] for e in state["emails"]] == ["sarah@example.com"]


async def test_spoken_stop_blocks_booking(demo: Demo) -> None:
    await to_options(demo)
    prepared = await demo.tool("prepare_booking", option_number=1)
    await demo.say("Stop, please")
    assert await demo.session_state() == S.cancelled
    blocked = await demo.tool(
        "book", confirmation_id=prepared["confirmation_id"], caller_said="yes"
    )
    assert blocked["status"] == "blocked"
    assert (await demo.api("/api/state"))["stopped"] is True


async def test_stop_after_booking_does_not_say_nothing_was_booked(demo: Demo) -> None:
    await to_options(demo)
    prepared = await demo.tool("prepare_booking", option_number=1)
    await demo.tool("book", confirmation_id=prepared["confirmation_id"], caller_said="yes")
    await demo.drain()
    assert (await demo.tool("stop"))["status"] == "already_booked"


async def test_tools_need_the_secret(demo: Demo) -> None:
    for name in (
        "start_search",
        "update_request",
        "get_options",
        "prepare_booking",
        "book",
        "check_booking",
        "stop",
        "emergency",
    ):
        response = await demo.client.post(f"/tools/{name}", json={})
        assert response.status_code == 401, name


async def test_update_request_merges_days_and_time(demo: Demo) -> None:
    await demo.api("/api/call/start")
    await demo.tool("update_request", preferred_days=["Tuesday", "thurs"])
    saved = await demo.tool("update_request", time_of_day="afternoon")
    assert "Tuesday or Thursday afternoon" in str(saved["summary"])
    saved = await demo.tool("update_request", max_price="eighty")
    assert saved["status"] == "error"


async def test_nothing_fits_offers_the_earliest_times(demo: Demo) -> None:
    rows = await to_options(demo, preferred_days="Sunday")  # clinics are closed on Sundays
    assert rows
    state = await demo.api("/api/state")
    assert state["options"]


async def test_new_call_stops_the_previous_one(demo: Demo) -> None:
    await demo.api("/api/call/start")
    first = demo.hx.services.current_session_id
    await demo.tool("start_search", problem=PROBLEM)
    await demo.api("/api/call/start")
    assert demo.hx.services.current_session_id != first
    old = await demo.hx.repo.get_session(first)  # type: ignore[arg-type]
    assert old is not None and old.state == S.cancelled
    await demo.drain()


async def test_reset_clears_the_call_and_clinic_records(demo: Demo) -> None:
    await to_options(demo)
    prepared = await demo.tool("prepare_booking", option_number=1)
    await demo.tool("book", confirmation_id=prepared["confirmation_id"], caller_said="yes")
    await demo.drain()
    assert demo.clinics.bookings
    await demo.api("/api/reset")
    state = await demo.api("/api/state")
    assert state["call_id"] is None and not demo.clinics.bookings


async def test_demo_routes_are_hidden_outside_demo_mode() -> None:
    async for demo in make_demo(demo_mode=False):
        for path in ("/api/state", "/phone", "/chat", "/dashboard", "/api/config"):
            assert (await demo.client.get(path)).status_code == 404, path
        assert (await demo.client.post("/api/transcript", json={})).status_code == 404


async def test_pages_and_clinic_api_are_served(demo: Demo) -> None:
    for path in (
        "/phone",
        "/chat",
        "/dashboard",
        "/clinics/harbour",
        "/clinics/oldstreet",
        "/clinics/shoreditch",
    ):
        response = await demo.client.get(path)
        assert response.status_code == 200 and "<html" in response.text.lower(), path
    assert (await demo.client.get("/clinics/nope")).status_code == 404
    chat = await demo.client.get("/chat")
    assert 'id="compose"' in chat.text and chat.headers["cache-control"] == "no-store"
    info = (await demo.client.get("/api/clinic/harbour/info")).json()
    assert info["name"] == "Harbour Health Clinic" and info["slots"]
    bad = await demo.client.post(
        "/api/clinic/harbour/book", json={"date": "2000-01-01", "time": "09:00"}
    )
    assert bad.status_code == 409


# ---------------------------------------------------------------------------
# Reference verification with a (fake) H agent that lies
# ---------------------------------------------------------------------------


def lying_availability(start_url: str | None) -> object:
    slug = ClinicDirectory.slug_for(start_url or "") or "harbour"
    slot = directory().slots(slug)[0]
    return {
        "clinic_name": CLINICS[slug].name,
        "booking_url": start_url,
        "price_gbp": CLINICS[slug].price,
        "payment": "at_visit",
        "slots": [{"start": slot.start().isoformat(), "type": "in_person"}],
    }


async def test_reference_not_in_clinic_records_is_not_a_booking() -> None:
    fake = FakeH(availability=lying_availability, booking={**BOOKED, "reference": "HHC-MADEUP"})
    async for demo in make_demo(fake):
        await to_options(demo)
        prepared = await demo.tool("prepare_booking", option_number=1)
        await demo.tool("book", confirmation_id=prepared["confirmation_id"], caller_said="yes")
        await demo.drain()
        result = await demo.tool("check_booking")
        assert result["status"] == "failed"
        assert await demo.session_state() == S.presenting
        runs = await demo.hx.repo.list_runs(demo.hx.services.current_session_id)  # type: ignore[arg-type]
        assert [r.error_code for r in runs if r.task == "book_slot"] == ["reference_not_verified"]


# ---------------------------------------------------------------------------
# Re-search policy
# ---------------------------------------------------------------------------


async def test_answers_inside_the_searched_window_do_not_research(demo: Demo) -> None:
    await start_call(demo)
    await demo.tool("start_search", problem=PROBLEM)
    saved = await demo.tool(
        "update_request",
        preferred_days="Friday",
        time_of_day="morning",
        visit_type="phone",
        max_distance_miles=1,
    )
    assert saved["searching_again"] is False
    await demo.drain()
    assert len(demo.hx.services.orchestrator._candidates) == 3  # noqa: SLF001
    runs = await demo.hx.repo.list_runs(demo.hx.services.current_session_id)  # type: ignore[arg-type]
    assert len(runs) == 3


async def test_window_outside_the_search_researches() -> None:
    async for demo in make_demo():
        await start_call(demo)
        await demo.tool("start_search", problem=PROBLEM)
        sid = demo.hx.services.current_session_id
        assert sid is not None
        session = await demo.hx.repo.get_session(sid)
        assert session is not None
        orch = demo.hx.services.orchestrator
        assert not await orch.needs_research(session, SummaryField.visit_type)
        # Pretend the search only covered today, then ask for next week.
        await demo.hx.repo.add_event(
            sid,
            EventKind.search_started,
            {"generation": 0, "start": "2026-11-28", "end": "2026-11-28", "clinics": 3},
        )
        session.preferred_window = "next week"
        assert await orch.needs_research(session, SummaryField.preferred_window)
        await demo.drain()


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------


@respx.mock
async def test_confirmation_email_goes_through_resend_with_reason_for_caller_only() -> None:
    route = respx.post("https://api.resend.com/emails").mock(
        return_value=httpx.Response(200, json={"id": "email_1"})
    )
    async for demo in make_demo(resend_api_key="re_test", email_from="Sidekick <test@example.com>"):
        await to_options(demo)
        prepared = await demo.tool("prepare_booking", option_number=1)
        await demo.tool("book", confirmation_id=prepared["confirmation_id"], caller_said="yes")
        await demo.drain()
        assert route.call_count == 2
        bodies = [json.loads(call.request.content) for call in route.calls]
        by_to = {b["to"][0]: b for b in bodies}
        assert set(by_to) == {"margaret@example.com", "sarah@example.com"}
        assert all(b["from"] == "Sidekick <test@example.com>" for b in bodies)
        assert PROBLEM in by_to["margaret@example.com"]["text"]
        assert PROBLEM not in by_to["sarah@example.com"]["text"]
        assert route.calls[0].request.headers["Authorization"] == "Bearer re_test"
        state = await demo.api("/api/state")
        assert {e["status"] for e in state["emails"]} == {"sent"}


@respx.mock
async def test_email_failure_never_breaks_the_booking() -> None:
    respx.post("https://api.resend.com/emails").mock(return_value=httpx.Response(500))
    async for demo in make_demo(resend_api_key="re_test"):
        await to_options(demo)
        prepared = await demo.tool("prepare_booking", option_number=1)
        await demo.tool("book", confirmation_id=prepared["confirmation_id"], caller_said="yes")
        await demo.drain()
        assert (await demo.tool("check_booking"))["status"] == "success"
        state = await demo.api("/api/state")
        assert {e["status"] for e in state["emails"]} == {"failed (500)"}


# ---------------------------------------------------------------------------
# Phone or in person: the decision table (preference and what clinics offer, never symptoms)
# ---------------------------------------------------------------------------


def test_clinics_offer_phone_slots_with_their_own_price() -> None:
    d = directory()
    phone = d.slots("harbour", "phone")
    assert phone and all(s.type == "phone" for s in phone)
    assert d.slots("oldstreet", "phone") == []
    info = d.info("harbour", "phone")
    assert info["price"] == 49 and "examine" in str(info["phone_note"])
    assert [t["type"] for t in info["types"]] == ["in_person", "phone"]
    assert d.info("oldstreet", "phone")["type"] == "in_person"  # not offered: falls back
    slot = phone[0]
    ok, result = d.book(
        "harbour", {"date": slot.date, "time": slot.time, "type": "phone", "name": "M", "dob": "1"}
    )
    assert ok and d.bookings[result["reference"]].type == "phone"


async def test_row1_stated_in_person_offers_only_in_person(demo: Demo) -> None:
    rows = await to_options(demo, visit_type="in_person")
    assert rows and {r["visit_type"] for r in rows} == {"in_person"}
    assert all(", in person, " in str(r["say"]) for r in rows)


async def test_row2_stated_phone_offers_only_phone_and_books_a_phone_slot(demo: Demo) -> None:
    rows = await to_options(demo, visit_type="phone")
    assert rows and {r["visit_type"] for r in rows} == {"phone"}
    assert {r["clinic_name"] for r in rows} <= {"Harbour Health Clinic", "Shoreditch GP Rooms"}
    assert {r["price"] for r in rows} <= {49, 45}
    assert all(", by phone, " in str(r["say"]) and r["clinic_note"] for r in rows)

    prepared = await demo.tool("prepare_booking", option_number=1)
    assert ", a phone appointment, " in str(prepared["read_back"])
    await demo.tool("book", confirmation_id=prepared["confirmation_id"], caller_said="yes")
    await demo.drain()
    done = await demo.tool("check_booking")
    assert done["status"] == "success"
    assert demo.clinics.bookings[str(done["reference"])].type == "phone"


async def test_row3_no_preference_offers_both_types(demo: Demo) -> None:
    await demo.api("/api/call/start")
    saved = await demo.tool("update_request", visit_type="either")
    assert saved["status"] == "saved"
    sid = demo.hx.services.current_session_id
    assert sid is not None
    session = await demo.hx.repo.get_session(sid)
    assert session is not None and session.visit_type is None

    in_person = ClinicOption(
        session_id=sid,
        clinic_name="Harbour Health Clinic",
        booking_url=f"{CLINICS_URL}/harbour",
        price_gbp=79,
        payment="at_visit",
        visit_type="in_person",
        slots=[Slot(start=uk(2026, 12, 1, 9))],
    )
    phone = in_person.model_copy(
        update={
            "id": uuid4(),
            "visit_type": "phone",
            "price_gbp": 49,
            "slots": [Slot(start=uk(2026, 12, 1, 12), type="phone")],
        }
    )
    picks = select_options(session, [in_person, phone], demo=True, now=NOW)
    assert [(p.option.visit_type, p.option.price_gbp) for p in picks] == [
        ("in_person", 79),
        ("phone", 49),
    ]
    session.visit_type = "phone"
    assert [
        p.option.visit_type for p in select_options(session, [in_person, phone], demo=True, now=NOW)
    ] == ["phone"]


async def test_row4_preferred_type_unavailable_offers_the_other_type() -> None:
    async for demo in make_demo(only=["oldstreet"]):  # in person only
        await start_call(demo)
        await demo.tool("start_search", problem=PROBLEM)
        await demo.tool("update_request", visit_type="phone")
        await demo.drain()
        result = await demo.tool("get_options")
        assert result["status"] == "ready"
        assert result["preferences_relaxed"] == ["type"]
        assert "no appointments by phone" in str(result["instruction"])
        assert {o["visit_type"] for o in result["options"]} == {"in_person"}


async def test_row5_clinic_note_is_read_word_for_word(demo: Demo) -> None:
    await start_call(demo)
    await demo.tool("start_search", problem=PROBLEM)
    await demo.tool("update_request", visit_type="phone")
    await demo.drain()
    result = await demo.tool("get_options")
    harbour = [o for o in result["options"] if o["clinic_name"] == "Harbour Health Clinic"]
    assert harbour and harbour[0]["clinic_note"] == CLINICS["harbour"].phone_note
    assert "clinic_note" in str(result["instruction"])
    assert "add nothing of your own" in str(result["instruction"])


# ---------------------------------------------------------------------------
# POST /tools/triage: the call decision tree through the voice tool
# ---------------------------------------------------------------------------


async def triage_call(demo: Demo, words: str, **given: str) -> dict[str, object]:
    await demo.api("/api/call/start")
    return await demo.tool("triage", caller_words=words, **given)


async def test_triage_needs_the_secret(demo: Demo) -> None:
    response = await demo.client.post("/tools/triage", json={"caller_words": "hello"})
    assert response.status_code == 401
    wrong = await demo.client.post(
        "/tools/triage", json={"caller_words": "hello"}, headers={"X-Sidekick-Secret": "nope"}
    )
    assert wrong.status_code == 401


async def test_triage_face_to_face_hands_over_to_search(demo: Demo) -> None:
    result = await triage_call(demo, PROBLEM, **F2F_ANSWERS)
    assert result["status"] == "decided"
    assert result["outcome"] == "face_to_face" and result["matched_rule"] == "q4:yes"
    assert result["say"] == "A GP should see you in person. I can look for an appointment for you."
    assert "start_search" in str(result["instruction"])
    started = await demo.tool("start_search", problem=PROBLEM)
    assert started["status"] == "searching"
    await demo.drain()
    state = await demo.api("/api/state")
    assert state["triage"] == {
        "outcome": "face_to_face",
        "matched_rule": "q4:yes",
        "reason": "A GP needs to see her in person.",
        "needs_taxi": False,
    }


@pytest.mark.parametrize(
    ("words", "given", "outcome", "say_has"),
    [
        (
            "I think my wrist might be broken",
            {"life_threatening": "no"},
            "urgent_same_day",
            "NHS 111",
        ),
        (
            "I have a sore throat",
            {**F2F_ANSWERS, "pharmacy_condition": "yes"},
            "pharmacy",
            "pharmacist",
        ),
        (
            "I need a repeat prescription",
            {**F2F_ANSWERS, "needs_in_person": "no"},
            "telephone_appointment",
            "telephone appointment",
        ),
        (
            "I feel a bit strange",
            {"life_threatening": "unsure"},
            "urgent_gp_callback",
            "urgent call back",
        ),
    ],
)
async def test_triage_other_outcomes_say_where_to_go_and_start_nothing(
    demo: Demo, words: str, given: dict[str, str], outcome: str, say_has: str
) -> None:
    result = await triage_call(demo, words, **given)
    assert result["outcome"] == outcome, result
    assert say_has in str(result["say"])
    assert "Do not search or book" in str(result["instruction"])
    await demo.drain()
    sid = demo.hx.services.current_session_id
    assert sid is not None
    assert await demo.hx.repo.list_runs(sid) == []  # no H agents started

    refused = await demo.tool("start_search", problem=words)
    assert refused["status"] == "not_face_to_face"
    await demo.drain()
    assert await demo.hx.repo.list_runs(sid) == []

    events = await demo.hx.repo.list_events(sid)
    wrap = [e for e in events if e.kind == EventKind.wrap_up]
    assert len(wrap) == 1
    assert wrap[0].payload["outcome"] == outcome
    assert wrap[0].payload["reason"]
    assert "chest pain" in wrap[0].payload["red_flags_checked"]
    state = await demo.api("/api/state")
    assert state["triage"]["outcome"] == outcome
    # Next-steps email to Margaret, and to Sarah because consent is recorded.
    assert sorted(e["to"] for e in state["emails"]) == ["margaret@example.com", "sarah@example.com"]


async def test_triage_emergency_uses_the_existing_emergency_path(demo: Demo) -> None:
    result = await triage_call(demo, "My husband has collapsed", life_threatening="no")
    assert result["outcome"] == "emergency_999"
    assert "999" in str(result["say"]) and "999" in str(result["instruction"])
    await demo.drain()
    assert await demo.session_state() == S.emergency
    state = await demo.api("/api/state")
    assert state["alerts"]  # the existing emergency alert
    assert [e["to"] for e in state["emails"]] == ["sarah@example.com"]
    events = await demo.hx.repo.list_events(demo.hx.services.current_session_id)  # type: ignore[arg-type]
    assert [e.payload["outcome"] for e in events if e.kind == EventKind.wrap_up] == [
        "emergency_999"
    ]


async def test_red_flag_later_in_the_call_still_goes_to_999(demo: Demo) -> None:
    await to_options(demo)
    await demo.say("Oh dear, my arm has gone weak")
    await demo.drain()
    assert await demo.session_state() == S.emergency
    # And through the tool, after the screening is done:
    async for other in make_demo():
        await start_call(other)
        await other.tool("start_search", problem=PROBLEM)
        result = await other.tool("triage", caller_words="I am having a seizure")
        assert result["status"] == "emergency"
        await other.drain()
        assert await other.session_state() == S.emergency


async def test_unknown_answers_escalate(demo: Demo) -> None:
    result = await triage_call(demo, PROBLEM, life_threatening="banana")
    assert result["outcome"] == "urgent_gp_callback"


async def test_taxi_question_after_booking_is_recorded_not_booked(demo: Demo) -> None:
    await to_options(demo)
    prepared = await demo.tool("prepare_booking", option_number=1)
    await demo.tool("book", confirmation_id=prepared["confirmation_id"], caller_said="yes")
    await demo.drain()
    booked = await demo.tool("check_booking")
    assert "can_travel_alone" in str(booked["instruction"])

    saved = await demo.tool("triage", can_travel_alone="no")
    assert saved["status"] == "travel_saved" and saved["needs_taxi"] is True
    assert "taxi" in str(saved["say"])
    state = await demo.api("/api/state")
    assert state["triage"]["needs_taxi"] is True
    assert len(state["agents"]) == 4  # nothing new was started for the taxi
    events = await demo.hx.repo.list_events(demo.hx.services.current_session_id)  # type: ignore[arg-type]
    wrap = [e for e in events if e.kind == EventKind.wrap_up]
    assert len(wrap) == 1 and wrap[0].payload["outcome"] == "face_to_face"
    assert wrap[0].payload["reference"]


async def test_triage_takes_an_explicit_session_id(demo: Demo) -> None:
    session = await demo.hx.services.machine.begin(caller_number="07700 900123", demo=True)
    result = await demo.tool(
        "triage", session_id=str(session.id), caller_words=PROBLEM, **F2F_ANSWERS
    )
    assert result["outcome"] == "face_to_face"
    stored = await demo.hx.repo.get_session(session.id)
    assert stored is not None and stored.triage_outcome == "face_to_face"


async def test_demo_mailbox_receives_every_email(demo: Demo) -> None:
    await to_options(demo)
    prepared = await demo.tool("prepare_booking", option_number=1)
    await demo.tool("book", confirmation_id=prepared["confirmation_id"], caller_said="yes")
    await demo.drain()
    page = await demo.client.get("/mail")
    assert page.status_code == 200 and "mailbox" in page.text.lower()
    mail = (await demo.client.get("/api/mail")).json()["emails"]
    by_to = {m["to"]: m for m in mail}
    assert set(by_to) == {"margaret@example.com", "sarah@example.com"}
    assert all(m["status"] == "in demo mailbox" for m in mail)
    assert PROBLEM in by_to["margaret@example.com"]["text"]
    assert PROBLEM not in by_to["sarah@example.com"]["text"]
    await demo.api("/api/reset")
    assert (await demo.client.get("/api/mail")).json()["emails"] == []


async def test_demo_mailbox_is_hidden_outside_demo_mode() -> None:
    async for demo in make_demo(demo_mode=False):
        assert (await demo.client.get("/mail")).status_code == 404
        assert (await demo.client.get("/api/mail")).status_code == 404
