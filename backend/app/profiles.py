"""Onboarding: the trusted contact creates a profile (implementation spec section 8.10).

Protected by X-Sidekick-Secret for the hackathon. Phone numbers are stored in E.164.
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.models import Profile, TrustedContact, normalise_phone_e164
from app.repo import DuplicateError
from app.services import ServicesDep, require_secret

router = APIRouter(dependencies=[Depends(require_secret)])


class TrustedContactIn(BaseModel):
    name: str = Field(min_length=1)
    phone: str | None = None
    email: str = Field(min_length=3)


class ProfileIn(BaseModel):
    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    date_of_birth: date
    address: str = Field(min_length=1)
    postcode: str = Field(min_length=2)
    phone: str = Field(min_length=6)
    email: str | None = None
    trusted_contact: TrustedContactIn


class ProfileCreated(BaseModel):
    ok: bool = True
    profile_id: str
    trusted_contact_id: str


@router.post("/profiles", status_code=status.HTTP_201_CREATED)
async def create_profile(body: ProfileIn, services: ServicesDep) -> ProfileCreated:
    try:
        profile = await services.repo.add_profile(
            Profile(
                first_name=body.first_name.strip(),
                last_name=body.last_name.strip(),
                date_of_birth=body.date_of_birth,
                address=body.address.strip(),
                postcode=body.postcode.strip().upper(),
                phone_e164=normalise_phone_e164(body.phone),
                email=body.email,
            )
        )
    except DuplicateError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "this phone number is already set up"
        ) from exc
    contact = body.trusted_contact
    saved = await services.repo.add_trusted_contact(
        TrustedContact(
            profile_id=profile.id,
            name=contact.name.strip(),
            phone_e164=normalise_phone_e164(contact.phone) if contact.phone else None,
            email=contact.email,
        )
    )
    return ProfileCreated(profile_id=str(profile.id), trusted_contact_id=str(saved.id))
