# Sidekick

Margaret can't use a website. She talks to Sidekick, and Sidekick uses it for her.

Sidekick books a GP appointment through a spoken conversation. An ElevenLabs voice agent talks to the caller, this backend decides what happens next, and H Company computer-use agents operate the clinic websites. Built for the H Company hackathon.

## System architecture

![Sidekick system architecture](docs/architecture.svg)

How to read it:

- **The backend makes every decision.** The voice agent proposes actions by calling tools. The backend's state machine accepts or rejects them. The H agents only carry out web tasks.
- **The two AI layers never talk to each other directly.** Everything between ElevenLabs and H passes through the backend.
- **A booking can only start from the backend**, after the caller has heard the details read back and said yes.
- **Solid boxes are running today. Dashed boxes are planned.**

## Who decides what

| Decision | Where it lives | Why |
| --- | --- | --- |
| What stage the call is at and what is allowed next | Backend state machine | Enforced in code, so no model can skip a step |
| Is this an emergency? | Voice agent listens, backend re-checks the transcript | Only the voice agent hears the caller. The backend is the safety net. |
| Search, re-search, book | Backend | Depends on stored answers and agent results |
| How to phrase the next question | ElevenLabs voice agent | Conversation, not a business rule |
| Which clinics to check and in what order | Backend today, H search manager when built | Delegation between browser agents |
| How to get through a website | H browser agents and their skills | Only they see the page |

Rule of thumb: if a wrong decision could cause a booking, a payment or a missed emergency, it belongs in the backend.

## Call decision tree

The target call flow is the [Sidekick Call Decision Tree](https://claude.ai/artifact/GDkXtV4WoLKwjVUuuWJ9Jy). That document is the reference. Do not edit it from this repository's tooling.

It asks its questions in order of risk, and every path ends in the same wrap-up. The table maps each step to the layer that owns it and to what the code does today (28 November 2026).

| Step in the tree | Owner | Status |
| --- | --- | --- |
| Detect language, switch to it | Voice agent | Not built. English only. |
| Identify caller and get consent | Voice agent asks, backend records | Partly. Demo profile and consent record exist. No NHS number check. |
| Screening questions, asked in order | Voice agent asks, backend decides (`POST /tools/triage`, `backend/app/triage.py`) | Built. The agent passes her words and yes/no/unsure answers; it never picks a branch. |
| Life-threatening symptoms? Call 999 | Backend rule, existing emergency path | Built. Red flags in her words, or a yes, go to 999 and alert the trusted contact. Re-checked on every transcript line, note and tool call for the whole call. |
| Needs care today, but not 999? A&E, urgent care or NHS 111 | Backend rule; H agent to find the nearest open site later | Rule built: says where to go and emails a note. H hook `find_urgent_care` not attached. |
| Pharmacy First condition? Refer to a pharmacy | Backend rule; H agent to find a pharmacy later | Rule built, with illustrative age limits. H hook `find_pharmacy` not attached. |
| Does a GP need to see them? If not, telephone appointment | Backend rule; H agent to book later | Rule built: says to ring the practice. H hook `book_telephone_appointment` not attached. |
| When unsure, escalate: urgent GP callback | Backend rule | Built. Any unsure or unanswered question, or no clear fit, ends here. H hook `request_gp_callback` not attached. |
| Book face-to-face slot | Backend, H agents | Built against three mock clinics. Only reachable when the outcome is face to face. |
| Tell patient the time and confirm | Voice agent reads back, backend guards | Built |
| Can they get there alone? If not, book a taxi | Voice agent asks after booking, backend records | Recorded as `needs_taxi` and shown on the dashboard. No taxi is booked. |
| Send directions and a reminder | Backend | Not built |
| Wrap-up: confirm to patient | Backend | Built: one `wrap_up` event per call, plus the booking confirmation or a "next steps" email that fits the outcome. No SMS. |
| Wrap-up: update next of kin | Backend | Built: email to the trusted contact, only with recorded consent and without health detail. No push notification. |
| Wrap-up: summary to GP record | Backend | A GP summary is written into the `wrap_up` event. No GP record integration. |

The tree's triage branches (999, same day, pharmacy, telephone, face to face) are clinical decisions. As the tree itself states, its thresholds are illustrative and need review by a GP and a clinical safety officer under DCB0129 and DCB0160 before real use. In this repository they are demonstration logic only.

## What runs where

| Part | Where | Notes |
| --- | --- | --- |
| Backend | `backend/app/`, one Render web service | FastAPI, single worker. Background agent work and the demo call live in the process. |
| Voice tools | `backend/app/voice_tools.py`, `tools.py` | Called by ElevenLabs with the `X-Sidekick-Secret` header |
| Decision tree | `backend/app/triage.py`, `triage_actions.py`, `wrapup.py` | The tree's rules (illustrative, pure), per-outcome hooks for later H tasks, and the wrap-up |
| State machine and guards | `backend/app/state.py` | Call states; searching and booking only after a face-to-face outcome |
| Emergency check | `backend/app/safety.py` | Runs on tool input and on the live transcript |
| Agent orchestration | `backend/app/orchestrator.py`, `h_agents.py`, `tasks.py` | Starts, watches and cancels H sessions |
| Simulated agents | `backend/app/simulated_agents.py` | Rehearsal without an H key. Works on the mock clinics only. |
| Phone page | `/phone` | Browser page that connects to the ElevenLabs agent over WebRTC |
| Dashboard | `/dashboard` | Big-screen view of the call, polled once a second |
| Mock clinics | `/clinics/<slug>`, `backend/app/clinics.py` | Three invented clinics. The server holds slots and booking references. |
| Email | `backend/app/messaging.py`, `/mail` | Every email lands in the demo mailbox at `/mail`. Also sent through Resend when a key is set. |
| Voice agent setup | `voice/ELEVENLABS_SETUP.md` | Prompt, first message and tool definitions |
| Earlier prototype | `sidekick_dark_prototype/` | The single-file version the backend was ported from |

## Memory

Sidekick has no model memory. What it remembers is what the backend stores.

| What | Lives in | Lifetime |
| --- | --- | --- |
| Profile, trusted contact, consent | `profiles` and related tables | Until deleted |
| The current call: problem, preferences, chosen option, state | `call_sessions` | One call |
| Clinic options, agent runs, bookings | `clinic_options`, `agent_runs`, `bookings` | One call, kept for the dashboard |
| Event log: transcript lines, state changes, messages sent | `events` | Demo mode keeps it |
| Mock clinic slots and references | In process (`ClinicDirectory`) | Until restart |

Storage is Postgres when `DATABASE_URL` is set (schema in `supabase/migrations/`). Without it the backend uses an in-memory store, and everything is lost on restart.

The ElevenLabs agent receives the caller's name as a dynamic variable at the start of a call. H agents receive only what a task needs: a clinic address and date range for a search, and the patient's details only at the booking step.

## H agents, subagents and skills

**Today** the backend starts sessions of the pre-built `h/web-surfer-flash` agent itself: up to three in parallel to read availability, then one to book. Each session gets a task prompt and a JSON answer schema.

**Planned** custom agents, which move the fan-out into H's platform:

| Agent | Role | Skills |
| --- | --- | --- |
| `sidekick-search-manager` | Manager with no browser. Delegates to the two subagents below. | none |
| `sidekick-clinic-finder` | Subagent. Finds private GP clinics near a postcode. | `clinic-discovery`, `cookie-consent` |
| `sidekick-availability-checker` | Subagent. Reads free slots and the price from one clinic site. | `booking-calendar-reading`, `cookie-consent` |
| `sidekick-booker` | Standalone. Books one named slot and reads the confirmation. | `patient-form-filling`, `booking-confirmation-reading`, `cookie-consent` |

The booker is deliberately not a subagent of the manager, so no agent can decide to book.

## Run locally

```bash
cd backend
uv sync
cp ../.env.example ../.env     # then fill in what you have
uv run uvicorn app.main:app --port 8000 --workers 1
```

Open `http://localhost:8000/phone` and `http://localhost:8000/dashboard`.

With no `HAI_API_KEY` the backend uses simulated agents, so the flow can be rehearsed without H. The voice agent needs `ELEVENLABS_AGENT_ID` and a public URL for its tools (see `voice/ELEVENLABS_SETUP.md`).

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest
```

## Deploy on Render

`render.yaml` defines one web service in Frankfurt that serves the tools, the phone page, the dashboard and the mock clinics.

1. Push the repository to GitHub.
2. In Render choose New, then Blueprint, and pick the repository.
3. Set `PUBLIC_BASE_URL` to the service's own URL, and add `HAI_API_KEY`, `ELEVENLABS_AGENT_ID` and the email settings.
4. Point each ElevenLabs tool at `PUBLIC_BASE_URL/tools/...` with the `X-Sidekick-Secret` header.

The free plan sleeps when idle, which makes the first tool call of a conversation time out. Use the Starter plan for rehearsals and the demo.

## Key settings

| Variable | Purpose |
| --- | --- |
| `DEMO_MODE` | Restricts bookings to the mock clinics and enables the demo pages |
| `PUBLIC_BASE_URL` | This backend's public HTTPS address |
| `TOOL_SHARED_SECRET` | Required on every tool call |
| `HAI_API_KEY`, `HAI_BASE_URL`, `HAI_AGENT` | H Company Agents API (EU endpoint) |
| `SIMULATE_AGENTS` | `true` to rehearse with simulated agents even when an H key is set |
| `ELEVENLABS_AGENT_ID` | The public voice agent used by the phone page |
| `RESEND_API_KEY`, `EMAIL_FROM` | Confirmation and alert emails |
| `DATABASE_URL` | Postgres. Leave unset for in-memory storage. |

See `.env.example` for the full list.

## Documents

- `docs/product-spec.md`: what the product does and the requirement IDs.
- `docs/technical-spec.md` and `docs/implementation-spec.md`: the original design and build plan.
- `CLAUDE.md`: rules for coding agents working here, including no commits or pushes.

The specs were written before the build moved to a browser phone page and a single web service. Where they mention Twilio, SMS, Supabase Realtime or a separate React dashboard, the code and this README are current.
