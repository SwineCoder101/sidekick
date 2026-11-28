"""Where each decision-tree outcome will hand work to an H agent later. Not built yet.

Each hook is called once, after the decision is stored and the caller has been told where to go
next. Today they only log. When an H task is attached, it must go through the orchestrator,
never start a booking outside FACE_TO_FACE, and must not change what the caller was told.
EMERGENCY_999 has no hook: it uses the existing emergency path. FACE_TO_FACE has no hook: it
hands over to the existing search and booking flow.
"""

import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

from app.triage import TriageDecision, TriageOutcome

log = logging.getLogger(__name__)

Hook = Callable[[UUID, TriageDecision], Awaitable[None]]


async def find_urgent_care(session_id: UUID, decision: TriageDecision) -> None:
    """URGENT_SAME_DAY. Later: an H agent finds the nearest open urgent treatment centre or A&E
    and its opening hours, for the caller and the wrap-up email."""
    log.info("urgent_same_day hook (not built) for %s", session_id)


async def find_pharmacy(session_id: UUID, decision: TriageDecision) -> None:
    """PHARMACY. Later: an H agent finds a nearby pharmacy that offers Pharmacy First and is
    open now."""
    log.info("pharmacy hook (not built) for %s", session_id)


async def book_telephone_appointment(session_id: UUID, decision: TriageDecision) -> None:
    """TELEPHONE_APPOINTMENT. Later: an H agent books a GP telephone appointment, with the same
    read-back and spoken-yes guards as face-to-face booking."""
    log.info("telephone_appointment hook (not built) for %s", session_id)


async def request_gp_callback(session_id: UUID, decision: TriageDecision) -> None:
    """URGENT_GP_CALLBACK. Later: an H agent asks the GP practice for an urgent callback."""
    log.info("urgent_gp_callback hook (not built) for %s", session_id)


OUTCOME_HOOKS: dict[TriageOutcome, Hook] = {
    TriageOutcome.urgent_same_day: find_urgent_care,
    TriageOutcome.pharmacy: find_pharmacy,
    TriageOutcome.telephone_appointment: book_telephone_appointment,
    TriageOutcome.urgent_gp_callback: request_gp_callback,
}
