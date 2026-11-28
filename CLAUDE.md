# Sidekick

Sidekick is a phone service that books a GP appointment for someone who cannot use websites. A caller talks to an ElevenLabs voice agent, a Python backend owns state and rules, and H Company computer-use agents operate clinic websites.

## Read first

1. `docs/product-spec.md`: what the product does and the requirement IDs (FR-1 to FR-18).
2. `docs/technical-spec.md`: architecture, stack and data model.
3. `docs/implementation-spec.md`: the build plan you follow. Where documents disagree, this one wins.

## Hard rules

- **Never run `git commit`, `git push`, `git merge`, `git rebase`, `git reset` or `git stash`.** Do not create branches or tags. The owner reviews changes and commits them himself. You may run `git status` and `git diff`.
- Never write commit messages with co-author trailers or tool attribution, including in drafts you suggest.
- Work one milestone at a time. At the end of each milestone, run its checks, report the results, and stop for review.
- Do not invent vendor API fields. If a field or endpoint is not in `docs/implementation-spec.md` section 2, read the vendor documentation linked there before using it, and say what you found.
- Never put real personal data in code, fixtures, seeds or tests. Use the demo profile in the implementation spec.
- Never point a booking task at a real clinic host. The booking allow-list in demo mode contains only the mock clinic.
- Never add code that collects, stores or types card or bank details.
- Keep secrets in `.env`. Never print them, log them or write them into docs. Keep `.env.example` current.
- The voice agent must not be able to cause a booking by itself. Every side effect goes through a backend guard.

## Stack

- Backend: Python 3.12, FastAPI, Uvicorn, httpx, Pydantic v2, pydantic-settings, asyncpg.
- Tooling: `uv` for environments and dependencies, `ruff` for lint and format, `pytest` with `pytest-asyncio` and `respx`.
- Dashboard: React, Vite, TypeScript, Tailwind, `pnpm`. Mock clinic: static HTML and JavaScript.
- Hosting: Render, defined in `render.yaml`.
- Database: Supabase Postgres, migrations in `supabase/migrations/`.

## Commands

```
cd backend && uv sync                      # install
cd backend && uv run ruff check . && uv run ruff format --check .
cd backend && uv run pytest                # unit and contract tests, no network
cd backend && uv run pytest -m live        # live vendor tests, need keys, run only when asked
cd backend && uv run uvicorn app.main:app --reload --port 8000
cd dashboard && pnpm install && pnpm dev
cd mock-clinic && python3 -m http.server 5174   # static site, no build
```

## Conventions

- Type hints everywhere. No `Any` in public function signatures.
- All vendor calls go through one module per vendor: `h_agents.py`, `elevenlabs_client.py`, `messaging.py`.
- State changes go through `state.py` only. Route handlers never write `call_sessions.state` directly.
- Every state change and agent event is written to the `events` table.
- Tests must not hit the network unless marked `live`.
- Use British English in user-facing strings.

## When blocked

If something needs an account, a key, a phone number or a dashboard setting, stop and list exactly what the owner needs to do. Section 12 of the implementation spec lists the expected manual steps.
