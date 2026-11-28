import pytest

from app.config import Settings
from app.models import normalise_phone_e164
from app.repo import MemoryRepo
from app.seed import clinic_candidates, demo_profile, seed_demo


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)


def test_demo_profile_is_invented_and_falls_back_to_drama_numbers() -> None:
    profile = demo_profile(settings())
    assert (profile.first_name, profile.last_name) == ("Margaret", "Example")
    assert profile.date_of_birth.isoformat() == "1948-03-14"
    assert profile.postcode == "E16 1AA"
    assert profile.phone_e164.startswith("+447700900")
    assert profile.email is not None and profile.email.endswith("@example.com")
    assert profile.consent_given_at is None


def test_demo_profile_uses_configured_contact_details() -> None:
    profile = demo_profile(settings(demo_caller_number="07700 900321", demo_email="m@example.org"))
    assert profile.phone_e164 == "+447700900321"
    assert profile.email == "m@example.org"


async def test_seed_demo_is_idempotent_and_adds_trusted_contact() -> None:
    repo = MemoryRepo()
    first = await seed_demo(repo, settings())
    second = await seed_demo(repo, settings())
    assert first.id == second.id
    contacts = await repo.list_trusted_contacts(first.id)
    assert len(contacts) == 1
    assert contacts[0].name == "Sarah Example"
    assert contacts[0].email.endswith("@example.com")


def test_clinic_candidates_are_the_three_mock_clinics_on_this_backend() -> None:
    s = settings(public_base_url="https://sidekick-backend.onrender.com/")
    candidates = clinic_candidates(s)
    assert [c.url for c in candidates] == [
        "https://sidekick-backend.onrender.com/clinics/harbour",
        "https://sidekick-backend.onrender.com/clinics/oldstreet",
        "https://sidekick-backend.onrender.com/clinics/shoreditch",
    ]
    assert len({c.name for c in candidates}) == 3
    assert s.booking_hosts == frozenset({"sidekick-backend.onrender.com"})


def test_mock_clinic_url_overrides_where_the_clinics_are() -> None:
    s = settings(public_base_url="https://a.example", mock_clinic_url="https://b.example/clinics/")
    assert clinic_candidates(s)[0].url == "https://b.example/clinics/harbour"
    assert s.booking_hosts == frozenset({"b.example"})


def test_demo_mode_allow_list_is_only_the_mock_clinic() -> None:
    s = settings(
        demo_mode=True,
        mock_clinic_url="https://sidekick-mock-clinic.onrender.com",
        booking_host_allowlist="real-clinic.example.co.uk",
    )
    assert s.booking_hosts == frozenset({"sidekick-mock-clinic.onrender.com"})


def test_live_mode_allow_list_comes_from_settings_and_defaults_to_nothing() -> None:
    assert settings(demo_mode=False).booking_hosts == frozenset()
    s = settings(demo_mode=False, booking_host_allowlist=" A.example , b.example,")
    assert s.booking_hosts == frozenset({"a.example", "b.example"})


def test_normalise_phone_e164() -> None:
    for raw in ("07700 900123", "+44 7700 900123", "447700900123", "0044 7700 900123"):
        assert normalise_phone_e164(raw) == "+447700900123"


def test_blank_env_values_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    mp = monkeypatch
    for key in ("DATABASE_URL", "TOOL_SHARED_SECRET", "BOOKING_HOST_ALLOWLIST", "MOCK_CLINIC_URL"):
        mp.setenv(key, "")
    s = Settings(_env_file=None)
    assert s.database_url is None
    assert s.tool_shared_secret is None
    assert s.booking_host_allowlist == ""
    assert s.mock_clinic_url is None
    assert s.clinics_url == "http://localhost:8000/clinics"


async def test_seed_demo_with_consent_fixes_an_existing_profile() -> None:
    repo = MemoryRepo()
    first = await seed_demo(repo, settings())
    assert first.consent_given_at is None
    again = await seed_demo(repo, settings(), consent=True)
    assert again.id == first.id and again.consent_given_at is not None
