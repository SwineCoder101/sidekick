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
    # Custom agents built on the H platform, by catalog name (optionally "name:revision").
    # Empty: use HAI_AGENT for that task.
    hai_availability_agent: str | None = None
    hai_booking_agent: str | None = None
    hai_max_concurrent: int = 3
    search_max_time_s: int = 120
    booking_max_time_s: int = 180

    # Public HTTPS address of this backend. ElevenLabs and H's cloud browsers reach it here.
    public_base_url: str | None = None
    # Where the mock clinic pages live. Defaults to {PUBLIC_BASE_URL}/clinics, served by this
    # backend. Set it only to point the agents somewhere else.
    mock_clinic_url: str | None = None
    booking_host_allowlist: str = ""

    tool_shared_secret: str | None = None

    # ElevenLabs agent used by the /phone page (a public agent, so no key is needed there).
    elevenlabs_agent_id: str | None = None
    # Run simulated agents instead of H, even with HAI_API_KEY set. Without a key they are
    # always simulated.
    simulate_agents: bool = False

    # Confirmation and alert emails. Without RESEND_API_KEY emails are logged, not sent.
    resend_api_key: str | None = None
    email_from: str = "Sidekick <onboarding@resend.dev>"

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
    def base_url(self) -> str:
        return (self.public_base_url or "http://localhost:8000").rstrip("/")

    @property
    def clinics_url(self) -> str:
        """Base address of the mock clinic sites: {clinics_url}/<slug>."""
        return (self.mock_clinic_url or f"{self.base_url}/clinics").rstrip("/")

    @property
    def mock_clinic_host(self) -> str | None:
        return urlparse(self.clinics_url).hostname

    def agent_for(self, task: str) -> str:
        """The H agent that runs a Sidekick task: get_availability or book_slot."""
        if task == "get_availability" and self.hai_availability_agent:
            return self.hai_availability_agent
        if task == "book_slot" and self.hai_booking_agent:
            return self.hai_booking_agent
        return self.hai_agent

    @property
    def agents_simulated(self) -> bool:
        return self.simulate_agents or not self.hai_api_key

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
