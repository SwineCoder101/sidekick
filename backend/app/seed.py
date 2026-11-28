"""The invented demo profile and the clinic sites the search may visit.

Everything here is made up. Phone numbers default to Ofcom's range reserved for drama
(07700 900000 to 900999) and emails to example.com. Set DEMO_CALLER_NUMBER and friends in .env
to route calls and messages to your own test phones.
"""

from datetime import date
from uuid import UUID

from app.config import Settings
from app.models import ClinicCandidate, Profile, TrustedContact, normalise_phone_e164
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
    """CLINIC_CANDIDATES: the mock clinic, served twice under different names and paths.

    The owner adds real clinic sites only after reading their terms (implementation spec
    section 12). Booking stays restricted to the mock clinic by the allow-list regardless.
    """
    base = settings.mock_clinic_url.rstrip("/")
    return [
        ClinicCandidate(
            name="Harbourside Example Clinic",
            url=f"{base}/index.html",
            distance_miles=1.2,
        ),
        ClinicCandidate(
            name="Canal Street Example Practice",
            url=f"{base}/index.html?clinic=b",
            distance_miles=2.4,
        ),
    ]


async def seed_demo(repo: Repo, settings: Settings) -> Profile:
    """Load the demo profile and trusted contact. Safe to run more than once."""
    profile = demo_profile(settings)
    existing = await repo.get_profile_by_phone(profile.phone_e164)
    if existing is not None:
        return existing
    saved = await repo.add_profile(profile)
    await repo.add_trusted_contact(demo_trusted_contact(settings, saved.id))
    return saved
