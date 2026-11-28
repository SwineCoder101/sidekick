"""Client for the H Company Agents API.

Uses plain HTTP so that session creation, polling and cancellation never block the event loop.
Docs: https://hub.hcompany.ai/agents-api/introduction
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from app.models import HSession

OnChange = Callable[[HSession], Awaitable[None]]


class HAgentsError(RuntimeError):
    """The H Agents API returned an error."""


class HAgentsStartUrlRejected(HAgentsError):
    """H refused the start_url override for this agent."""


def _parse_session(payload: dict[str, Any]) -> HSession:
    raw_status = payload.get("status")
    if isinstance(raw_status, dict):
        status = str(raw_status.get("status", "unknown"))
        error_code = raw_status.get("error_code")
        steps = raw_status.get("steps")
    else:
        status = str(raw_status or "unknown")
        error_code = payload.get("error_code")
        steps = payload.get("steps")
    return HSession(
        id=str(payload["id"]),
        status=status,
        error_code=error_code,
        steps=steps if isinstance(steps, int) else None,
        agent_view_url=payload.get("agent_view_url"),
        latest_answer=payload.get("latest_answer"),
    )


class HAgentsClient:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        agent: str,
        delete_after_min: int | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._agent = agent
        self._delete_after_min = delete_after_min
        self._http = http or httpx.AsyncClient(timeout=30.0)
        self._base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def aclose(self) -> None:
        await self._http.aclose()

    async def create_session(
        self,
        *,
        task: str,
        answer_schema: dict[str, Any],
        max_time_s: int,
        max_steps: int,
        group_id: str,
        idempotency_key: str,
        start_url: str | None = None,
        agent: str | None = None,
    ) -> HSession:
        """Start a session. `agent` names a catalog agent for this session, such as a custom
        agent "sidekick-booker" or a pinned revision "sidekick-booker:3"; default: the client's.

        Overrides replace the agent's own values at their paths, so Sidekick's answer schema
        applies to custom agents too. If H rejects the start_url override (422, for an agent
        without a web environment of that shape), the session is created once more without it;
        the URL is in the task text as well.
        """
        overrides: dict[str, Any] = {"agent.answer_format": answer_schema}
        if start_url:
            overrides["agent.environments[kind=web].start_url"] = start_url
        body: dict[str, Any] = {
            "agent": agent or self._agent,
            "messages": task,
            "timezone": "Europe/London",
            "max_steps": max_steps,
            "max_time_s": max_time_s,
            "queue": True,
            "group_id": group_id,
            "overrides": overrides,
        }
        if self._delete_after_min is not None:
            body["delete_after_min"] = self._delete_after_min
        headers = {**self._headers, "Idempotency-Key": idempotency_key}

        try:
            response = await self._post_with_retry("/sessions", body, headers)
        except HAgentsStartUrlRejected:
            del overrides["agent.environments[kind=web].start_url"]
            headers["Idempotency-Key"] = f"{idempotency_key}:no-start-url"
            response = await self._post_with_retry("/sessions", body, headers)
        return _parse_session(response.json())

    async def _post_with_retry(
        self, path: str, body: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        last: httpx.Response | None = None
        for _attempt in range(2):
            last = await self._http.post(f"{self._base_url}{path}", json=body, headers=headers)
            if last.status_code < 500:
                break
        assert last is not None
        overrides = body.get("overrides")
        if (
            last.status_code == 422
            and isinstance(overrides, dict)
            and "agent.environments[kind=web].start_url" in overrides
            and "start_url" in last.text
        ):
            raise HAgentsStartUrlRejected(last.text[:300])
        if last.status_code >= 400:
            raise HAgentsError(f"POST {path} failed: {last.status_code} {last.text[:300]}")
        return last

    async def get_session(self, session_id: str) -> HSession:
        response = await self._http.get(
            f"{self._base_url}/sessions/{session_id}", headers=self._headers
        )
        if response.status_code >= 400:
            raise HAgentsError(
                f"GET session {session_id} failed: {response.status_code} {response.text[:300]}"
            )
        return _parse_session(response.json())

    async def list_agents(self, *, reserved: bool = False) -> list[dict[str, Any]]:
        """Catalog agents. reserved=False lists the organisation's own (custom) agents,
        reserved=True only the h/ presets. GET /agents, documented at
        https://hub.hcompany.ai/agents-api/agents/list.md"""
        response = await self._http.get(
            f"{self._base_url}/agents",
            headers=self._headers,
            params={"reserved": str(reserved).lower(), "size": 100, "include": "revision"},
        )
        if response.status_code >= 400:
            raise HAgentsError(f"GET /agents failed: {response.status_code} {response.text[:300]}")
        items = response.json().get("items", [])
        return [item for item in items if isinstance(item, dict)]

    async def cancel(self, session_id: str) -> None:
        """Cancel a session. Finished or unknown sessions are treated as already cancelled."""
        response = await self._http.delete(
            f"{self._base_url}/sessions/{session_id}", headers=self._headers
        )
        if response.status_code not in (204, 404) and response.status_code >= 400:
            raise HAgentsError(
                f"DELETE session {session_id} failed: {response.status_code} {response.text[:300]}"
            )

    async def wait_for_terminal(
        self,
        session_id: str,
        *,
        budget_s: float,
        poll_interval_s: float = 3.0,
        on_change: OnChange | None = None,
    ) -> HSession:
        """Poll until the session is terminal. On budget expiry, cancel it and return it."""
        deadline = time.monotonic() + budget_s
        last_status: str | None = None
        while True:
            session = await self.get_session(session_id)
            if session.status != last_status:
                last_status = session.status
                if on_change is not None:
                    await on_change(session)
            if session.is_terminal:
                return session
            if time.monotonic() >= deadline:
                await self.cancel(session_id)
                return await self.get_session(session_id)
            await asyncio.sleep(poll_interval_s)
