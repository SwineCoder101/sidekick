"""Load the invented demo profile and trusted contact. Safe to run more than once.

Usage (from backend/):
    uv run python -m scripts.seed_demo

With DATABASE_URL set this writes to Postgres. Without it there is nothing persistent to seed
(the app seeds its in-memory store at startup in demo mode), so it only shows what would load.
Phone numbers and emails are masked in the output.
"""

import asyncio

from app.config import get_settings
from app.repo import MemoryRepo, PgRepo, Repo
from app.seed import seed_demo


def _mask(value: str | None) -> str:
    if not value:
        return "(none)"
    return value[:3] + "*" * max(len(value) - 6, 0) + value[-3:]


async def main() -> None:
    settings = get_settings()
    pg: PgRepo | None = None
    repo: Repo
    if settings.database_url:
        pg = await PgRepo.connect(settings.database_url)
        repo = pg
        target = "Postgres"
    else:
        repo = MemoryRepo()
        target = "memory only (DATABASE_URL is not set, nothing was saved)"
    try:
        profile = await seed_demo(repo, settings)
        contacts = await repo.list_trusted_contacts(profile.id)
    finally:
        if pg is not None:
            await pg.close()

    print(f"target: {target}")
    print(f"profile: {profile.first_name} {profile.last_name} ({profile.id})")
    print(f"  phone: {_mask(profile.phone_e164)}  email: {_mask(profile.email)}")
    print(f"  consent recorded: {profile.consent_given_at is not None}")
    for contact in contacts:
        print(f"trusted contact: {contact.name}  phone: {_mask(contact.phone_e164)}")


if __name__ == "__main__":
    asyncio.run(main())
