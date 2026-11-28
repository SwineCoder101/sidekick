"""Run one availability task against a clinic site and print the result.

Usage (from backend/):
    uv run python -m scripts.try_availability [--url https://<backend>/clinics/oldstreet]

The default URL is {PUBLIC_BASE_URL}/clinics/harbour, served by the backend itself.
"""

import argparse
import asyncio
import uuid
from datetime import datetime, timedelta

from app.config import get_settings
from app.models import Availability, answer_schema
from app.tasks import (
    AVAILABILITY_MAX_STEPS,
    UK,
    TaskParseError,
    build_availability_task,
    parse_availability,
)
from scripts._common import Stopwatch, make_client, report_change


async def main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=f"{settings.clinics_url}/harbour")
    parser.add_argument("--name", default="Harbour Health Clinic")
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()

    today = datetime.now(UK).date()
    window_start, window_end = today, today + timedelta(days=args.days)
    task = build_availability_task(
        clinic_name=args.name,
        clinic_url=args.url,
        window_start=window_start,
        window_end=window_end,
    )

    client = make_client()
    watch = Stopwatch()
    try:
        session = await client.create_session(
            task=task,
            answer_schema=answer_schema(Availability),
            start_url=args.url,
            max_time_s=settings.search_max_time_s,
            max_steps=AVAILABILITY_MAX_STEPS,
            group_id="try-availability",
            idempotency_key=str(uuid.uuid4()),
        )
        print(f"session: {session.id}")
        print(f"live view: {session.agent_view_url}")
        final = await client.wait_for_terminal(
            session.id, budget_s=settings.search_max_time_s + 60, on_change=report_change
        )
    finally:
        await client.aclose()

    print(f"finished: {final.status} in {watch.seconds}s, steps={final.steps}")
    if final.status != "completed":
        print(f"error_code: {final.error_code}")
        return
    try:
        result = parse_availability(
            final.latest_answer, window_start=window_start, window_end=window_end
        )
    except TaskParseError as exc:
        print(f"could not parse answer: {exc}\nraw: {final.latest_answer}")
        return
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
