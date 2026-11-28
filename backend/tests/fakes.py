"""Test doubles and wiring: a scripted H client and an app built on MemoryRepo."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from fastapi import FastAPI

from app.clinics import ClinicDirectory
from app.config import Settings
from app.main import build_services, create_app
from app.models import ClinicCandidate, HSession, Profile, TrustedContact
from app.orchestrator import HClient, OnChange
from app.repo import MemoryRepo, Repo
from app.services import Services
from app.state import UK
from app.triage import TriageDecision, TriageOutcome

SECRET = "test-secret"
MOCK = "https://mock.example"
HEADERS = {"X-Sidekick-Secret": SECRET}
# Saturday 28 November 2026, midday in London.
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def availability_answer(start_url: str | None) -> dict[str, object]:
    """What an agent would read from the mock clinic. Clinic B is dearer and later."""
    if start_url and "clinic=b" in start_url:
        return {
            "clinic_name": "Canal Street Example Practice",
            "address": "22 Example Canal Street, London E15 2BB",
            "phone": "020 7946 0202",
            "booking_url": f"{MOCK}/book.html?clinic=b",
            "price_gbp": 95,
            "payment": "at_visit",
            "slots": [
                {"start": "2026-12-01T14:00:00+00:00", "type": "in_person"},
                {"start": "2026-12-02T09:30:00+00:00", "type": "in_person"},
            ],
        }
    return {
        "clinic_name": "Harbourside Example Clinic",
        "address": "1 Example Quay, London E16 1AA",
        "phone": "020 7946 0101",
        "booking_url": f"{MOCK}/book.html",
        "price_gbp": 79,
        "payment": "at_visit",
        "slots": [
            {"start": "2026-12-01T10:30:00+00:00", "type": "in_person"},
            {"start": "2026-12-02T09:00:00+00:00", "type": "in_person"},
        ],
    }


BOOKED = {
    "outcome": "booked",
    "reference": "MC-48213",
    "confirmed_start": "2026-12-01T10:30:00+00:00",
    "detail": "",
}


@dataclass
class FakeRun:
    id: str
    kind: str  # "get_availability" or "book_slot"
    task: str
    start_url: str | None
    idempotency_key: str
    group_id: str
    max_time_s: int
    agent: str | None = None
    release: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: bool = False


class FakeH:
    """Stands in for HAgentsClient. Sessions finish on release(), or at once when auto=True."""

    def __init__(
        self,
        *,
        auto: bool = True,
        availability: Callable[[str | None], object] = availability_answer,
        booking: object = BOOKED,
        status: str = "completed",
        booking_status: str = "completed",
    ) -> None:
        self.auto = auto
        self.availability = availability
        self.booking = booking
        self.status = status
        self.booking_status = booking_status
        self.runs: list[FakeRun] = []
        self.cancelled: list[str] = []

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
    ) -> HSession:
        kind = "book_slot" if answer_schema.get("title") == "BookingResult" else "get_availability"
        run = FakeRun(
            id=f"h_{len(self.runs) + 1}",
            kind=kind,
            task=task,
            start_url=start_url,
            idempotency_key=idempotency_key,
            group_id=group_id,
            max_time_s=max_time_s,
            agent=agent,
        )
        self.runs.append(run)
        if self.auto:
            run.release.set()
        return HSession(
            id=run.id, status="pending", agent_view_url=f"https://agents.example/{run.id}"
        )

    async def wait_for_terminal(
        self,
        session_id: str,
        *,
        budget_s: float,
        poll_interval_s: float = 3.0,
        on_change: OnChange | None = None,
    ) -> HSession:
        run = self._get(session_id)
        if on_change is not None:
            await on_change(HSession(id=run.id, status="running"))
        await run.release.wait()
        if run.cancelled:
            return HSession(id=run.id, status="interrupted", error_code=None)
        if run.kind == "book_slot":
            status, answer = self.booking_status, self.booking
        else:
            status, answer = self.status, self.availability(run.start_url)
        return HSession(
            id=run.id,
            status=status,
            steps=12,
            error_code="timeout" if status == "failed" else None,
            latest_answer=answer if status == "completed" else None,
        )

    async def cancel(self, session_id: str) -> None:
        self.cancelled.append(session_id)
        run = self._get(session_id)
        run.cancelled = True
        run.release.set()

    def _get(self, session_id: str) -> FakeRun:
        return next(r for r in self.runs if r.id == session_id)

    def of_kind(self, kind: str) -> list[FakeRun]:
        return [r for r in self.runs if r.kind == kind]

    def release_all(self) -> None:
        for run in self.runs:
            run.release.set()


FACE_TO_FACE = TriageDecision(TriageOutcome.face_to_face, "q4:yes", "Test: a GP needs to see her.")

#: Screening answers that lead to FACE_TO_FACE for a knee problem.
F2F_ANSWERS = {
    "life_threatening": "no",
    "needs_care_today": "no",
    "pharmacy_condition": "no",
    "needs_in_person": "yes",
}


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "tool_shared_secret": SECRET,
        "mock_clinic_url": MOCK,
        "demo_mode": True,
        "hai_max_concurrent": 3,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def margaret(consent: bool = True, phone: str = "+447700900123") -> Profile:
    return Profile(
        first_name="Margaret",
        last_name="Example",
        date_of_birth=date(1948, 3, 14),
        address="1 Example Street, London",
        postcode="E16 1AA",
        phone_e164=phone,
        email="margaret@example.com",
        consent_given_at=NOW if consent else None,
    )


@dataclass
class Harness:
    services: Services
    repo: Repo
    h: FakeH  # or another HClient
    clock: Clock
    profile: Profile


# The two-clinic world the M3 tests were written against (FakeH answers for these URLs).
TWO_CLINICS = [
    ClinicCandidate(
        name="Harbourside Example Clinic", url=f"{MOCK}/index.html", distance_miles=1.2
    ),
    ClinicCandidate(
        name="Canal Street Example Practice", url=f"{MOCK}/index.html?clinic=b", distance_miles=2.4
    ),
]


async def make_harness(
    h: HClient | None = None,
    *,
    consent: bool = True,
    repo: Repo | None = None,
    phone: str = "+447700900123",
    candidates: list[ClinicCandidate] | None = None,
    research_when_needed: bool = False,
    clinics: ClinicDirectory | None = None,
    **settings: object,
) -> Harness:
    """A wired backend on MemoryRepo. Defaults keep the spec's re-search behaviour and the
    two-clinic fake world; the integration tests pass the real mock clinics instead."""
    h = h if h is not None else FakeH()
    repo = repo or MemoryRepo()
    clock = Clock()
    services = build_services(
        make_settings(**settings),
        repo,
        h,
        clinics=clinics or ClinicDirectory(clock=clock),
        candidates=candidates if candidates is not None else TWO_CLINICS,
        research_when_needed=research_when_needed,
        clock=clock,
        poll_interval_s=0,
    )
    profile = await repo.add_profile(margaret(consent, phone))
    await repo.add_trusted_contact(
        TrustedContact(profile_id=profile.id, name="Sarah Example", email="sarah@example.com")
    )
    return Harness(services=services, repo=repo, h=h, clock=clock, profile=profile)


def app_for(harness: Harness) -> FastAPI:
    return create_app(harness.services)


def uk(*args: int) -> datetime:
    return datetime(*args, tzinfo=UK)
