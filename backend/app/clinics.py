"""Three mock private GP clinics, served by this backend for the H agents to operate.

Ported from the prototype. The clinic websites (static/clinics/*.html) read slots from and post
bookings to the small API below, so the server holds the truth: which slots are free and which
references exist. That lets Sidekick check a reported booking reference against the clinic's
own records. All clinics, people and addresses are invented. Nothing is stored on disk.
"""

import random
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.models import utcnow

UK = ZoneInfo("Europe/London")
STATIC = Path(__file__).resolve().parent.parent / "static"
CLINIC_DAYS = 6
REFERENCE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


@dataclass(frozen=True)
class MockClinic:
    slug: str
    name: str
    address: str
    phone: str
    price: int
    payment: str
    distance_miles: float
    doctors: tuple[str, ...]
    times: tuple[str, ...]
    ref_prefix: str
    # Phone consultations, if the clinic offers them: times, price and the clinic's own note
    # on when a phone appointment is not suitable. The clinic decides suitability, not Sidekick.
    phone_times: tuple[str, ...] = ()
    phone_price: int | None = None
    phone_note: str = ""

    @property
    def types(self) -> tuple[str, ...]:
        return ("in_person", "phone") if self.phone_times else ("in_person",)

    def price_for(self, visit_type: str) -> int:
        if visit_type == "phone" and self.phone_price is not None:
            return self.phone_price
        return self.price


CLINICS: dict[str, MockClinic] = {
    c.slug: c
    for c in (
        MockClinic(
            slug="harbour",
            name="Harbour Health Clinic",
            address="48 Hoxton Street, London N1 6LP",
            phone="020 7946 0101",
            price=79,
            payment="Pay at the clinic",
            distance_miles=0.6,
            doctors=("Dr Amara Patel", "Dr James Hughes"),
            times=("08:30", "09:15", "10:00", "10:45", "11:30", "14:00", "14:45", "15:30", "16:15"),
            ref_prefix="HHC",
            phone_times=("12:00", "12:20", "12:40", "17:00", "17:20", "17:40"),
            phone_price=49,
            phone_note="Phone appointments are not suitable if the doctor needs to examine you.",
        ),
        MockClinic(
            slug="oldstreet",
            name="Old Street Medical Rooms",
            address="112 Old Street, London EC1V 9BD",
            phone="020 7946 0202",
            price=95,
            payment="Pay at the clinic",
            distance_miles=0.9,
            doctors=("Dr Chidi Okafor", "Dr Laura Benn"),
            times=("09:00", "09:30", "10:00", "11:00", "12:00", "13:30", "15:00", "16:30", "17:30"),
            ref_prefix="OSM",
        ),
        MockClinic(
            slug="shoreditch",
            name="Shoreditch GP Rooms",
            address="7 Rivington Street, London EC2A 3DT",
            phone="020 7946 0303",
            price=65,
            payment="Pay at the clinic",
            distance_miles=1.4,
            doctors=("Dr Sofia Marin", "Dr Tom Reid"),
            times=("08:00", "09:00", "10:00", "11:00", "13:00", "14:00", "15:00", "16:00", "18:00"),
            ref_prefix="SGP",
            phone_times=("08:30", "12:30", "13:30", "17:30", "19:00"),
            phone_price=45,
            phone_note="The GP will call you on the number you give. Allow 10 minutes either side.",
        ),
    )
}


TYPE_LABELS = {"in_person": "In person", "phone": "Phone appointment"}


class ClinicSlot(BaseModel):
    date: str  # YYYY-MM-DD, UK
    time: str  # HH:MM, UK
    type: str = "in_person"  # "in_person" or "phone"
    day_text: str
    time_text: str
    doctor: str

    def start(self) -> datetime:
        return datetime.fromisoformat(f"{self.date}T{self.time}").replace(tzinfo=UK)


class ClinicBooking(BaseModel):
    reference: str
    clinic: str
    clinic_name: str
    date: str
    time: str
    type: str = "in_person"
    doctor: str
    name: str
    dob: str
    phone: str = ""
    reason: str = ""
    at: str


def _day_text(d: date) -> str:
    return f"{d:%A} {d.day} {d:%B}"


def _time_text(t: str) -> str:
    hour, minute = map(int, t.split(":"))
    suffix = "am" if hour < 12 else "pm"
    h12 = hour % 12 or 12
    return f"{h12}{suffix}" if minute == 0 else f"{h12}:{minute:02d}{suffix}"


@dataclass
class ClinicDirectory:
    """The clinics' shared booking records and the demo failure switch."""

    clock: Callable[[], datetime] = utcnow
    rng: random.Random = field(default_factory=random.Random)
    booked: set[tuple[str, str, str, str]] = field(default_factory=set)
    bookings: dict[str, ClinicBooking] = field(default_factory=dict)
    fail_next_booking: bool = False
    notices: list[str] = field(default_factory=list)

    def today(self) -> date:
        return self.clock().astimezone(UK).date()

    def days(self) -> list[date]:
        """The next six opening days, starting tomorrow. Closed on Sundays."""
        out: list[date] = []
        d = self.today()
        while len(out) < CLINIC_DAYS:
            d += timedelta(days=1)
            if d.weekday() != 6:
                out.append(d)
        return out

    def slots(self, slug: str, visit_type: str | None = None) -> list[ClinicSlot]:
        """Free slots, of one type or all. About half are taken, chosen from the date so runs
        are repeatable."""
        clinic = CLINICS[slug]
        out: list[ClinicSlot] = []
        types = clinic.types if visit_type is None else (visit_type,)
        for kind in types:
            times = clinic.phone_times if kind == "phone" else clinic.times
            tag = "" if kind == "in_person" else kind  # keeps in-person slots as before
            for di, d in enumerate(self.days()):
                iso = d.isoformat()
                for ti, t in enumerate(times):
                    pre_taken = zlib.crc32(f"{slug}{iso}{t}{tag}".encode()) % 10 < 5
                    if pre_taken or (slug, iso, t, kind) in self.booked:
                        continue
                    out.append(
                        ClinicSlot(
                            date=iso,
                            time=t,
                            type=kind,
                            day_text=_day_text(d),
                            time_text=_time_text(t),
                            doctor=clinic.doctors[(di + ti) % len(clinic.doctors)],
                        )
                    )
        out.sort(key=lambda s: (s.date, s.time))
        return out

    def info(self, slug: str, visit_type: str = "in_person") -> dict[str, object]:
        clinic = CLINICS[slug]
        if visit_type not in clinic.types:
            visit_type = "in_person"
        return {
            "name": clinic.name,
            "address": clinic.address,
            "phone": clinic.phone,
            "type": visit_type,
            "types": [
                {"type": t, "label": TYPE_LABELS[t], "price": clinic.price_for(t)}
                for t in clinic.types
            ],
            "price": clinic.price_for(visit_type),
            "payment": clinic.payment,
            "phone_note": clinic.phone_note if visit_type == "phone" else "",
            "slots": [s.model_dump() for s in self.slots(slug, visit_type)],
        }

    def book(self, slug: str, data: dict[str, object]) -> tuple[bool, dict[str, str]]:
        """What the clinic's booking form does. Returns (ok, payload)."""
        clinic = CLINICS[slug]
        d, t = str(data.get("date") or ""), str(data.get("time") or "")
        kind = str(data.get("type") or "in_person")
        slot = next((s for s in self.slots(slug, kind) if s.date == d and s.time == t), None)
        if self.fail_next_booking and slot:
            self.fail_next_booking = False
            self.booked.add((slug, d, t, kind))
            self._notice(f"{clinic.name}: slot {d} {t} taken by another patient (demo failure)")
            return False, {
                "error": "slot_taken",
                "message": "Sorry, this appointment has just been booked by another patient.",
            }
        if slot is None:
            return False, {
                "error": "slot_unavailable",
                "message": "Sorry, this appointment is no longer available.",
            }
        if not data.get("name") or not data.get("dob"):
            return False, {
                "error": "missing_details",
                "message": "Name and date of birth are required.",
            }
        reference = (
            clinic.ref_prefix + "-" + "".join(self.rng.choice(REFERENCE_CHARS) for _ in range(6))
        )
        self.booked.add((slug, d, t, kind))
        self.bookings[reference] = ClinicBooking(
            reference=reference,
            clinic=slug,
            clinic_name=clinic.name,
            date=d,
            time=t,
            type=kind,
            doctor=slot.doctor,
            name=str(data.get("name")),
            dob=str(data.get("dob")),
            phone=str(data.get("phone") or ""),
            reason=str(data.get("reason") or ""),
            at=self.clock().astimezone(UK).strftime("%H:%M:%S"),
        )
        self._notice(f"{clinic.name}: booking {reference} created")
        return True, {"reference": reference, "doctor": slot.doctor}

    @staticmethod
    def slug_for(url: str) -> str | None:
        """The clinic slug in a URL like https://host/clinics/harbour, or None."""
        parts = [p for p in urlparse(url).path.split("/") if p]
        for i, part in enumerate(parts[:-1]):
            if part == "clinics" and parts[i + 1] in CLINICS:
                return parts[i + 1]
        return None

    def verify(self, booking_url: str, slot_start: datetime, reference: str) -> bool:
        """True only if the clinic holds this reference for this clinic and slot.

        URLs that are not mock clinic pages are not checked here and pass.
        """
        slug = self.slug_for(booking_url)
        if slug is None:
            return True
        record = self.bookings.get(reference.strip().upper())
        if record is None or record.clinic != slug:
            return False
        local = slot_start.astimezone(UK)
        return (record.date, record.time) == (local.date().isoformat(), f"{local:%H:%M}")

    def reset(self) -> None:
        self.booked.clear()
        self.bookings.clear()
        self.fail_next_booking = False
        self.notices.clear()

    def _notice(self, text: str) -> None:
        stamp = self.clock().astimezone(UK).strftime("%H:%M:%S")
        self.notices.append(f"{stamp} {text}")
        del self.notices[:-60]


def build_router(get_directory: Callable[[Request], ClinicDirectory]) -> APIRouter:
    """Clinic websites and their API. Public: these stand in for third-party sites."""
    router = APIRouter()

    def known(slug: str) -> None:
        if slug not in CLINICS:
            raise HTTPException(404, "no such clinic")

    @router.get("/clinics/{slug}", include_in_schema=False)
    async def clinic_page(slug: str) -> FileResponse:
        known(slug)
        return FileResponse(STATIC / "clinics" / f"{slug}.html")

    @router.get("/api/clinic/{slug}/info")
    async def clinic_info(
        slug: str, request: Request, type: str = "in_person"
    ) -> dict[str, object]:
        known(slug)
        return get_directory(request).info(slug, type)

    @router.post("/api/clinic/{slug}/book")
    async def clinic_book(slug: str, request: Request) -> dict[str, str]:
        known(slug)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        ok, payload = get_directory(request).book(slug, body if isinstance(body, dict) else {})
        if not ok:
            raise HTTPException(409, payload)
        return payload

    return router
