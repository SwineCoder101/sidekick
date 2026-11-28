"""Every call ends with a wrap-up: one "wrap_up" event, and a message to the caller.

The event holds the outcome, the reason, the rule that matched, which red flags were checked
and a short summary for the GP (no GP record integration yet). Messages:

  FACE_TO_FACE    the existing booking confirmation (sent when the booking is confirmed)
  EMERGENCY_999   the existing alert to the trusted contact (sent by the emergency path)
  anything else   a "next steps" email, by Messenger.next_steps

The trusted contact (next of kin) only hears with the caller's recorded consent.
"""

from uuid import UUID

from pydantic import JsonValue

from app.messaging import Messenger
from app.models import EventKind
from app.repo import Repo
from app.triage import RED_FLAG_CATEGORIES, TriageOutcome


async def write_wrap_up(
    repo: Repo,
    session_id: UUID,
    *,
    caller_words: str | None = None,
    extra: dict[str, JsonValue] | None = None,
) -> bool:
    """Write the call's wrap_up event once. Returns False if it was already written."""
    events = await repo.list_events(session_id)
    if any(e.kind == EventKind.wrap_up for e in events):
        return False
    session = await repo.get_session(session_id)
    if session is None:
        return False
    outcome = session.triage_outcome or "not_triaged"
    words = caller_words or session.problem or ""
    summary = (
        f'Caller\'s own words: "{words}". ' if words else ""
    ) + f"Route: {outcome.replace('_', ' ')}. Reason: {session.triage_reason or 'none recorded'}."
    payload: dict[str, JsonValue] = {
        "outcome": outcome,
        "matched_rule": session.triage_rule,
        "reason": session.triage_reason,
        "red_flags_checked": list(RED_FLAG_CATEGORIES),
        "needs_taxi": session.needs_taxi,
        "gp_summary": summary,
        **(extra or {}),
    }
    await repo.add_event(session_id, EventKind.wrap_up, payload)
    return True


class WrapUpNotifier:
    """The orchestrator's notifier: booking confirmation, then the wrap-up."""

    def __init__(self, repo: Repo, messenger: Messenger) -> None:
        self._repo = repo
        self._messenger = messenger

    async def booked(self, session_id: UUID) -> None:
        await self._messenger.booked(session_id)
        booking = await self._repo.get_booking_for_session(session_id)
        await write_wrap_up(
            self._repo,
            session_id,
            extra={"reference": booking.reference if booking else None},
        )


async def wrap_up_triage(
    repo: Repo, messenger: Messenger, session_id: UUID, outcome: TriageOutcome, caller_words: str
) -> None:
    """Wrap up a call that ends at the decision tree (every outcome but FACE_TO_FACE)."""
    if outcome == TriageOutcome.face_to_face:
        return
    written = await write_wrap_up(repo, session_id, caller_words=caller_words)
    if written and outcome != TriageOutcome.emergency_999:
        await messenger.next_steps(session_id, outcome, caller_words)
