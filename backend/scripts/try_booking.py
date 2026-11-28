"""Run one booking task against the mock clinic and print the result.

Refuses to run against any host that is not the configured mock clinic.

Usage (from backend/):
    uv run python -m scripts.try_booking --slot 2026-12-01T10:00 [--url .../clinics/oldstreet]

Pick a free slot from the clinic page first. The default URL is {PUBLIC_BASE_URL}/clinics/harbour.
"""

import argparse
import asyncio
import sys
import uuid
from datetime import date, datetime
from urllib.parse import urlparse

from app.config import get_settings
from app.models import BookingResult, answer_schema
from app.tasks import BOOKING_MAX_STEPS, UK, TaskParseError, build_booking_task, parse_booking
from scripts._common import Stopwatch, make_client, report_change


async def main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=f"{settings.clinics_url}/harbour")
    parser.add_argument("--slot", required=True, help="UK local time, e.g. 2026-12-01T10:30")
    args = parser.parse_args()

    mock_host = settings.mock_clinic_host
    if urlparse(args.url).hostname != mock_host:
        sys.exit(f"Refusing to book on a host other than the mock clinics ({mock_host}).")

    slot_start = datetime.fromisoformat(args.slot).replace(tzinfo=UK)
    task = build_booking_task(
        booking_url=args.url,
        slot_start=slot_start,
        visit_type="in_person",
        first_name="Margaret",
        last_name="Example",
        date_of_birth=date(1948, 3, 14),
        phone="07700 900123",
        email="margaret@example.com",
        reason="Knee pain for about a week",
    )

    client = make_client()
    watch = Stopwatch()
    try:
        session = await client.create_session(
            task=task,
            answer_schema=answer_schema(BookingResult),
            start_url=args.url,
            max_time_s=settings.booking_max_time_s,
            max_steps=BOOKING_MAX_STEPS,
            group_id="try-booking",
            idempotency_key=str(uuid.uuid4()),
        )
        print(f"session: {session.id}")
        print(f"live view: {session.agent_view_url}")
        final = await client.wait_for_terminal(
            session.id, budget_s=settings.booking_max_time_s + 60, on_change=report_change
        )
    finally:
        await client.aclose()

    print(f"finished: {final.status} in {watch.seconds}s, steps={final.steps}")
    if final.status != "completed":
        print(f"error_code: {final.error_code}")
        return
    try:
        result = parse_booking(final.latest_answer)
    except TaskParseError as exc:
        print(f"could not parse answer: {exc}\nraw: {final.latest_answer}")
        return
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
