"""List the custom agents in your H organisation, to find the names to put in .env.

Usage (from backend/):
    uv run python -m scripts.list_agents

Prints each agent's catalog name (what HAI_AVAILABILITY_AGENT and HAI_BOOKING_AGENT take),
its revision, skills and subagents. Read-only. Needs HAI_API_KEY.
"""

import asyncio

from scripts._common import make_client


async def main() -> None:
    client = make_client()
    try:
        agents = await client.list_agents(reserved=False)
    finally:
        await client.aclose()
    if not agents:
        print("No custom agents found for this API key's organisation.")
        return
    for agent in agents:
        revision = next((agent[k] for k in agent if "revision" in k), "?")
        skills = [
            s if isinstance(s, str) else s.get("name", "inline") for s in agent.get("skills") or []
        ]
        subagents = [
            s if isinstance(s, str) else s.get("name", "inline")
            for s in agent.get("subagents") or []
        ]
        print(f"{agent.get('name')}  (revision {revision})")
        print(f"  {str(agent.get('description') or '')[:100]}")
        print(f"  skills: {', '.join(skills) or 'none'}")
        if subagents:
            print(f"  subagents: {', '.join(subagents)}")
        print(f"  own answer_format: {'yes' if agent.get('answer_format') else 'no'}")


if __name__ == "__main__":
    asyncio.run(main())
