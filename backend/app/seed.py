"""The invented demo profile and the clinic sites the search may visit.

Everything here is made up. Phone numbers default to Ofcom's range reserved for drama
(07700 900000 to 900999) and emails to example.com. Set DEMO_CALLER_NUMBER and friends in .env
to route calls and messages to your own test phones.
"""

from datetime import date
from uuid import UUID

from app.clinics import CLINICS
from app.config import Settings
from app.models import ClinicCandidate, Profile, TrustedContact, normalise_phone_e164, utcnow
from app.repo import Repo

FALLBACK_CALLER_NUMBER = "+447700900123"
FALLBACK_CONTACT_NUMBER = "+447700900456"
FALLBACK_EMAIL = "margaret@example.com"
FALLBACK_CONTACT_EMAIL = "sarah@example.com"


def demo_profile(settings: Settings) -> Profile:
    """Margaret Example. Consent is not recorded, so her first call takes the consent path."""
    return Profile(
        first_name="Margaret",
        last_name="Example",
        date_of_birth=date(1948, 3, 14),
        address="1 Example Street, London",
        postcode="E16 1AA",
        phone_e164=normalise_phone_e164(settings.demo_caller_number or FALLBACK_CALLER_NUMBER),
        email=settings.demo_email or FALLBACK_EMAIL,
    )


def demo_trusted_contact(settings: Settings, profile_id: UUID) -> TrustedContact:
    """Sarah Example, Margaret's daughter."""
    return TrustedContact(
        profile_id=profile_id,
        name="Sarah Example",
        phone_e164=normalise_phone_e164(settings.demo_contact_number or FALLBACK_CONTACT_NUMBER),
        email=settings.demo_contact_email or FALLBACK_CONTACT_EMAIL,
    )


def clinic_candidates(settings: Settings) -> list[ClinicCandidate]:
    """CLINIC_CANDIDATES: the three mock clinics this backend serves at {clinics_url}/<slug>.

    The owner adds real clinic sites only after reading their terms (implementation spec
    section 12). Booking stays restricted to the mock clinics by the allow-list regardless.
    """
    return [
        ClinicCandidate(
            name=clinic.name,
            url=f"{settings.clinics_url}/{slug}",
            distance_miles=clinic.distance_miles,
        )
        for slug, clinic in CLINICS.items()
    ]


async def seed_demo(repo: Repo, settings: Settings, *, consent: bool = False) -> Profile:
    """Load the demo profile and trusted contact. Safe to run more than once.

    consent=True records Margaret's consent as already given, for the browser demo, whose
    agent prompt has no consent step. The phone path (M5) asks for it on the first call.
    """
    profile = demo_profile(settings)
    if consent:
        profile.consent_given_at = utcnow()
    existing = await repo.get_profile_by_phone(profile.phone_e164)
    if existing is not None:
        if consent and existing.consent_given_at is None:
            existing.consent_given_at = utcnow()
            existing = await repo.update_profile(existing)
        return existing
    saved = await repo.add_profile(profile)
    await repo.add_trusted_contact(demo_trusted_contact(settings, saved.id))
    return saved
