"""Confirmation and alert messages (implementation spec section 11.1). Email only for now.

Sends through Resend (POST https://api.resend.com/emails with from, to, subject and text) when
RESEND_API_KEY is set. Either way, every message is delivered to the demo mailbox (/mail) and
written to the events table as message_sent. The reason for the visit goes to the caller only,
never to the trusted contact. Sidekick runs in the browser only, so there is no SMS.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings
from app.models import EventKind
from app.repo import Repo

log = logging.getLogger(__name__)
UK = ZoneInfo("Europe/London")
RESEND_URL = "https://api.resend.com/emails"

#: The written "where to go next" for outcomes that end at the decision tree.
NEXT_STEPS: dict[str, str] = {
    "urgent_same_day": (
        "Sidekick advised getting care today: call NHS 111, or go to an urgent treatment "
        "centre or A&E."
    ),
    "pharmacy": (
        "Sidekick advised seeing a pharmacist, without a GP appointment. Any pharmacy that "
        "offers the NHS Pharmacy First service can help. If things get worse, call NHS 111."
    ),
    "telephone_appointment": (
        "Sidekick noted that a telephone appointment with a GP fits this request. Sidekick did "
        "not book one: please ring the GP practice and ask for a telephone appointment."
    ),
    "urgent_gp_callback": (
        "Sidekick could not safely decide where to send you, so it advised ringing the GP "
        "practice today and asking for an urgent call back. If things get worse, call NHS 111."
    ),
}

PAYMENT_TEXT = {
    "at_visit": "at the clinic on the day",
    "prepay": "in advance",
    "unknown": "as the clinic asks",
}


def _date_long(moment: datetime) -> str:
    local = moment.astimezone(UK)
    return f"{local:%A} {local.day} {local:%B %Y}"


def _time(moment: datetime) -> str:
    return f"{moment.astimezone(UK):%H:%M}"


@dataclass(frozen=True)
class MailItem:
    to: str
    subject: str
    text: str
    status: str
    purpose: str
    at: datetime


@dataclass
class Mailbox:
    """The demo mail server: every email Sidekick sends lands here, shown at /mail.

    In memory, newest last, capped. Works locally and on Render without any mail provider.
    """

    items: list[MailItem] = field(default_factory=list)
    limit: int = 200

    def deliver(self, item: MailItem) -> None:
        self.items.append(item)
        del self.items[: -self.limit]

    def clear(self) -> None:
        self.items.clear()


class Messenger:
    def __init__(
        self,
        repo: Repo,
        settings: Settings,
        http: httpx.AsyncClient | None = None,
        mailbox: Mailbox | None = None,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._http = http
        self.mailbox = mailbox or Mailbox()

    async def send_email(
        self, session_id: UUID, *, to: str, subject: str, text: str, purpose: str
    ) -> str:
        status = "in demo mailbox"
        if self._settings.resend_api_key:
            try:
                client = self._http or httpx.AsyncClient(timeout=15.0)
                try:
                    response = await client.post(
                        RESEND_URL,
                        headers={"Authorization": f"Bearer {self._settings.resend_api_key}"},
                        json={
                            "from": self._settings.email_from,
                            "to": [to],
                            "subject": subject,
                            "text": text,
                        },
                    )
                finally:
                    if self._http is None:
                        await client.aclose()
                status = (
                    "sent" if response.status_code < 300 else f"failed ({response.status_code})"
                )
            except httpx.HTTPError as exc:
                status = f"failed ({type(exc).__name__})"
        if status.startswith("failed"):
            log.warning("email %s for session %s: %s", purpose, session_id, status)
        self.mailbox.deliver(
            MailItem(
                to=to,
                subject=subject,
                text=text,
                status=status,
                purpose=purpose,
                at=datetime.now(UK),
            )
        )
        await self._repo.add_event(
            session_id,
            EventKind.message_sent,
            {
                "channel": "email",
                "to": to,
                "subject": subject,
                "status": status,
                "purpose": purpose,
            },
        )
        return status

    async def _already_sent(self, session_id: UUID, purpose: str) -> bool:
        return any(
            e.kind == EventKind.message_sent and e.payload.get("purpose") == purpose
            for e in await self._repo.list_events(session_id)
        )

    async def booked(self, session_id: UUID) -> None:
        """Send the booking confirmation once, to the caller and each trusted contact."""
        if await self._already_sent(session_id, "booked"):
            return
        session = await self._repo.get_session(session_id)
        booking = await self._repo.get_booking_for_session(session_id)
        if session is None or booking is None or session.profile_id is None:
            return
        option = await self._repo.get_option(booking.option_id)
        profile = await self._repo.get_profile(session.profile_id)
        if option is None or profile is None:
            return
        contacts = await self._repo.list_trusted_contacts(profile.id)

        price = f"£{option.price_gbp:g}" if option.price_gbp is not None else "see the clinic"
        facts = [
            f"Patient: {profile.first_name} {profile.last_name}",
            f"Clinic: {option.clinic_name}",
            f"Address: {option.address}",
            f"Date: {_date_long(booking.slot_start)}",
            f"Time: {_time(booking.slot_start)}",
            f"Reference: {booking.reference}",
            f"Price: {price}, paid {PAYMENT_TEXT[option.payment]}",
            f"To cancel or change, ring the clinic on {option.phone} and quote the reference.",
        ]
        footer = "\nSidekick never asks for card details, passwords or bank information."
        subject = (
            f"Appointment booked: {option.clinic_name}, {_date_long(booking.slot_start)} "
            f"at {_time(booking.slot_start)}"
        )
        if profile.email:
            reason = f"Reason for the visit: {session.problem}" if session.problem else ""
            text = "\n".join([*facts, reason, footer]).replace("\n\n\n", "\n\n")
            await self.send_email(
                session_id, to=profile.email, subject=subject, text=text, purpose="booked"
            )
        for contact in contacts:
            text = "\n".join(
                [
                    f"A copy for {contact.name}, sent with {profile.first_name}'s agreement.",
                    *facts,
                    footer,
                ]
            )
            await self.send_email(
                session_id,
                to=contact.email,
                subject=f"Copy: {subject}",
                text=text,
                purpose="booked",
            )

    async def next_steps(self, session_id: UUID, outcome: str, caller_words: str) -> None:
        """After a call that ends at the decision tree: where to go next, in writing.

        To the caller, with her own words; to the trusted contact only with her recorded
        consent, and without health detail. Never a diagnosis or treatment advice.
        """
        if await self._already_sent(session_id, "next_steps"):
            return
        session = await self._repo.get_session(session_id)
        if session is None or session.profile_id is None:
            return
        profile = await self._repo.get_profile(session.profile_id)
        if profile is None:
            return
        advice = NEXT_STEPS.get(outcome)
        if advice is None:
            return
        subject = "Sidekick: what to do next after your call"
        footer = (
            "\nIf you feel much worse or think it is an emergency, call 999.\n"
            "Sidekick never asks for card details, passwords or bank information."
        )
        if profile.email:
            words = f'What you told Sidekick: "{caller_words}"\n' if caller_words else ""
            await self.send_email(
                session_id,
                to=profile.email,
                subject=subject,
                text=f"Hello {profile.first_name},\n\n{advice}\n\n{words}{footer}",
                purpose="next_steps",
            )
        if profile.consent_given_at is None:
            return
        for contact in await self._repo.list_trusted_contacts(profile.id):
            await self.send_email(
                session_id,
                to=contact.email,
                subject=f"Sidekick: {profile.first_name} called today",
                text=(
                    f"{profile.first_name} called Sidekick today, and agreed that you can be told."
                    f"\n\nWhat Sidekick advised:\n{advice}\n{footer}"
                ),
                purpose="next_steps",
            )

    async def emergency(self, session_id: UUID) -> None:
        """Alert the trusted contacts. Says no more than the spec's wording: no health detail."""
        if await self._already_sent(session_id, "emergency"):
            return
        session = await self._repo.get_session(session_id)
        if session is None or session.profile_id is None:
            return
        profile = await self._repo.get_profile(session.profile_id)
        if profile is None:
            return
        at = datetime.now(UK).strftime("%H:%M")
        text = (
            f"Sidekick: {profile.first_name} mentioned something that sounded urgent during a "
            f"call at {at} and was advised to ring 999. Please check on her."
        )
        for contact in await self._repo.list_trusted_contacts(profile.id):
            await self.send_email(
                session_id,
                to=contact.email,
                subject=f"Sidekick alert: please check on {profile.first_name}",
                text=text,
                purpose="emergency",
            )
