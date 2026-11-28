"""Domain models shared across the backend."""

import re
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, JsonValue


class Slot(BaseModel):
    start: datetime
    type: Literal["in_person", "phone", "video"] = "in_person"
    # Set when this type of appointment has its own price (phone is often cheaper).
    price_gbp: float | None = None


class Availability(BaseModel):
    """Answer schema for the get_availability agent task."""

    clinic_name: str
    address: str = ""
    phone: str = ""
    booking_url: str
    price_gbp: float | None = None
    payment: Literal["at_visit", "prepay", "unknown"] = "unknown"
    slots: list[Slot] = []
    notes: str = ""


class BookingResult(BaseModel):
    """Answer schema for the book_slot agent task."""

    outcome: Literal["booked", "slot_gone", "needs_payment", "form_error"]
    reference: str | None = None
    confirmed_start: datetime | None = None
    detail: str = ""


class HSession(BaseModel):
    """The parts of an H Agents API session object that Sidekick uses."""

    id: str
    status: str
    error_code: str | None = None
    steps: int | None = None
    agent_view_url: str | None = None
    latest_answer: Any = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


TERMINAL_STATUSES = frozenset({"completed", "failed", "timed_out", "interrupted"})


def answer_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return a self-contained JSON Schema for a model, with $defs inlined."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str):
                return resolve(defs[ref.rsplit("/", 1)[-1]])
            return {key: resolve(value) for key, value in node.items()}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(schema)


# ---------------------------------------------------------------------------
# Session state and summary fields (implementation spec sections 6 and 7)
# ---------------------------------------------------------------------------


class SessionState(StrEnum):
    greeting = "greeting"
    readback = "readback"
    searching = "searching"
    presenting = "presenting"
    callback_pending = "callback_pending"
    confirming = "confirming"
    booking = "booking"
    done = "done"
    cancelled = "cancelled"
    emergency = "emergency"
    failed = "failed"


TERMINAL_SESSION_STATES = frozenset(
    {SessionState.done, SessionState.cancelled, SessionState.emergency, SessionState.failed}
)


class SummaryField(StrEnum):
    preferred_window = "preferred_window"  # search-relevant
    visit_type = "visit_type"  # search-relevant
    max_travel_miles = "max_travel_miles"  # search-relevant
    max_price_gbp = "max_price_gbp"
    notes_for_doctor = "notes_for_doctor"


SEARCH_RELEVANT_FIELDS = frozenset(
    {SummaryField.preferred_window, SummaryField.visit_type, SummaryField.max_travel_miles}
)

VisitType = Literal["in_person", "phone", "video"]
Payment = Literal["at_visit", "prepay", "unknown"]
AgentTask = Literal["find_clinics", "get_availability", "book_slot"]
RegistrationStatus = Literal["true", "false", "needs_consent"]


class EventKind(StrEnum):
    """Values of events.kind: technical-spec section 7, plus consent_recorded, search_started,
    options_presented and confirmation_prepared."""

    transcript = "transcript"
    state_changed = "state_changed"
    summary_updated = "summary_updated"
    consent_recorded = "consent_recorded"
    triage_decided = "triage_decided"
    travel_recorded = "travel_recorded"
    wrap_up = "wrap_up"
    search_started = "search_started"
    options_presented = "options_presented"
    confirmation_prepared = "confirmation_prepared"
    agent_started = "agent_started"
    agent_finished = "agent_finished"
    option_added = "option_added"
    booking_confirmed = "booking_confirmed"
    message_sent = "message_sent"
    emergency = "emergency"


def utcnow() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# Stored records. One model per table in implementation spec section 5.
# ---------------------------------------------------------------------------


class Profile(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    first_name: str
    last_name: str
    date_of_birth: date
    address: str
    postcode: str
    phone_e164: str
    email: str | None = None
    consent_given_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class TrustedContact(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID
    name: str
    phone_e164: str | None = None
    email: str


class CallSession(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID | None = None
    elevenlabs_conversation_id: str | None = None
    direction: Literal["inbound", "outbound"] = "inbound"
    state: SessionState = SessionState.greeting
    caller_number: str | None = None
    problem: str | None = None
    preferred_window: str | None = None
    visit_type: VisitType | None = None
    max_travel_miles: int | None = None
    max_price_gbp: int | None = None
    notes_for_doctor: str | None = None
    chosen_option_id: UUID | None = None
    readback_accepted_at: datetime | None = None
    callback_requested: bool = False
    confirmed_at: datetime | None = None
    confirmed_payload: dict[str, JsonValue] | None = None
    search_generation: int = 0
    # The decision tree's result (app.triage). Booking is only possible for face_to_face.
    triage_outcome: str | None = None
    triage_rule: str | None = None
    triage_reason: str | None = None
    triaged_at: datetime | None = None
    needs_taxi: bool = False
    demo: bool = False
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_SESSION_STATES


class ClinicOption(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    session_id: UUID
    generation: int = 0
    clinic_name: str
    address: str = ""
    phone: str = ""
    booking_url: str
    price_gbp: float | None = None
    payment: Payment = "unknown"
    visit_type: VisitType = "in_person"
    slots: list[Slot] = []
    distance_miles: float | None = None
    # What the clinic says about this kind of appointment, e.g. when phone is not suitable.
    notes: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class AgentRun(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    session_id: UUID
    task: AgentTask
    h_session_id: str
    target_url: str | None = None
    status: str
    result: dict[str, JsonValue] | None = None
    agent_view_url: str | None = None
    error_code: str | None = None
    steps: int | None = None
    generation: int = 0
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None

    @property
    def is_finished(self) -> bool:
        return self.status in TERMINAL_STATUSES


class Booking(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    session_id: UUID
    option_id: UUID
    slot_start: datetime
    reference: str
    price_gbp: float | None = None
    confirmed_at: datetime = Field(default_factory=utcnow)


class Event(BaseModel):
    id: int
    session_id: UUID
    kind: EventKind
    payload: dict[str, JsonValue] = {}
    created_at: datetime = Field(default_factory=utcnow)


# ---------------------------------------------------------------------------
# Shapes passed to the voice agent and the orchestrator
# ---------------------------------------------------------------------------


class SpokenOption(BaseModel):
    """One option as returned to the voice agent. The backend formats spoken_slot."""

    option_id: UUID
    position: int = Field(ge=1, le=3)
    clinic_name: str
    spoken_slot: str
    slot_start: datetime
    price_gbp: float | None
    payment: Payment
    distance_miles: float | None


class ClinicCandidate(BaseModel):
    """A clinic site the availability search may visit."""

    name: str
    url: str
    distance_miles: float


def normalise_phone_e164(number: str) -> str:
    """Normalise a UK-style phone number to E.164. Numbers already in E.164 pass through.

    "07700 900123", "+44 7700 900123" and "447700900123" all become "+447700900123".
    """
    digits = re.sub(r"[^\d+]", "", number.strip())
    if digits.startswith("+"):
        return "+" + digits[1:].replace("+", "")
    if digits.startswith("00"):
        return "+" + digits[2:]
    if digits.startswith("0"):
        return "+44" + digits[1:]
    if digits.startswith("44"):
        return "+" + digits
    return digits
