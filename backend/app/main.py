"""FastAPI application entry point.

Run with a single Uvicorn worker: background agent work and per-session locks live in-process.
"""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, Request

from app import profiles, tools
from app.config import Settings, get_settings
from app.h_agents import HAgentsClient
from app.models import utcnow
from app.orchestrator import HClient, Orchestrator
from app.repo import MemoryRepo, PgRepo, Repo
from app.seed import clinic_candidates, seed_demo
from app.services import Services
from app.state import SessionStateMachine

log = logging.getLogger(__name__)


def build_services(
    settings: Settings,
    repo: Repo,
    h: HClient | None,
    *,
    clock: Callable[[], datetime] = utcnow,
    poll_interval_s: float = 3.0,
) -> Services:
    machine = SessionStateMachine(repo, booking_hosts=settings.booking_hosts, clock=clock)
    orchestrator = Orchestrator(
        repo,
        machine,
        h,
        settings,
        clinic_candidates(settings),
        clock=clock,
        poll_interval_s=poll_interval_s,
    )
    return Services(
        settings=settings, repo=repo, machine=machine, orchestrator=orchestrator, clock=clock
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
        else:
            log.warning("DATABASE_URL is not set: using in-memory storage")
            repo = MemoryRepo()
            if settings.demo_mode:
                await seed_demo(repo, settings)

        h: HAgentsClient | None = None
        if settings.hai_api_key:
            h = HAgentsClient(
                api_key=settings.hai_api_key,
                base_url=settings.hai_base_url,
                agent=settings.hai_agent,
                delete_after_min=None if settings.demo_mode else 60,
            )
        else:
            log.warning("HAI_API_KEY is not set: agent runs will fail with h_not_configured")

        built = build_services(settings, repo, h)
        app.state.services = built
        try:
            yield
        finally:
            await built.orchestrator.shutdown()
            if h is not None:
                await h.aclose()
            if pg is not None:
                await pg.close()

    app = FastAPI(title="Sidekick backend", version="0.1.0", lifespan=lifespan)
    if services is not None:
        app.state.services = services
    app.include_router(tools.router)
    app.include_router(profiles.router)

    @app.get("/healthz")
    async def healthz(request: Request) -> dict[str, str | bool]:
        built: Services | None = getattr(request.app.state, "services", None)
        settings = built.settings if built else get_settings()
        return {
            "status": "ok",
            "demo_mode": settings.demo_mode,
            "h_agents_configured": bool(settings.hai_api_key),
            "database_configured": bool(settings.database_url),
        }

    return app


app = create_app()
