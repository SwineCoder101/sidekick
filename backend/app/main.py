"""FastAPI application entry point.

Run with a single Uvicorn worker: background agent work, per-session locks and the demo's
current call live in-process.
"""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, Request

from app import clinics as clinic_sites
from app import demo, profiles, tools, voice_tools
from app.clinics import ClinicDirectory
from app.config import Settings, get_settings
from app.h_agents import HAgentsClient
from app.messaging import Messenger
from app.models import ClinicCandidate, utcnow
from app.orchestrator import HClient, Orchestrator
from app.repo import MemoryRepo, PgRepo, Repo
from app.seed import clinic_candidates, seed_demo
from app.services import Services, get_services
from app.simulated_agents import SimulatedAgents
from app.state import SessionStateMachine
from app.wrapup import WrapUpNotifier

log = logging.getLogger(__name__)


def build_services(
    settings: Settings,
    repo: Repo,
    h: HClient | None,
    *,
    clinics: ClinicDirectory | None = None,
    candidates: list[ClinicCandidate] | None = None,
    messenger: Messenger | None = None,
    agents_simulated: bool = False,
    research_when_needed: bool = True,
    clock: Callable[[], datetime] = utcnow,
    poll_interval_s: float = 3.0,
) -> Services:
    """Wire the services. research_when_needed=False restores the spec's re-search on every
    change to a search-relevant answer (implementation spec section 8.3)."""
    clinics = clinics or ClinicDirectory(clock=clock)
    messenger = messenger or Messenger(repo, settings)
    machine = SessionStateMachine(repo, booking_hosts=settings.booking_hosts, clock=clock)
    orchestrator = Orchestrator(
        repo,
        machine,
        h,
        settings,
        candidates if candidates is not None else clinic_candidates(settings),
        notifier=WrapUpNotifier(repo, messenger),
        verify_booking=clinics.verify,
        clock=clock,
        poll_interval_s=poll_interval_s,
    )
    if research_when_needed:
        machine.set_research_policy(orchestrator.needs_research)
    return Services(
        settings=settings,
        repo=repo,
        machine=machine,
        orchestrator=orchestrator,
        clinics=clinics,
        messenger=messenger,
        agents_simulated=agents_simulated,
        clock=clock,
    )


def create_app(services: Services | None = None) -> FastAPI:
    """Build the app. Tests pass their own services; otherwise they are built at startup."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if services is not None:
            yield
            return

        settings = get_settings()
        pg: PgRepo | None = None
        repo: Repo
        if settings.database_url:
            pg = await PgRepo.connect(settings.database_url)
            repo = pg
            if settings.demo_mode:
                await seed_demo(repo, settings, consent=True)
        else:
            log.warning("DATABASE_URL is not set: using in-memory storage")
            repo = MemoryRepo()
            if settings.demo_mode:
                await seed_demo(repo, settings, consent=True)

        clinics = ClinicDirectory()
        real_h: HAgentsClient | None = None
        h: HClient
        if settings.agents_simulated:
            log.warning("Using simulated agents (no HAI_API_KEY, or SIMULATE_AGENTS=true)")
            h = SimulatedAgents(clinics)
        else:
            real_h = HAgentsClient(
                api_key=settings.hai_api_key or "",
                base_url=settings.hai_base_url,
                agent=settings.hai_agent,
                delete_after_min=None if settings.demo_mode else 60,
            )
            h = real_h

        built = build_services(
            settings, repo, h, clinics=clinics, agents_simulated=settings.agents_simulated
        )
        app.state.services = built
        try:
            yield
        finally:
            await built.orchestrator.shutdown()
            if real_h is not None:
                await real_h.aclose()
            if pg is not None:
                await pg.close()

    app = FastAPI(title="Sidekick backend", version="0.2.0", lifespan=lifespan)
    if services is not None:
        app.state.services = services
    app.include_router(tools.router)
    app.include_router(voice_tools.router)
    app.include_router(profiles.router)
    app.include_router(demo.router)
    app.include_router(clinic_sites.build_router(lambda request: get_services(request).clinics))

    @app.get("/healthz")
    async def healthz(request: Request) -> dict[str, str | bool]:
        built: Services | None = getattr(request.app.state, "services", None)
        settings = built.settings if built else get_settings()
        return {
            "status": "ok",
            "demo_mode": settings.demo_mode,
            "h_agents_configured": bool(settings.hai_api_key),
            "agents_simulated": built.agents_simulated if built else settings.agents_simulated,
            "elevenlabs_agent_configured": bool(settings.elevenlabs_agent_id),
            "database_configured": bool(settings.database_url),
        }

    return app


app = create_app()
