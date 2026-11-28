"""Confirmation and alert messages (implementation spec section 11.1). Email only for now.

Sends through Resend (POST https://api.resend.com/emails with from, to, subject and text) when
RESEND_API_KEY is set, and otherwise only records the message. Every message, sent or not, is
written to the events table as message_sent. The reason for the visit goes to the caller only,
never to the trusted contact. Sidekick runs in the browser only, so there is no SMS.
"""

import logging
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


class Messenger:
    def __init__(
        self, repo: Repo, settings: Settings, http: httpx.AsyncClient | None = None
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._http = http

    async def send_email(
        self, session_id: UUID, *, to: str, subject: str, text: str, purpose: str
    ) -> str:
        status = "logged only"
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
