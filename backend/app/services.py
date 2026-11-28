"""Shared wiring for route handlers: the service container and the shared-secret check."""

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from app.config import Settings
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
    clock: Callable[[], datetime] = field(default=utcnow)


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
