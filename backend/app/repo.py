"""Storage. A Repo protocol with an in-memory implementation.

MemoryRepo backs the tests and keyless runs. PgRepo (asyncpg, milestone M3) implements the same
protocol and holds all SQL. Every method returns copies, so callers can never mutate stored
state without going through an update method.
"""

import json
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

import asyncpg
from pydantic import BaseModel, JsonValue

from app.models import (
    TERMINAL_SESSION_STATES,
    AgentRun,
    Booking,
    CallSession,
    ClinicOption,
    Event,
    EventKind,
    Profile,
    TrustedContact,
    utcnow,
)


class RepoError(RuntimeError):
    """A storage operation could not be completed."""


class DuplicateError(RepoError):
    """A unique constraint would be broken."""


class NotFoundError(RepoError):
    """The record to update does not exist."""


class Repo(Protocol):
    # Profiles and trusted contacts
    async def add_profile(self, profile: Profile) -> Profile: ...
    async def get_profile(self, profile_id: UUID) -> Profile | None: ...
    async def get_profile_by_phone(self, phone_e164: str) -> Profile | None: ...
    async def update_profile(self, profile: Profile) -> Profile: ...
    async def add_trusted_contact(self, contact: TrustedContact) -> TrustedContact: ...
    async def list_trusted_contacts(self, profile_id: UUID) -> list[TrustedContact]: ...

    # Call sessions
    async def add_session(self, session: CallSession) -> CallSession: ...
    async def get_session(self, session_id: UUID) -> CallSession | None: ...
    async def update_session(self, session: CallSession) -> CallSession: ...
    async def list_open_sessions(self, *, since: datetime) -> list[CallSession]: ...

    # Clinic options
    async def add_option(self, option: ClinicOption) -> ClinicOption: ...
    async def get_option(self, option_id: UUID) -> ClinicOption | None: ...
    async def update_option(self, option: ClinicOption) -> ClinicOption: ...
    async def list_options(self, session_id: UUID) -> list[ClinicOption]: ...

    # Agent runs
    async def add_run(self, run: AgentRun) -> AgentRun: ...
    async def get_run(self, run_id: UUID) -> AgentRun | None: ...
    async def update_run(self, run: AgentRun) -> AgentRun: ...
    async def list_runs(self, session_id: UUID) -> list[AgentRun]: ...

    # Bookings
    async def add_booking(self, booking: Booking) -> Booking: ...
    async def get_booking_for_session(self, session_id: UUID) -> Booking | None: ...

    # Events
    async def add_event(
        self, session_id: UUID, kind: EventKind, payload: dict[str, JsonValue] | None = None
    ) -> Event: ...
    async def list_events(self, session_id: UUID, *, after_id: int = 0) -> list[Event]: ...


class MemoryRepo:
    """In-process storage for tests and keyless runs. Not shared between workers."""

    def __init__(self) -> None:
        self._profiles: dict[UUID, Profile] = {}
        self._contacts: dict[UUID, TrustedContact] = {}
        self._sessions: dict[UUID, CallSession] = {}
        self._options: dict[UUID, ClinicOption] = {}
        self._runs: dict[UUID, AgentRun] = {}
        self._bookings: dict[UUID, Booking] = {}
        self._events: list[Event] = []

    # Profiles and trusted contacts

    async def add_profile(self, profile: Profile) -> Profile:
        if profile.id in self._profiles:
            raise DuplicateError(f"profile {profile.id} exists")
        if any(p.phone_e164 == profile.phone_e164 for p in self._profiles.values()):
            raise DuplicateError("a profile with this phone number exists")
        self._profiles[profile.id] = profile.model_copy(deep=True)
        return profile.model_copy(deep=True)

    async def get_profile(self, profile_id: UUID) -> Profile | None:
        found = self._profiles.get(profile_id)
        return found.model_copy(deep=True) if found else None

    async def get_profile_by_phone(self, phone_e164: str) -> Profile | None:
        for profile in self._profiles.values():
            if profile.phone_e164 == phone_e164:
                return profile.model_copy(deep=True)
        return None

    async def update_profile(self, profile: Profile) -> Profile:
        if profile.id not in self._profiles:
            raise NotFoundError(f"profile {profile.id} not found")
        self._profiles[profile.id] = profile.model_copy(deep=True)
        return profile.model_copy(deep=True)

    async def add_trusted_contact(self, contact: TrustedContact) -> TrustedContact:
        if contact.profile_id not in self._profiles:
            raise NotFoundError(f"profile {contact.profile_id} not found")
        self._contacts[contact.id] = contact.model_copy(deep=True)
        return contact.model_copy(deep=True)

    async def list_trusted_contacts(self, profile_id: UUID) -> list[TrustedContact]:
        return [
            c.model_copy(deep=True) for c in self._contacts.values() if c.profile_id == profile_id
        ]

    # Call sessions

    async def add_session(self, session: CallSession) -> CallSession:
        if session.id in self._sessions:
            raise DuplicateError(f"session {session.id} exists")
        self._sessions[session.id] = session.model_copy(deep=True)
        return session.model_copy(deep=True)

    async def get_session(self, session_id: UUID) -> CallSession | None:
        found = self._sessions.get(session_id)
        return found.model_copy(deep=True) if found else None

    async def update_session(self, session: CallSession) -> CallSession:
        if session.id not in self._sessions:
            raise NotFoundError(f"session {session.id} not found")
        self._sessions[session.id] = session.model_copy(deep=True)
        return session.model_copy(deep=True)

    async def list_open_sessions(self, *, since: datetime) -> list[CallSession]:
        """Non-terminal sessions started at or after `since`, newest first."""
        found = [
            s
            for s in self._sessions.values()
            if s.state not in TERMINAL_SESSION_STATES and s.started_at >= since
        ]
        found.sort(key=lambda s: s.started_at, reverse=True)
        return [s.model_copy(deep=True) for s in found]

    # Clinic options

    async def add_option(self, option: ClinicOption) -> ClinicOption:
        if option.session_id not in self._sessions:
            raise NotFoundError(f"session {option.session_id} not found")
        self._options[option.id] = option.model_copy(deep=True)
        return option.model_copy(deep=True)

    async def get_option(self, option_id: UUID) -> ClinicOption | None:
        found = self._options.get(option_id)
        return found.model_copy(deep=True) if found else None

    async def update_option(self, option: ClinicOption) -> ClinicOption:
        if option.id not in self._options:
            raise NotFoundError(f"option {option.id} not found")
        self._options[option.id] = option.model_copy(deep=True)
        return option.model_copy(deep=True)

    async def list_options(self, session_id: UUID) -> list[ClinicOption]:
        return [
            o.model_copy(deep=True) for o in self._options.values() if o.session_id == session_id
        ]

    # Agent runs

    async def add_run(self, run: AgentRun) -> AgentRun:
        if run.session_id not in self._sessions:
            raise NotFoundError(f"session {run.session_id} not found")
        self._runs[run.id] = run.model_copy(deep=True)
        return run.model_copy(deep=True)

    async def get_run(self, run_id: UUID) -> AgentRun | None:
        found = self._runs.get(run_id)
        return found.model_copy(deep=True) if found else None

    async def update_run(self, run: AgentRun) -> AgentRun:
        if run.id not in self._runs:
            raise NotFoundError(f"run {run.id} not found")
        self._runs[run.id] = run.model_copy(deep=True)
        return run.model_copy(deep=True)

    async def list_runs(self, session_id: UUID) -> list[AgentRun]:
        return [r.model_copy(deep=True) for r in self._runs.values() if r.session_id == session_id]

    # Bookings

    async def add_booking(self, booking: Booking) -> Booking:
        if booking.session_id not in self._sessions:
            raise NotFoundError(f"session {booking.session_id} not found")
        if booking.option_id not in self._options:
            raise NotFoundError(f"option {booking.option_id} not found")
        self._bookings[booking.id] = booking.model_copy(deep=True)
        return booking.model_copy(deep=True)

    async def get_booking_for_session(self, session_id: UUID) -> Booking | None:
        for booking in self._bookings.values():
            if booking.session_id == session_id:
                return booking.model_copy(deep=True)
        return None

    # Events

    async def add_event(
        self, session_id: UUID, kind: EventKind, payload: dict[str, JsonValue] | None = None
    ) -> Event:
        if session_id not in self._sessions:
            raise NotFoundError(f"session {session_id} not found")
        event = Event(
            id=len(self._events) + 1,
            session_id=session_id,
            kind=kind,
            payload=payload or {},
            created_at=utcnow(),
        )
        self._events.append(event)
        return event.model_copy(deep=True)

    async def list_events(self, session_id: UUID, *, after_id: int = 0) -> list[Event]:
        return [
            e.model_copy(deep=True)
            for e in self._events
            if e.session_id == session_id and e.id > after_id
        ]


# ---------------------------------------------------------------------------
# Postgres
# ---------------------------------------------------------------------------

_JSONB_COLUMNS: dict[str, frozenset[str]] = {
    "call_sessions": frozenset({"confirmed_payload"}),
    "clinic_options": frozenset({"slots"}),
    "agent_runs": frozenset({"result"}),
    "events": frozenset({"payload"}),
}


def _row_values(table: str, model: BaseModel) -> dict[str, object]:
    """Column values for a model: enums as text, JSON columns as plain JSON values."""
    data: dict[str, object] = model.model_dump()
    as_json = model.model_dump(mode="json")
    for key, value in data.items():
        if isinstance(value, StrEnum):
            data[key] = value.value
    for key in _JSONB_COLUMNS.get(table, frozenset()):
        data[key] = as_json[key]
    return data


async def _init_connection(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    await conn.set_type_codec(
        "numeric", encoder=str, decoder=float, schema="pg_catalog", format="text"
    )


class PgRepo:
    """Postgres storage through asyncpg. All SQL in the backend lives in this class.

    Table names are constants, never caller input. Values always go in as parameters.
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, dsn: str) -> "PgRepo":
        # statement_cache_size=0 keeps it working through Supabase's transaction pooler.
        pool = await asyncpg.create_pool(
            dsn, min_size=1, max_size=5, statement_cache_size=0, init=_init_connection
        )
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    async def _insert[M: BaseModel](self, table: str, model: M) -> M:
        data = _row_values(table, model)
        columns = ", ".join(data)
        params = ", ".join(f"${i}" for i in range(1, len(data) + 1))
        sql = f"insert into {table} ({columns}) values ({params}) returning *"
        try:
            row = await self._pool.fetchrow(sql, *data.values())
        except asyncpg.UniqueViolationError as exc:
            raise DuplicateError(str(exc)) from exc
        except asyncpg.ForeignKeyViolationError as exc:
            raise NotFoundError(str(exc)) from exc
        return type(model).model_validate(dict(row))

    async def _update[M: BaseModel](self, table: str, model: M, record_id: UUID) -> M:
        data = _row_values(table, model)
        data.pop("id")
        assignments = ", ".join(f"{col} = ${i}" for i, col in enumerate(data, start=2))
        sql = f"update {table} set {assignments} where id = $1 returning *"
        try:
            row = await self._pool.fetchrow(sql, record_id, *data.values())
        except asyncpg.UniqueViolationError as exc:
            raise DuplicateError(str(exc)) from exc
        if row is None:
            raise NotFoundError(f"{table} {record_id} not found")
        return type(model).model_validate(dict(row))

    async def _get[M: BaseModel](self, table: str, cls: type[M], record_id: UUID) -> M | None:
        row = await self._pool.fetchrow(f"select * from {table} where id = $1", record_id)
        return cls.model_validate(dict(row)) if row else None

    async def _list[M: BaseModel](self, sql: str, cls: type[M], *args: object) -> list[M]:
        rows = await self._pool.fetch(sql, *args)
        return [cls.model_validate(dict(r)) for r in rows]

    # Profiles and trusted contacts

    async def add_profile(self, profile: Profile) -> Profile:
        return await self._insert("profiles", profile)

    async def get_profile(self, profile_id: UUID) -> Profile | None:
        return await self._get("profiles", Profile, profile_id)

    async def get_profile_by_phone(self, phone_e164: str) -> Profile | None:
        found = await self._list(
            "select * from profiles where phone_e164 = $1", Profile, phone_e164
        )
        return found[0] if found else None

    async def update_profile(self, profile: Profile) -> Profile:
        return await self._update("profiles", profile, profile.id)

    async def add_trusted_contact(self, contact: TrustedContact) -> TrustedContact:
        return await self._insert("trusted_contacts", contact)

    async def list_trusted_contacts(self, profile_id: UUID) -> list[TrustedContact]:
        return await self._list(
            "select * from trusted_contacts where profile_id = $1 order by name",
            TrustedContact,
            profile_id,
        )

    # Call sessions

    async def add_session(self, session: CallSession) -> CallSession:
        return await self._insert("call_sessions", session)

    async def get_session(self, session_id: UUID) -> CallSession | None:
        return await self._get("call_sessions", CallSession, session_id)

    async def update_session(self, session: CallSession) -> CallSession:
        return await self._update("call_sessions", session, session.id)

    async def list_open_sessions(self, *, since: datetime) -> list[CallSession]:
        return await self._list(
            "select * from call_sessions where not (state = any($1::text[])) "
            "and started_at >= $2 order by started_at desc",
            CallSession,
            [s.value for s in TERMINAL_SESSION_STATES],
            since,
        )

    # Clinic options

    async def add_option(self, option: ClinicOption) -> ClinicOption:
        return await self._insert("clinic_options", option)

    async def get_option(self, option_id: UUID) -> ClinicOption | None:
        return await self._get("clinic_options", ClinicOption, option_id)

    async def update_option(self, option: ClinicOption) -> ClinicOption:
        return await self._update("clinic_options", option, option.id)

    async def list_options(self, session_id: UUID) -> list[ClinicOption]:
        return await self._list(
            "select * from clinic_options where session_id = $1 order by created_at",
            ClinicOption,
            session_id,
        )

    # Agent runs

    async def add_run(self, run: AgentRun) -> AgentRun:
        return await self._insert("agent_runs", run)

    async def get_run(self, run_id: UUID) -> AgentRun | None:
        return await self._get("agent_runs", AgentRun, run_id)

    async def update_run(self, run: AgentRun) -> AgentRun:
        return await self._update("agent_runs", run, run.id)

    async def list_runs(self, session_id: UUID) -> list[AgentRun]:
        return await self._list(
            "select * from agent_runs where session_id = $1 order by started_at",
            AgentRun,
            session_id,
        )

    # Bookings

    async def add_booking(self, booking: Booking) -> Booking:
        return await self._insert("bookings", booking)

    async def get_booking_for_session(self, session_id: UUID) -> Booking | None:
        found = await self._list(
            "select * from bookings where session_id = $1 order by confirmed_at limit 1",
            Booking,
            session_id,
        )
        return found[0] if found else None

    # Events

    async def add_event(
        self, session_id: UUID, kind: EventKind, payload: dict[str, JsonValue] | None = None
    ) -> Event:
        try:
            row = await self._pool.fetchrow(
                "insert into events (session_id, kind, payload) values ($1, $2, $3) returning *",
                session_id,
                kind.value,
                payload or {},
            )
        except asyncpg.ForeignKeyViolationError as exc:
            raise NotFoundError(str(exc)) from exc
        return Event.model_validate(dict(row))

    async def list_events(self, session_id: UUID, *, after_id: int = 0) -> list[Event]:
        return await self._list(
            "select * from events where session_id = $1 and id > $2 order by id",
            Event,
            session_id,
            after_id,
        )
