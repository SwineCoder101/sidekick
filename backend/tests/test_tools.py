"""Contract tests for /tools/* and /profiles (implementation spec section 8). No network."""

import asyncio
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import httpx
import pytest

from app.models import SessionState
from tests.fakes import BOOKED, FACE_TO_FACE, HEADERS, FakeH, Harness, app_for, make_harness

S = SessionState
PROBLEM = "My knee has been hurting for a week"

TOOL_ROUTES = [
    "start_clinic_search",
    "update_summary",
    "get_clinic_results",
    "request_callback",
    "confirm_booking",
    "get_booking_status",
    "flag_emergency",
    "cancel",
]


class Api:
    def __init__(self, hx: Harness, client: httpx.AsyncClient) -> None:
        self.hx = hx
        self.client = client

    async def tool(self, name: str, **body: object) -> dict[str, object]:
        response = await self.client.post(f"/tools/{name}", json=body, headers=HEADERS)
        assert response.status_code == 200, response.text
        data = response.json()
        assert "ok" in data
        return data

    async def begin(self, caller: str = "07700 900123") -> str:
        session = await self.hx.services.machine.begin(caller_number=caller, demo=True)
        await self.hx.services.machine.record_triage(session.id, FACE_TO_FACE)
        return str(session.id)

    async def state(self, session_id: str) -> SessionState:
        session = await self.hx.repo.get_session(UUID(session_id))
        assert session is not None
        return session.state

    async def drain(self) -> None:
        await self.hx.services.orchestrator.drain()

    async def to_presenting(self) -> str:
        sid = await self.begin()
        await self.tool("start_clinic_search", session_id=sid, problem_in_her_words=PROBLEM)
        await self.drain()
        return sid


async def make_api(h: FakeH | None = None, **kw: object) -> AsyncIterator[Api]:
    hx = await make_harness(h, **kw)
    transport = httpx.ASGITransport(app=app_for(hx))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield Api(hx, client)
    await hx.services.orchestrator.shutdown()


@pytest.fixture
async def api() -> AsyncIterator[Api]:
    async for value in make_api():
        yield value


@pytest.fixture
async def manual_api() -> AsyncIterator[Api]:
    async for value in make_api(FakeH(auto=False)):
        yield value


# ---------------------------------------------------------------------------
# Authentication and malformed requests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", TOOL_ROUTES)
@pytest.mark.parametrize("headers", [{}, {"X-Sidekick-Secret": "wrong"}], ids=["missing", "wrong"])
async def test_tools_need_the_shared_secret(api: Api, route: str, headers: dict[str, str]) -> None:
    response = await api.client.post(f"/tools/{route}", json={"session_id": "x"}, headers=headers)
    assert response.status_code == 401


async def test_no_configured_secret_rejects_everything() -> None:
    async for api in make_api(tool_shared_secret=None):
        response = await api.client.post(
            "/tools/cancel", json={}, headers={"X-Sidekick-Secret": ""}
        )
        assert response.status_code == 401


async def test_body_that_is_not_json(api: Api) -> None:
    response = await api.client.post("/tools/cancel", content=b"not json", headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["reason"] == "bad_request"


async def test_body_missing_a_field(api: Api) -> None:
    sid = await api.to_presenting()
    data = await api.tool("confirm_booking", session_id=sid, option_id=str(uuid4()))
    assert data == {
        "ok": False,
        "reason": "bad_request",
        "detail": "check price_spoken, slot_start",
    }


async def test_unknown_session_with_nothing_open(api: Api) -> None:
    data = await api.tool("cancel", session_id=str(uuid4()))
    assert data == {"ok": False, "reason": "unknown_session"}


@pytest.mark.parametrize("bad", [None, "", "{{session_id}}", "not-a-uuid", str(uuid4())])
async def test_malformed_session_id_falls_back_to_the_single_open_session(
    api: Api, bad: str | None
) -> None:
    sid = await api.begin()
    body: dict[str, object] = {"problem_in_her_words": PROBLEM}
    if bad is not None:
        body["session_id"] = bad
    data = await api.tool("start_clinic_search", **body)
    assert data["ok"] is True
    assert await api.state(sid) == S.searching


async def test_no_fallback_when_several_sessions_are_open(api: Api) -> None:
    await api.begin()
    await api.begin()
    data = await api.tool("start_clinic_search", session_id="nope", problem_in_her_words=PROBLEM)
    assert data == {"ok": False, "reason": "unknown_session"}


# ---------------------------------------------------------------------------
# start_clinic_search
# ---------------------------------------------------------------------------


async def test_start_clinic_search(api: Api) -> None:
    sid = await api.begin()
    data = await api.tool("start_clinic_search", session_id=sid, problem_in_her_words=PROBLEM)
    assert data == {"ok": True, "started": True, "clinics_being_checked": 2}
    await api.drain()
    assert len(api.hx.h.of_kind("get_availability")) == 2


async def test_start_clinic_search_twice_is_wrong_state(api: Api) -> None:
    sid = await api.begin()
    await api.tool("start_clinic_search", session_id=sid, problem_in_her_words=PROBLEM)
    data = await api.tool("start_clinic_search", session_id=sid, problem_in_her_words=PROBLEM)
    assert data == {"ok": False, "reason": "wrong_state"}
    await api.drain()
    assert len(api.hx.h.runs) == 2


async def test_start_clinic_search_emergency(api: Api) -> None:
    sid = await api.begin()
    data = await api.tool(
        "start_clinic_search", session_id=sid, problem_in_her_words="I have chest pain"
    )
    assert data == {
        "ok": False,
        "reason": "emergency",
        "say": "This sounds urgent. Please hang up and call 999 now.",
    }
    assert await api.state(sid) == S.emergency
    await api.drain()
    assert api.hx.h.runs == []


async def test_start_clinic_search_unknown_caller(api: Api) -> None:
    sid = await api.begin(caller="07700 900999")
    data = await api.tool("start_clinic_search", session_id=sid, problem_in_her_words=PROBLEM)
    assert data == {"ok": False, "reason": "not_registered"}
    await api.drain()
    assert api.hx.h.runs == []


# ---------------------------------------------------------------------------
# update_summary
# ---------------------------------------------------------------------------


async def test_update_summary_before_search(api: Api) -> None:
    sid = await api.begin()
    data = await api.tool("update_summary", session_id=sid, field="visit_type", value="in person")
    assert data == {"ok": True, "summary": "So far: in person.", "research": False}


async def test_update_summary_researches_during_search(api: Api) -> None:
    sid = await api.to_presenting()
    data = await api.tool(
        "update_summary", session_id=sid, field="preferred_window", value="Wednesday morning"
    )
    assert data["ok"] is True and data["research"] is True
    # Triaged face to face, so the visit type is in person.
    assert data["summary"] == f"So far: {PROBLEM}, Wednesday morning, in person."
    await api.drain()
    assert len(api.hx.h.of_kind("get_availability")) == 4


async def test_update_summary_consent(api: Api) -> None:
    async for api in make_api(consent=False):
        sid = await api.begin()
        assert await api.hx.services.machine.registration(UUID(sid)) == "needs_consent"
        data = await api.tool("update_summary", session_id=sid, field="consent", value="yes")
        assert data["ok"] is True
        assert await api.hx.services.machine.registration(UUID(sid)) == "true"
        refused = await api.tool("update_summary", session_id=sid, field="consent", value="no")
        assert refused == {"ok": False, "reason": "consent_not_given"}


async def test_update_summary_bad_field_and_value(api: Api) -> None:
    sid = await api.begin()
    bad_field = await api.tool("update_summary", session_id=sid, field="shoe_size", value="7")
    assert bad_field["reason"] == "bad_request"
    bad_value = await api.tool(
        "update_summary", session_id=sid, field="max_price_gbp", value="eighty"
    )
    assert bad_value == {"ok": False, "reason": "invalid_value"}


async def test_update_summary_emergency_in_notes(api: Api) -> None:
    sid = await api.to_presenting()
    data = await api.tool(
        "update_summary",
        session_id=sid,
        field="notes_for_doctor",
        value="I banged my head this morning",
    )
    assert data["reason"] == "emergency" and "999" in str(data["say"])
    assert await api.state(sid) == S.emergency


async def test_update_summary_after_end_is_wrong_state(api: Api) -> None:
    sid = await api.begin()
    await api.tool("cancel", session_id=sid)
    data = await api.tool("update_summary", session_id=sid, field="visit_type", value="phone")
    assert data == {"ok": False, "reason": "wrong_state"}


# ---------------------------------------------------------------------------
# get_clinic_results and request_callback
# ---------------------------------------------------------------------------


async def test_get_clinic_results_pending_then_ready(manual_api: Api) -> None:
    api = manual_api
    sid = await api.begin()
    await api.tool("start_clinic_search", session_id=sid, problem_in_her_words=PROBLEM)
    pending = await api.tool("get_clinic_results", session_id=sid)
    assert pending == {"ok": True, "status": "pending", "checked": 0, "total": 2}

    for _ in range(100):
        if len(api.hx.h.runs) == 2:
            break
        await asyncio.sleep(0)
    api.hx.h.release_all()
    await api.drain()
    ready = await api.tool("get_clinic_results", session_id=sid)
    assert ready["status"] == "ready"
    options = ready["options"]
    assert isinstance(options, list)
    assert options[0] == {
        "option_id": options[0]["option_id"],
        "position": 1,
        "clinic_name": "Harbourside Example Clinic",
        "spoken_slot": "Tuesday the 1st of December at half past ten in the morning",
        "slot_start": "2026-12-01T10:30:00Z",
        "price_gbp": 79.0,
        "payment": "at_visit",
        "distance_miles": 1.2,
    }
    assert [o["position"] for o in options] == [1, 2]
    assert await api.state(sid) == S.presenting


async def test_get_clinic_results_none() -> None:
    async for api in make_api(FakeH(status="failed")):
        sid = await api.to_presenting()
        assert await api.tool("get_clinic_results", session_id=sid) == {
            "ok": True,
            "status": "none",
        }


async def test_get_clinic_results_respects_price_limit(api: Api) -> None:
    sid = await api.to_presenting()
    await api.tool("update_summary", session_id=sid, field="max_price_gbp", value="80")
    data = await api.tool("get_clinic_results", session_id=sid)
    assert [o["clinic_name"] for o in data["options"]] == ["Harbourside Example Clinic"]


async def test_get_clinic_results_before_search_is_wrong_state(api: Api) -> None:
    sid = await api.begin()
    assert await api.tool("get_clinic_results", session_id=sid) == {
        "ok": False,
        "reason": "wrong_state",
    }


async def test_request_callback(manual_api: Api) -> None:
    api = manual_api
    sid = await api.begin()
    await api.tool("start_clinic_search", session_id=sid, problem_in_her_words=PROBLEM)
    data = await api.tool("request_callback", session_id=sid)
    assert data == {"ok": True, "scheduled": True}
    session = await api.hx.repo.get_session(UUID(sid))
    assert session is not None and session.callback_requested
    assert session.state == S.callback_pending
    for _ in range(100):
        if len(api.hx.h.runs) == 2:
            break
        await asyncio.sleep(0)
    api.hx.h.release_all()
    await api.drain()


async def test_request_callback_wrong_state(api: Api) -> None:
    sid = await api.begin()
    assert await api.tool("request_callback", session_id=sid) == {
        "ok": False,
        "reason": "wrong_state",
    }


# ---------------------------------------------------------------------------
# confirm_booking and get_booking_status
# ---------------------------------------------------------------------------


async def first_option(api: Api, sid: str) -> dict[str, object]:
    data = await api.tool("get_clinic_results", session_id=sid)
    options = data["options"]
    assert isinstance(options, list)
    return options[0]


async def test_confirm_booking_and_booked_status(api: Api) -> None:
    sid = await api.to_presenting()
    option = await first_option(api, sid)
    assert api.hx.h.of_kind("book_slot") == []
    data = await api.tool(
        "confirm_booking",
        session_id=sid,
        option_id=option["option_id"],
        slot_start=option["slot_start"],
        price_spoken=79,
    )
    assert data == {"ok": True, "accepted": True}
    await api.drain()
    status = await api.tool("get_booking_status", session_id=sid)
    assert status == {
        "ok": True,
        "status": "booked",
        "reference": "MC-48213",
        "spoken_confirmation": (
            "You are booked at Harbourside Example Clinic on Tuesday the 1st of December at "
            "half past ten in the morning. Your reference is M C, 4 8 2 1 3."
        ),
    }


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"price_spoken": 59}, "details_mismatch"),
        ({"slot_start": "2026-12-03T10:30:00+00:00"}, "details_mismatch"),
        ({"option_id": str(uuid4())}, "unknown_option"),
    ],
)
async def test_confirm_booking_mismatch_starts_nothing(
    api: Api, change: dict[str, object], reason: str
) -> None:
    sid = await api.to_presenting()
    option = await first_option(api, sid)
    body = {
        "session_id": sid,
        "option_id": option["option_id"],
        "slot_start": option["slot_start"],
        "price_spoken": 79,
        **change,
    }
    assert await api.tool("confirm_booking", **body) == {"ok": False, "reason": reason}
    await api.drain()
    assert await api.state(sid) == S.presenting
    assert api.hx.h.of_kind("book_slot") == []


async def test_confirm_booking_wrong_state(api: Api) -> None:
    sid = await api.begin()
    data = await api.tool(
        "confirm_booking",
        session_id=sid,
        option_id=str(uuid4()),
        slot_start="2026-12-01T10:30:00Z",
        price_spoken=79,
    )
    assert data == {"ok": False, "reason": "wrong_state"}


async def test_booking_status_pending_then_failed() -> None:
    gone = {**BOOKED, "outcome": "slot_gone", "reference": None}
    async for api in make_api(FakeH(booking=gone)):
        sid = await api.to_presenting()
        option = await first_option(api, sid)
        api.hx.h.auto = False
        await api.tool(
            "confirm_booking",
            session_id=sid,
            option_id=option["option_id"],
            slot_start=option["slot_start"],
            price_spoken=79,
        )
        assert await api.tool("get_booking_status", session_id=sid) == {
            "ok": True,
            "status": "pending",
        }
        for _ in range(100):
            if api.hx.h.of_kind("book_slot"):
                break
            await asyncio.sleep(0)
        api.hx.h.release_all()
        await api.drain()
        assert await api.tool("get_booking_status", session_id=sid) == {
            "ok": True,
            "status": "failed",
            "reason": "slot_gone",
            "clinic_phone": "020 7946 0101",
        }


async def test_booking_status_wrong_state(api: Api) -> None:
    sid = await api.to_presenting()
    assert await api.tool("get_booking_status", session_id=sid) == {
        "ok": False,
        "reason": "wrong_state",
    }


# ---------------------------------------------------------------------------
# flag_emergency and cancel
# ---------------------------------------------------------------------------


async def test_flag_emergency_stops_the_search(manual_api: Api) -> None:
    api = manual_api
    sid = await api.begin()
    await api.tool("start_clinic_search", session_id=sid, problem_in_her_words=PROBLEM)
    for _ in range(100):
        if len(api.hx.h.runs) == 2:
            break
        await asyncio.sleep(0)
    data = await api.tool("flag_emergency", session_id=sid, phrase="chest pain")
    assert data == {"ok": True, "stopped": True}
    await api.drain()
    assert await api.state(sid) == S.emergency
    assert set(api.hx.h.cancelled) == {"h_1", "h_2"}


async def test_cancel_is_idempotent(api: Api) -> None:
    sid = await api.begin()
    assert await api.tool("cancel", session_id=sid) == {"ok": True, "stopped": True}
    assert await api.tool("cancel", session_id=sid) == {"ok": True, "stopped": True}
    assert await api.state(sid) == S.cancelled


async def test_cancel_after_booking_does_not_claim_nothing_was_booked(api: Api) -> None:
    sid = await api.to_presenting()
    option = await first_option(api, sid)
    await api.tool(
        "confirm_booking",
        session_id=sid,
        option_id=option["option_id"],
        slot_start=option["slot_start"],
        price_spoken=79,
    )
    await api.drain()
    assert await api.tool("cancel", session_id=sid) == {"ok": False, "reason": "already_booked"}
    assert await api.state(sid) == S.done


# ---------------------------------------------------------------------------
# /profiles
# ---------------------------------------------------------------------------

PROFILE_BODY = {
    "first_name": "Edith",
    "last_name": "Example",
    "date_of_birth": "1945-07-02",
    "address": "2 Example Road, London",
    "postcode": "e16 2bb",
    "phone": "07700 900777",
    "email": "edith@example.com",
    "trusted_contact": {"name": "Tom Example", "phone": "07700 900778", "email": "tom@example.com"},
}


async def test_create_profile(api: Api) -> None:
    response = await api.client.post("/profiles", json=PROFILE_BODY, headers=HEADERS)
    assert response.status_code == 201
    profile_id = UUID(response.json()["profile_id"])
    profile = await api.hx.repo.get_profile(profile_id)
    assert profile is not None
    assert profile.phone_e164 == "+447700900777"
    assert profile.postcode == "E16 2BB"
    contacts = await api.hx.repo.list_trusted_contacts(profile_id)
    assert contacts[0].phone_e164 == "+447700900778"

    duplicate = await api.client.post("/profiles", json=PROFILE_BODY, headers=HEADERS)
    assert duplicate.status_code == 409


async def test_create_profile_needs_secret_and_valid_body(api: Api) -> None:
    assert (await api.client.post("/profiles", json=PROFILE_BODY)).status_code == 401
    bad = {**PROFILE_BODY, "date_of_birth": "not a date"}
    assert (await api.client.post("/profiles", json=bad, headers=HEADERS)).status_code == 422
