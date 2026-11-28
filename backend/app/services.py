"""Shared wiring for route handlers: the service container and the shared-secret check."""

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, status

from app.clinics import ClinicDirectory
from app.config import Settings
from app.messaging import Messenger
from app.models import utcnow
from app.orchestrator import Orchestrator
from app.repo import Repo
from app.state import SessionStateMachine


@dataclass
class Services:
    settings: Settings
    repo: Repo
    machine: SessionStateMachine
    orchestrator: Orchestrator
    clinics: ClinicDirectory
    messenger: Messenger
    agents_simulated: bool = False
    clock: Callable[[], datetime] = field(default=utcnow)
    # The demo's current call. The browser phone has no caller number, so tools that arrive
    # without a session_id are matched to this call. One call at a time.
    current_session_id: UUID | None = None


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(get_services)]


def require_secret(
    request: Request,
    x_sidekick_secret: str | None = Header(default=None),
) -> None:
    """Reject requests without the right X-Sidekick-Secret. No secret configured: reject all."""
    expected = get_services(request).settings.tool_shared_secret
    if not expected or not x_sidekick_secret:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or wrong secret")
    if not secrets.compare_digest(x_sidekick_secret.encode(), expected.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or wrong secret")
