"""Application settings, loaded from the environment and an optional .env file."""

from functools import lru_cache
from urllib.parse import urlparse

from pydantic import ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    demo_mode: bool = True

    hai_api_key: str | None = None
    hai_base_url: str = "https://agp.eu.hcompany.ai/api/v2"
    hai_agent: str = "h/web-surfer-flash"
    hai_max_concurrent: int = 3
    search_max_time_s: int = 120
    booking_max_time_s: int = 180

    public_base_url: str | None = None
    mock_clinic_url: str = "http://localhost:5174"
    booking_host_allowlist: str = ""

    tool_shared_secret: str | None = None

    # Postgres connection string. When unset the app uses the in-memory repository.
    database_url: str | None = None

    # Contact details for the invented demo profile. Point them at your own test phones.
    demo_caller_number: str | None = None
    demo_email: str | None = None
    demo_contact_number: str | None = None
    demo_contact_email: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object, info: ValidationInfo) -> object:
        """`KEY=` in .env means not set: use the default, never an empty secret."""
        if isinstance(value, str) and not value.strip() and info.field_name:
            return cls.model_fields[info.field_name].default
        return value

    @property
    def mock_clinic_host(self) -> str | None:
        return urlparse(self.mock_clinic_url).hostname

    @property
    def booking_hosts(self) -> frozenset[str]:
        """Hosts a booking task may target.

        In demo mode this is only the mock clinic's host, whatever BOOKING_HOST_ALLOWLIST says.
        Outside demo mode it is BOOKING_HOST_ALLOWLIST, and an empty list allows nothing.
        """
        if self.demo_mode:
            host = self.mock_clinic_host
            return frozenset({host.lower()}) if host else frozenset()
        return frozenset(
            h.strip().lower() for h in self.booking_host_allowlist.split(",") if h.strip()
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
