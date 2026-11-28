"""Shared helpers for the command-line scripts."""

import sys
import time

from app.config import get_settings
from app.h_agents import HAgentsClient
from app.models import HSession


def make_client() -> HAgentsClient:
    settings = get_settings()
    if not settings.hai_api_key:
        sys.exit("HAI_API_KEY is not set. Add it to .env first.")
    return HAgentsClient(
        api_key=settings.hai_api_key,
        base_url=settings.hai_base_url,
        agent=settings.hai_agent,
    )


async def report_change(session: HSession) -> None:
    print(f"  status: {session.status}", flush=True)


class Stopwatch:
    def __init__(self) -> None:
        self._start = time.monotonic()

    @property
    def seconds(self) -> float:
        return round(time.monotonic() - self._start, 1)
