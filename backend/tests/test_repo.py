from datetime import date
from uuid import uuid4

import pytest

from app.models import CallSession, ClinicOption, EventKind, Profile, SessionState
from app.repo import DuplicateError, MemoryRepo, NotFoundError


def profile(phone: str = "+447700900123") -> Profile:
    return Profile(
        first_name="Margaret",
        last_name="Example",
        date_of_birth=date(1948, 3, 14),
        address="1 Example Street, London",
        postcode="E16 1AA",
        phone_e164=phone,
    )


async def test_returned_records_are_copies() -> None:
    repo = MemoryRepo()
    session = await repo.add_session(CallSession())
    session.state = SessionState.booking
    stored = await repo.get_session(session.id)
    assert stored is not None
    assert stored.state == SessionState.greeting

    stored.state = SessionState.done
    again = await repo.get_session(session.id)
    assert again is not None and again.state == SessionState.greeting


async def test_update_persists() -> None:
    repo = MemoryRepo()
    session = await repo.add_session(CallSession())
    session.state = SessionState.readback
    await repo.update_session(session)
    stored = await repo.get_session(session.id)
    assert stored is not None and stored.state == SessionState.readback


async def test_profile_phone_is_unique_and_findable() -> None:
    repo = MemoryRepo()
    saved = await repo.add_profile(profile())
    with pytest.raises(DuplicateError):
        await repo.add_profile(profile())
    found = await repo.get_profile_by_phone("+447700900123")
    assert found is not None and found.id == saved.id
    assert await repo.get_profile_by_phone("+447700900999") is None


async def test_updates_of_missing_records_fail() -> None:
    repo = MemoryRepo()
    with pytest.raises(NotFoundError):
        await repo.update_session(CallSession())
    with pytest.raises(NotFoundError):
        await repo.update_profile(profile())


async def test_children_need_an_existing_parent() -> None:
    repo = MemoryRepo()
    with pytest.raises(NotFoundError):
        await repo.add_option(ClinicOption(session_id=uuid4(), clinic_name="x", booking_url="y"))
    with pytest.raises(NotFoundError):
        await repo.add_event(uuid4(), EventKind.state_changed)


async def test_options_are_listed_per_session() -> None:
    repo = MemoryRepo()
    a = await repo.add_session(CallSession())
    b = await repo.add_session(CallSession())
    await repo.add_option(ClinicOption(session_id=a.id, clinic_name="A", booking_url="u"))
    await repo.add_option(ClinicOption(session_id=b.id, clinic_name="B", booking_url="u"))
    assert [o.clinic_name for o in await repo.list_options(a.id)] == ["A"]


async def test_events_are_ordered_and_pageable() -> None:
    repo = MemoryRepo()
    a = await repo.add_session(CallSession())
    b = await repo.add_session(CallSession())
    first = await repo.add_event(a.id, EventKind.state_changed, {"to": "greeting"})
    await repo.add_event(b.id, EventKind.state_changed)
    third = await repo.add_event(a.id, EventKind.summary_updated, {"field": "visit_type"})
    events = await repo.list_events(a.id)
    assert [e.id for e in events] == [first.id, third.id]
    assert first.id < third.id
    assert [e.id for e in await repo.list_events(a.id, after_id=first.id)] == [third.id]
