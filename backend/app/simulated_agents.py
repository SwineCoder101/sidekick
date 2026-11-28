"""Simulated computer-use agents for rehearsals without an H key (ported from the prototype).

Implements the same interface as HAgentsClient. Instead of a cloud browser it reads and books
the mock clinics directly through ClinicDirectory, after a short, visible delay. It only works
on mock clinic URLs; anything else fails, so it can never act on a real site.
"""

import asyncio
import random
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from app.clinics import CLINICS, UK, ClinicDirectory
from app.models import HSession
from app.orchestrator import OnChange

_SLOT_ISO = re.compile(r"\((\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:\d{2}|Z)?)\)")
_APPOINTMENT_PHONE = re.compile(r"^Appointment: .*, phone$", re.M)
_FIELD = re.compile(r"^- (First name|Last name|Date of birth|Phone|Reason for visit): (.*)$", re.M)


@dataclass
class _Session:
    id: str
    kind: str
    start_url: str | None
    task: str
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    steps: int = 0


class SimulatedAgents:
    def __init__(
        self,
        directory: ClinicDirectory,
        *,
        step_seconds: tuple[float, float] = (1.0, 2.0),
        steps: tuple[int, int] = (5, 9),
        rng: random.Random | None = None,
    ) -> None:
        self._directory = directory
        self._step_seconds = step_seconds
        self._steps = steps
        self._rng = rng or random.Random()
        self._sessions: dict[str, _Session] = {}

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
        session = _Session(
            id=f"sim_{uuid.uuid4().hex[:10]}", kind=kind, start_url=start_url, task=task
        )
        self._sessions[session.id] = session
        return HSession(id=session.id, status="pending", agent_view_url=None)

    async def wait_for_terminal(
        self,
        session_id: str,
        *,
        budget_s: float,
        poll_interval_s: float = 3.0,
        on_change: OnChange | None = None,
    ) -> HSession:
        session = self._sessions[session_id]
        for step in range(self._rng.randint(*self._steps)):
            delay = self._rng.uniform(*self._step_seconds)
            try:
                await asyncio.wait_for(session.cancelled.wait(), timeout=delay)
            except TimeoutError:
                pass
            if session.cancelled.is_set():
                return HSession(id=session_id, status="interrupted", steps=session.steps)
            session.steps = step + 1
            if on_change is not None:
                await on_change(HSession(id=session_id, status="running", steps=session.steps))

        slug = ClinicDirectory.slug_for(session.start_url or "")
        if slug is None:
            return HSession(
                id=session_id, status="failed", error_code="not_a_mock_clinic", steps=session.steps
            )
        answer = (
            self._availability(slug)
            if session.kind == "get_availability"
            else self._book(slug, session.task)
        )
        return HSession(
            id=session_id, status="completed", steps=session.steps, latest_answer=answer
        )

    async def cancel(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is not None:
            session.cancelled.set()

    def _availability(self, slug: str) -> dict[str, object]:
        clinic = CLINICS[slug]
        return {
            "clinic_name": clinic.name,
            "address": clinic.address,
            "phone": clinic.phone,
            "booking_url": self._url_for(slug),
            "price_gbp": clinic.price,
            "payment": "at_visit",
            "slots": [
                {
                    "start": s.start().isoformat(),
                    "type": s.type,
                    "price_gbp": clinic.price_for(s.type),
                }
                for s in self._directory.slots(slug)
            ],
            "notes": clinic.phone_note,
        }

    def _book(self, slug: str, task: str) -> dict[str, object]:
        found = _SLOT_ISO.search(task)
        if found is None:
            return {"outcome": "form_error", "reference": None, "detail": "No slot in the task."}
        start = datetime.fromisoformat(found.group(1).replace("Z", "+00:00"))
        local = start.astimezone(UK) if start.tzinfo else start.replace(tzinfo=UK)
        fields = dict(_FIELD.findall(task))
        ok, result = self._directory.book(
            slug,
            {
                "date": local.date().isoformat(),
                "time": f"{local:%H:%M}",
                "type": "phone" if _APPOINTMENT_PHONE.search(task) else "in_person",
                "name": f"{fields.get('First name', '')} {fields.get('Last name', '')}".strip(),
                "dob": fields.get("Date of birth", "").split(" (")[0],
                "phone": fields.get("Phone", ""),
                "reason": fields.get("Reason for visit", ""),
            },
        )
        if ok:
            return {
                "outcome": "booked",
                "reference": result["reference"],
                "confirmed_start": local.isoformat(),
                "detail": "",
            }
        outcome = (
            "slot_gone"
            if result.get("error") in ("slot_taken", "slot_unavailable")
            else "form_error"
        )
        return {"outcome": outcome, "reference": None, "detail": result.get("message", "")}

    def _url_for(self, slug: str) -> str:
        for session in self._sessions.values():
            if session.start_url and ClinicDirectory.slug_for(session.start_url) == slug:
                return session.start_url
        return f"/clinics/{slug}"
