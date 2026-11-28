"""Scripted end-to-end call through the HTTP tools: init, search, five answers, results,
confirm, booked. Runs on MemoryRepo by default. The Postgres variant is marked live and needs
DATABASE_URL; it cleans up the rows it creates.
"""

import os
import random
from collections.abc import AsyncIterator
from uuid import UUID

import httpx
import pytest

from app.config import Settings
from app.models import EventKind, SessionState
from app.repo import MemoryRepo, PgRepo, Repo
from tests.fakes import HEADERS, FakeH, Harness, app_for, make_harness

PROBLEM = "My knee has been hurting for a week"


@pytest.fixture(
    params=[
        "memory",
        pytest.param("postgres", marks=pytest.mark.live),
    ]
)
async def repo_and_phone(request: pytest.FixtureRequest) -> AsyncIterator[tuple[Repo, str]]:
    if request.param == "memory":
        yield MemoryRepo(), "+447700900123"
        return
    dsn = os.environ.get("DATABASE_URL") or Settings().database_url
    if not dsn:
        pytest.skip("DATABASE_URL is not set")
    pg = await PgRepo.connect(dsn)
    # An Ofcom drama number not used by the demo seed, so the test never collides with it.
    phone = f"+447700900{random.randint(500, 999)}"
    try:
        yield pg, phone
    finally:
        async with pg._pool.acquire() as conn:  # noqa: SLF001 - test clean-up only
            await conn.execute(
                "delete from call_sessions where profile_id in "
                "(select id from profiles where phone_e164 = $1)",
                phone,
            )
            await conn.execute("delete from profiles where phone_e164 = $1", phone)
        await pg.close()


async def tool(client: httpx.AsyncClient, name: str, **body: object) -> dict[str, object]:
    response = await client.post(f"/tools/{name}", json=body, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


async def test_scripted_call_books_an_appointment(repo_and_phone: tuple[Repo, str]) -> None:
    repo, phone = repo_and_phone
    hx: Harness = await make_harness(FakeH(), repo=repo, phone=phone)
    transport = httpx.ASGITransport(app=app_for(hx))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # init (M4 replaces this with POST /voice/init)
        session = await hx.services.machine.begin(caller_number=phone, demo=True)
        sid = str(session.id)
        assert await hx.services.machine.registration(session.id) == "true"

        decided = await tool(
            client,
            "triage",
            session_id=sid,
            caller_words=PROBLEM,
            life_threatening="no",
            needs_care_today="no",
            pharmacy_condition="no",
            needs_in_person="yes",
        )
        assert decided["outcome"] == "face_to_face", decided

        started = await tool(
            client, "start_clinic_search", session_id=sid, problem_in_her_words=PROBLEM
        )
        assert started == {"ok": True, "started": True, "clinics_being_checked": 2}

        answers = [
            ("preferred_window", "Tuesday or Wednesday morning"),
            ("visit_type", "in person"),
            ("max_travel_miles", "3"),
            ("max_price_gbp", "100"),
            ("notes_for_doctor", "It clicks when I walk"),
        ]
        for field, value in answers:
            data = await tool(client, "update_summary", session_id=sid, field=field, value=value)
            assert data["ok"] is True, data
        assert data["summary"] == (
            f"So far: {PROBLEM}, Tuesday or Wednesday morning, in person, within 3 miles, "
            "up to 100 pounds."
        )
        assert hx.h.of_kind("book_slot") == []

        await hx.services.orchestrator.drain()
        results = await tool(client, "get_clinic_results", session_id=sid)
        assert results["status"] == "ready"
        options = results["options"]
        assert isinstance(options, list)
        # Tuesday afternoon at clinic B is outside "morning", so its Wednesday slot is offered.
        assert [(o["clinic_name"], o["slot_start"]) for o in options] == [
            ("Harbourside Example Clinic", "2026-12-01T10:30:00Z"),
            ("Canal Street Example Practice", "2026-12-02T09:30:00Z"),
        ]

        # A read-back with the wrong price is refused and starts nothing.
        chosen = options[0]
        refused = await tool(
            client,
            "confirm_booking",
            session_id=sid,
            option_id=chosen["option_id"],
            slot_start=chosen["slot_start"],
            price_spoken=95,
        )
        assert refused == {"ok": False, "reason": "details_mismatch"}
        assert hx.h.of_kind("book_slot") == []

        accepted = await tool(
            client,
            "confirm_booking",
            session_id=sid,
            option_id=chosen["option_id"],
            slot_start=chosen["slot_start"],
            price_spoken=79,
        )
        assert accepted == {"ok": True, "accepted": True}
        await hx.services.orchestrator.drain()

        status = await tool(client, "get_booking_status", session_id=sid)
        assert status["status"] == "booked"
        assert status["reference"] == "MC-48213"

    stored = await repo.get_session(UUID(sid))
    assert stored is not None and stored.state == SessionState.done
    booking = await repo.get_booking_for_session(UUID(sid))
    assert booking is not None and booking.reference == "MC-48213"

    # The property from spec section 14: no book_slot run unless the session passed through
    # confirming with matching details.
    (booking_run,) = hx.h.of_kind("book_slot")
    events = await repo.list_events(UUID(sid))
    path = [
        (e.payload["from"], e.payload["to"]) for e in events if e.kind == EventKind.state_changed
    ]
    assert ("presenting", "confirming") in path
    assert path[path.index(("presenting", "confirming")) + 1] == ("confirming", "booking")
    assert path[-1] == ("booking", "done")
    assert booking_run.start_url == "https://mock.example/book.html"
    assert "Tuesday 1 December 2026 at 10:30" in booking_run.task
