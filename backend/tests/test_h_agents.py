import json

import httpx
import pytest
import respx

from app.h_agents import HAgentsClient, HAgentsError

BASE = "https://agp.eu.hcompany.ai/api/v2"
SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}}


def session_payload(status: str, **extra: object) -> dict:
    return {
        "id": "sess_1",
        "status": {"status": status, "error_code": extra.pop("error_code", None), "steps": 4},
        "agent_view_url": "https://platform.hcompany.ai/sessions/sess_1",
        "latest_answer": extra.pop("latest_answer", None),
    }


@pytest.fixture
async def client():
    c = HAgentsClient(api_key="test-key", base_url=BASE, agent="h/web-surfer-flash")
    yield c
    await c.aclose()


async def create(client: HAgentsClient, **overrides: object):
    args = {
        "task": "do the thing",
        "answer_schema": SCHEMA,
        "max_time_s": 120,
        "max_steps": 40,
        "group_id": "call-1",
        "idempotency_key": "key-1",
        "start_url": "https://clinic.example",
    }
    args.update(overrides)
    return await client.create_session(**args)


@respx.mock
async def test_create_session_sends_expected_request(client: HAgentsClient) -> None:
    route = respx.post(f"{BASE}/sessions").mock(
        return_value=httpx.Response(201, json=session_payload("pending"))
    )
    session = await create(client)

    request = route.calls.last.request
    body = json.loads(request.content)
    assert request.headers["Authorization"] == "Bearer test-key"
    assert request.headers["Idempotency-Key"] == "key-1"
    assert body["agent"] == "h/web-surfer-flash"
    assert body["messages"] == "do the thing"
    assert body["timezone"] == "Europe/London"
    assert body["max_time_s"] == 120
    assert body["max_steps"] == 40
    assert body["queue"] is True
    assert body["group_id"] == "call-1"
    assert body["overrides"]["agent.answer_format"] == SCHEMA
    assert body["overrides"]["agent.environments[kind=web].start_url"] == "https://clinic.example"
    assert "delete_after_min" not in body
    assert session.id == "sess_1"
    assert session.status == "pending"
    assert session.agent_view_url.endswith("sess_1")


@respx.mock
async def test_create_session_omits_start_url_and_sets_retention() -> None:
    route = respx.post(f"{BASE}/sessions").mock(
        return_value=httpx.Response(201, json=session_payload("pending"))
    )
    client = HAgentsClient(api_key="k", base_url=BASE, agent="a", delete_after_min=60)
    await create(client, start_url=None)
    await client.aclose()

    body = json.loads(route.calls.last.request.content)
    assert "agent.environments[kind=web].start_url" not in body["overrides"]
    assert body["delete_after_min"] == 60


@respx.mock
async def test_create_session_retries_once_on_server_error(client: HAgentsClient) -> None:
    route = respx.post(f"{BASE}/sessions").mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(201, json=session_payload("pending")),
        ]
    )
    await create(client)
    assert route.call_count == 2
    keys = {call.request.headers["Idempotency-Key"] for call in route.calls}
    assert keys == {"key-1"}


@respx.mock
async def test_create_session_raises_on_client_error(client: HAgentsClient) -> None:
    respx.post(f"{BASE}/sessions").mock(return_value=httpx.Response(422, text="bad timezone"))
    with pytest.raises(HAgentsError):
        await create(client)


@respx.mock
@pytest.mark.parametrize("terminal", ["completed", "failed", "timed_out", "interrupted"])
async def test_wait_for_terminal_polls_until_done(client: HAgentsClient, terminal: str) -> None:
    respx.get(f"{BASE}/sessions/sess_1").mock(
        side_effect=[
            httpx.Response(200, json=session_payload("pending")),
            httpx.Response(200, json=session_payload("running")),
            httpx.Response(200, json=session_payload(terminal, latest_answer={"x": "y"})),
        ]
    )
    seen: list[str] = []

    async def on_change(session) -> None:
        seen.append(session.status)

    final = await client.wait_for_terminal(
        "sess_1", budget_s=30, poll_interval_s=0, on_change=on_change
    )
    assert final.status == terminal
    assert final.latest_answer == {"x": "y"}
    assert seen == ["pending", "running", terminal]


@respx.mock
async def test_wait_for_terminal_cancels_when_budget_expires(client: HAgentsClient) -> None:
    get_route = respx.get(f"{BASE}/sessions/sess_1").mock(
        side_effect=[
            httpx.Response(200, json=session_payload("running")),
            httpx.Response(200, json=session_payload("interrupted")),
        ]
    )
    delete_route = respx.delete(f"{BASE}/sessions/sess_1").mock(return_value=httpx.Response(204))

    final = await client.wait_for_terminal("sess_1", budget_s=0, poll_interval_s=0)
    assert delete_route.called
    assert get_route.call_count == 2
    assert final.status == "interrupted"


@respx.mock
@pytest.mark.parametrize("status_code", [204, 404])
async def test_cancel_tolerates_finished_and_unknown(client: HAgentsClient, status_code: int):
    respx.delete(f"{BASE}/sessions/sess_1").mock(return_value=httpx.Response(status_code))
    await client.cancel("sess_1")


@respx.mock
async def test_status_as_plain_string_is_accepted(client: HAgentsClient) -> None:
    respx.get(f"{BASE}/sessions/sess_1").mock(
        return_value=httpx.Response(200, json={"id": "sess_1", "status": "completed"})
    )
    session = await client.get_session("sess_1")
    assert session.is_terminal
