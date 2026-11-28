# Sidekick: Technical Specification

H Company hackathon build · 28 November 2026 · Implements [product-spec.md](./product-spec.md) · Build plan in [implementation-spec.md](./implementation-spec.md)

API details below were checked against vendor documentation on 28 November 2026. Items that could not be confirmed are listed in [section 15](#15-items-to-verify-before-building).

## 1. Architecture

Sidekick has three moving parts: a voice agent on the phone, a backend that owns state and rules, and H computer-use agents that operate clinic websites.

```mermaid
flowchart TB
    M[Margaret's phone] <-->|PSTN call| T[Twilio number]
    T <-->|audio stream| E[ElevenLabs Agent<br/>speech, turn-taking, dialogue]
    E -->|webhook tools| B[Sidekick backend<br/>FastAPI]
    B -->|create and poll sessions| H[H Agents API<br/>cloud browsers]
    H -->|browse, read, fill| C[Clinic websites<br/>and mock clinic]
    B <--> D[(Supabase Postgres)]
    D -->|Realtime| W[Demo dashboard<br/>React]
    B -->|email| R[Resend]
    B -->|SMS| T
    B -->|outbound call API| E
```

**Design rule:** the voice model converses, the backend decides. Every side effect (starting an agent, booking, messaging) happens in backend code that checks session state first. The voice model cannot book by itself.

## 2. Tech stack

| Layer | Choice | Role | Notes |
| --- | --- | --- | --- |
| Computer-use agents | **H Company Agents API**, agent `h/web-surfer-flash` | Search clinics, read availability, fill booking forms | Managed cloud browser sessions. EU endpoint available. |
| Computer-use model | **Holo** (H Company) | Powers the H agents | Selected by the agent configuration, not called directly. |
| Voice agent | **ElevenLabs Agents** | Speech-to-text, text-to-speech, turn-taking, interruption, dialogue LLM | Calls the backend through webhook tools. |
| Telephony | **Twilio** Programmable Voice, one UK number | Inbound and outbound PSTN calls | Number is imported into ElevenLabs. |
| SMS | **Twilio** Messaging | Confirmation texts | Same account as the number. |
| Backend | **Python 3.12, FastAPI, Uvicorn** | Tool webhooks, state machine, agent orchestration | Python matches H's and ElevenLabs' primary SDKs. |
| HTTP and async | **httpx, asyncio** | Parallel H sessions, polling | |
| Validation | **Pydantic v2** | Request, response and agent-output schemas | |
| Database | **Supabase Postgres** (EU region) | Profiles, sessions, clinic options, bookings, events | |
| Realtime | **Supabase Realtime** | Pushes state changes to the dashboard | Avoids building a WebSocket server. |
| Email | **Resend** | Confirmation email | |
| Dashboard | **React, Vite, TypeScript, Tailwind** | Live transcript, summary, clinic cards, agent activity | Read-only. |
| Mock clinic | **Static site**, plain HTML and JavaScript, with a booking form | Safe target for the final submit | No build step. |
| Hosting | **Render** (Frankfurt region), defined in `render.yaml` | Backend web service, plus static sites for the mock clinic and dashboard | Free web services sleep when idle. Use the Starter plan for the backend before phone rehearsals. |
| Secrets | `.env` locally, platform secrets in hosting | | Never committed. |

## 3. External APIs

### 3.1 H Company Agents API

- **Docs:** <https://hub.hcompany.ai/agents-api/introduction>
- **SDK:** `pip install hai-agents`, then `from hai_agents import Client`. CLI: `pip install "hai-agents[cli]"`, command `holo`.
- **Auth:** `HAI_API_KEY`, sent as a bearer token. Keys are created at platform.hcompany.ai and shown once.
- **Base URL (EU):** `https://agp.eu.hcompany.ai/api/v2`. Use the EU endpoint.

| Call | Purpose |
| --- | --- |
| `POST /sessions` with `agent` and `messages` | Start a session. Returns the session `id` immediately. |
| `GET /sessions/{id}/status` | Poll status. |
| `GET /sessions/{id}` | Read the session, including `latest_answer`. |

- **Terminal statuses:** `completed`, `failed`, `timed_out`, `interrupted`.
- **Blocking alternative:** `client.run_session(agent=..., messages=...)` returns an object with `status` and `answer`. Do not use it inside a webhook handler.
- **Structured output:** pass a JSON Schema in `overrides` under the key `agent.answer_format` when creating the session. `latest_answer` is then a JSON object matching it.
- **Start URL:** set per session with the override `agent.environments[kind=web].start_url`.
- **Caps:** `max_time_s` and `max_steps` on session creation.
- **Cancel:** `DELETE /sessions/{id}` returns `204` and the session ends `interrupted`.
- **Progress:** `GET /sessions/{id}/changes?from_index=N&wait_for_seconds=25` long-polls for new events. Start with status polling every 3 seconds.
- **Live view:** the session object carries `agent_view_url`, a link to the session in H's Agent View. No embeddable iframe is documented, so the dashboard links out.
- **Limits:** the free plan allows 3 concurrent sessions and 60M tokens a month. The Builder plan allows 10 concurrent.

Usage pattern in Sidekick: create sessions over HTTP with `httpx`, store each `id` in `agent_runs`, and poll from a background task.

### 3.2 ElevenLabs Agents

- **Docs:** <https://elevenlabs.io/docs/eleven-agents>
- **Auth:** `ELEVENLABS_API_KEY`.

| Feature | Use in Sidekick |
| --- | --- |
| Agent (system prompt, first message, voice, LLM) | The Sidekick persona and conversation rules. |
| Webhook tools (server tools) | The seven backend tools in section 5. The agent fills parameters from the conversation. |
| Dynamic variables, e.g. `{{user_name}}` | Margaret's first name, town and session ID injected into the prompt. |
| Conversation initiation webhook | On an inbound Twilio call, ElevenLabs calls the backend, which returns dynamic variables for that caller. |
| Outbound call: `POST https://api.elevenlabs.io/v1/convai/twilio/outbound-call` with `agent_id`, `agent_phone_number_id`, `to_number`, optional `conversation_initiation_client_data` | Callbacks (FR-12). |
| Post-call webhook, event `post_call_transcription`, HMAC-signed | Final transcript and summary for the session record. |
| Twilio native integration | Import the Twilio number in the dashboard with a Twilio API key SID and secret, then assign the agent for inbound calls. |

### 3.3 Twilio

- **Voice:** buy one UK local or mobile number. ElevenLabs configures its voice webhook on import.
- **SMS:** `POST /2010-04-01/Accounts/{AccountSid}/Messages.json` through the `twilio` Python SDK.
- **Auth:** `TWILIO_ACCOUNT_SID` plus an API key (`TWILIO_API_KEY_SID`, `TWILIO_API_KEY_SECRET`).
- Upgrade from the trial account so calls are not limited to verified numbers.

### 3.4 Resend

- `POST https://api.resend.com/emails` through the `resend` Python SDK. Auth: `RESEND_API_KEY`.
- Needs a verified sending domain, or Resend's test sender during the hackathon.

### 3.5 Supabase

- Postgres through `asyncpg` or `supabase-py` on the backend with the service-role key.
- Dashboard reads with the anon key under row-level security limited to demo sessions, and subscribes to Realtime on `call_sessions`, `clinic_options`, `agent_runs` and `events`.

## 4. Backend service

### 4.1 Endpoints

| Method and path | Caller | Purpose | Requirements |
| --- | --- | --- | --- |
| `POST /voice/init` | ElevenLabs | Look up the caller's number, create a `call_session`, return dynamic variables. Unknown numbers get the sign-up variant. | FR-1, FR-2 |
| `POST /tools/start_clinic_search` | ElevenLabs tool | Mark the plan as accepted, fan out H sessions, return at once. | FR-5, FR-6 |
| `POST /tools/update_summary` | ElevenLabs tool | Save an answer or correction. Re-run the search when a search-relevant field changes. | FR-8, FR-9, FR-11 |
| `POST /tools/get_clinic_results` | ElevenLabs tool | Return ready options, or `pending` with a count. | FR-6, FR-10 |
| `POST /tools/request_callback` | ElevenLabs tool | Schedule an outbound call when results are ready. | FR-12 |
| `POST /tools/confirm_booking` | ElevenLabs tool | Record the explicit yes against one option after read-back, then start the booking session. | FR-13, FR-14 |
| `POST /tools/get_booking_status` | ElevenLabs tool | Return `pending`, `booked` with reference, or `failed` with reason. | FR-14, FR-16 |
| `POST /tools/flag_emergency` | ElevenLabs tool | Stop all agent runs, mark the session, alert the trusted contact. | Safety |
| `POST /tools/cancel` | ElevenLabs tool | Stop all agent runs and close the session. | FR-17 |
| `POST /webhooks/elevenlabs/post-call` | ElevenLabs | Store transcript and summary, verify HMAC. | FR-18 |
| `POST /profiles` | Onboarding form | Create profile, trusted contact and consent placeholder. | Sign-up |
| `GET /healthz` | Hosting | Liveness. | |

Every tool endpoint takes `session_id` (a dynamic variable set at call start) and returns in under two seconds. Tool endpoints require a shared-secret header configured on the ElevenLabs tool.

### 4.2 Session state machine

States live in `call_sessions.state` and are changed only by backend code.

```mermaid
stateDiagram-v2
    [*] --> greeting
    greeting --> readback: request understood
    readback --> searching: start_clinic_search
    searching --> presenting: results ready
    searching --> callback_pending: request_callback
    callback_pending --> presenting: outbound call connected
    presenting --> searching: search field changed
    presenting --> confirming: option chosen
    confirming --> booking: confirm_booking
    booking --> done: reference captured
    booking --> presenting: booking failed
    done --> [*]
    greeting --> emergency
    searching --> emergency
    presenting --> emergency
    searching --> cancelled
    presenting --> cancelled
    confirming --> cancelled
```

Guards enforced in code:

- `start_clinic_search` is rejected unless state is `readback`.
- `confirm_booking` is rejected unless state is `confirming`, the option belongs to the session, and the tool call carries the clinic, slot and price that were read back.
- The booking agent never starts from any other endpoint.
- `flag_emergency` and `cancel` are accepted from every state and interrupt running H sessions.

### 4.3 Agent orchestration

- `asyncio.gather` starts one H session per candidate clinic, capped at three concurrent sessions.
- A background poller checks each session every 3 seconds, with a 120-second budget for search and 180 seconds for booking.
- Results are validated with Pydantic and written to `clinic_options`. Invalid or timed-out runs are dropped and logged.
- Every status change is written to `agent_runs` and `events`, which drives the dashboard.
- Discovery uses a seeded list of candidate clinic sites for the demo postcode. A live discovery session ("find private GPs near E16") is a stretch goal because it adds a slow serial step.

## 5. Voice agent configuration

**Dynamic variables:** `session_id`, `user_first_name`, `user_town`, `is_registered`, `is_callback`, `summary_so_far`.

**First message:** "Hello {{user_first_name}}, this is Sidekick, your computer assistant. How can I help you today?"

**System prompt, required content:**

1. Role: a patient phone assistant that books GP appointments for an older caller.
2. Style: short sentences, one question at a time, repeat answers back, no jargon, say what happens next.
3. Flow: understand, read back, call `start_clinic_search`, ask the five questions calling `update_summary` after each, call `get_clinic_results`, present three options, read back the choice, call `confirm_booking` only after "yes, book it", then `get_booking_status`.
4. Hard rules: no medical advice, never ask for card or bank details, never claim a booking without a reference from `get_booking_status`, call `flag_emergency` on emergency phrases and tell the caller to ring 999.
5. Refusal line for anything other than GP booking.

**Tools exposed to the agent**

| Tool | Parameters | Returns |
| --- | --- | --- |
| `start_clinic_search` | `session_id`, `problem_in_her_words` | `{ "started": true }` |
| `update_summary` | `session_id`, `field`, `value` | `{ "summary": "...", "research": false }` |
| `get_clinic_results` | `session_id` | `{ "status": "pending" \| "ready" \| "none", "options": [...] }` |
| `request_callback` | `session_id` | `{ "scheduled": true }` |
| `confirm_booking` | `session_id`, `option_id`, `slot`, `price_spoken` | `{ "accepted": true }` or a rejection reason |
| `get_booking_status` | `session_id` | `{ "status": "pending" \| "booked" \| "failed", "reference": "...", "reason": "..." }` |
| `flag_emergency` | `session_id`, `phrase` | `{ "stopped": true }` |
| `cancel` | `session_id` | `{ "stopped": true }` |

Enable pre-tool speech on the search and booking tools so the agent says "I'm looking that up now" before the call.

## 6. H agent task contracts

All tasks run on `h/web-surfer-flash` unless testing shows a custom agent is needed. Each prompt ends with: accept only essential cookies, do not create accounts, do not enter payment details, stay on this site, answer with JSON only.

### 6.1 `get_availability`

- **Input:** clinic name, clinic URL, preferred window, visit type.
- **Task:** open the clinic's booking page, find a standard GP consultation, read the next three slots in the window and the fee.
- **Output schema:**

```json
{
  "clinic_name": "string",
  "address": "string",
  "phone": "string",
  "booking_url": "string",
  "price_gbp": 0,
  "payment": "at_visit | prepay | unknown",
  "slots": [{ "start": "ISO 8601 datetime", "type": "in_person | phone | video" }],
  "notes": "string"
}
```

### 6.2 `book_slot`

- **Input:** booking URL, slot, patient name, date of birth, phone, email, reason for visit.
- **Task:** select the slot, fill the patient form, submit, and read the confirmation page. Stop before any payment page and report `needs_payment`.
- **Output schema:**

```json
{
  "outcome": "booked | slot_gone | needs_payment | form_error",
  "reference": "string or null",
  "confirmed_start": "ISO 8601 datetime or null",
  "detail": "string"
}
```

In demo mode, `book_slot` is only ever pointed at the mock clinic site. A backend allow-list of booking hosts enforces this.

### 6.3 `find_clinics` (stretch)

- **Input:** postcode, radius.
- **Output:** a list of `{ name, url, distance_miles }`.

## 7. Data model

```sql
create table profiles (
  id uuid primary key default gen_random_uuid(),
  first_name text not null,
  last_name text not null,
  date_of_birth date not null,
  address text not null,
  postcode text not null,
  phone_e164 text not null unique,
  email text,
  consent_given_at timestamptz,
  created_at timestamptz not null default now()
);

create table trusted_contacts (
  id uuid primary key default gen_random_uuid(),
  profile_id uuid not null references profiles(id) on delete cascade,
  name text not null,
  phone_e164 text,
  email text not null
);

create table call_sessions (
  id uuid primary key default gen_random_uuid(),
  profile_id uuid references profiles(id),
  elevenlabs_conversation_id text,
  direction text not null check (direction in ('inbound','outbound')),
  state text not null default 'greeting',
  problem text,
  preferred_window text,
  visit_type text,
  max_travel_miles int,
  max_price_gbp int,
  notes_for_doctor text,
  chosen_option_id uuid,
  demo boolean not null default false,
  started_at timestamptz not null default now(),
  ended_at timestamptz
);

create table clinic_options (
  id uuid primary key default gen_random_uuid(),
  session_id uuid not null references call_sessions(id) on delete cascade,
  clinic_name text not null,
  address text,
  phone text,
  booking_url text not null,
  price_gbp int,
  payment text,
  slots jsonb not null default '[]',
  created_at timestamptz not null default now()
);

create table agent_runs (
  id uuid primary key default gen_random_uuid(),
  session_id uuid not null references call_sessions(id) on delete cascade,
  task text not null check (task in ('find_clinics','get_availability','book_slot')),
  h_session_id text not null,
  target_url text,
  status text not null,
  result jsonb,
  started_at timestamptz not null default now(),
  finished_at timestamptz
);

create table bookings (
  id uuid primary key default gen_random_uuid(),
  session_id uuid not null references call_sessions(id),
  option_id uuid not null references clinic_options(id),
  slot_start timestamptz not null,
  reference text not null,
  price_gbp int,
  confirmed_at timestamptz not null default now()
);

create table events (
  id bigint generated always as identity primary key,
  session_id uuid not null references call_sessions(id) on delete cascade,
  kind text not null,
  payload jsonb not null default '{}',
  created_at timestamptz not null default now()
);
```

`events.kind` values: `transcript`, `state_changed`, `summary_updated`, `agent_started`, `agent_finished`, `option_added`, `booking_confirmed`, `message_sent`, `emergency`.

## 8. Happy-path sequence

```mermaid
sequenceDiagram
    participant M as Margaret
    participant E as ElevenLabs Agent
    participant B as Backend
    participant H as H Agents API
    participant C as Clinic sites
    M->>E: Calls the Sidekick number
    E->>B: POST /voice/init (caller number)
    B-->>E: dynamic variables, session_id
    M->>E: "My knee hurts, I need a doctor"
    E->>M: Reads back the plan
    M->>E: "Yes"
    E->>B: start_clinic_search
    B->>H: POST /sessions x3
    H->>C: Browse and read availability
    E->>M: Asks questions
    E->>B: update_summary (per answer)
    B->>H: Poll status
    H-->>B: Availability JSON
    E->>B: get_clinic_results
    B-->>E: Three options
    E->>M: Reads options, then final read-back
    M->>E: "Yes, book it"
    E->>B: confirm_booking
    B->>H: POST /sessions (book_slot)
    H->>C: Fill and submit form
    H-->>B: Reference
    E->>B: get_booking_status
    B-->>E: booked, reference
    E->>M: Spoken confirmation
    B->>M: SMS and email (also to Sarah)
```

## 9. Demo dashboard

A single read-only page subscribed to Supabase Realtime for one session.

| Panel | Source | Shows |
| --- | --- | --- |
| Call status | `call_sessions.state` | Current step in plain words. |
| Transcript | `events` of kind `transcript` | Who said what. Fed by the tool calls during the call and completed by the post-call webhook. |
| Summary | `call_sessions` | Problem, window, visit type, travel, price. |
| Clinic options | `clinic_options` | Up to three cards with next slot and price. |
| Agent activity | `agent_runs` | One row per H session: task, site, status, elapsed time, result. |
| Live browser | H session view, if embeddable | The agent working. Fallback: a link to the session in H's platform on a second screen. |

Live transcript during the call depends on what ElevenLabs exposes mid-call. If only post-call transcripts are available, show the tool-call events live and the full transcript afterwards.

## 10. Infrastructure and environments

| Component | Hackathon | After the hackathon |
| --- | --- | --- |
| Backend | Render web service, Frankfurt | Same, on a paid plan |
| Database | Supabase free project, EU region | Same, paid tier with backups |
| Dashboard and mock clinic | Render static sites | Same |
| H Agents API | EU endpoint, hackathon credits | Same |
| ElevenLabs | One agent, one imported number | EU data residency if the plan allows |
| Twilio | Upgraded account, one UK number | Same, with a regulatory bundle |

**Environment variables**

```
HAI_API_KEY=
HAI_BASE_URL=https://agp.eu.hcompany.ai/api/v2
HAI_AGENT=h/web-surfer-flash
ELEVENLABS_API_KEY=
ELEVENLABS_AGENT_ID=
ELEVENLABS_PHONE_NUMBER_ID=
ELEVENLABS_WEBHOOK_SECRET=
TOOL_SHARED_SECRET=
TWILIO_ACCOUNT_SID=
TWILIO_API_KEY_SID=
TWILIO_API_KEY_SECRET=
TWILIO_FROM_NUMBER=
RESEND_API_KEY=
EMAIL_FROM=
SUPABASE_URL=
SUPABASE_SERVICE_ROLE_KEY=
DATABASE_URL=
DEMO_MODE=true
BOOKING_HOST_ALLOWLIST=
PUBLIC_BASE_URL=
```

## 11. Security and privacy

- Tool webhooks require `TOOL_SHARED_SECRET` in a header. The post-call webhook is verified by HMAC.
- Caller identity is the phone number only. Sidekick speaks no address or full date of birth.
- H agents receive only the fields a form needs, at the booking step, never during search.
- `BOOKING_HOST_ALLOWLIST` limits which hosts `book_slot` may target. In `DEMO_MODE` it holds only the mock clinic.
- No card data exists anywhere in the system.
- The service-role key stays on the backend. The dashboard uses the anon key with row-level security.
- Transcripts are deleted at session close unless `demo` is true.
- All demo profiles use invented data.

## 12. Repository layout

```
sidekick/
  docs/
    product-spec.md
    technical-spec.md
  backend/
    app/
      main.py            FastAPI app and routes
      state.py           state machine and guards
      tools.py           ElevenLabs tool handlers
      h_agents.py        H session create, poll, parse
      tasks.py           prompts and schemas for agent tasks
      messaging.py       Twilio SMS and Resend email
      db.py              database access
      models.py          Pydantic models
    tests/
    pyproject.toml
  dashboard/             React, Vite, Tailwind
  mock-clinic/           static booking site
  supabase/
    migrations/
  voice/
    agent-prompt.md      ElevenLabs system prompt
    tools.json           tool definitions
  .env.example
```

## 13. Build order

| Step | Outcome | Proves |
| --- | --- | --- |
| 1 | `h_agents.py` runs `get_availability` on one real clinic site and returns valid JSON | The H agent can read a booking calendar. This is the riskiest part, so do it first. |
| 2 | Mock clinic site, and `book_slot` returns a reference from it | End-to-end booking by an agent. |
| 3 | Database migrations, state machine with guards, tool endpoints with tests | The rules hold without voice. |
| 4 | ElevenLabs agent with tools, tested in the browser call widget | The conversation works. |
| 5 | Twilio number imported, inbound call works, `/voice/init` personalises | The phone works. |
| 6 | Dashboard on Realtime | The audience can see it. |
| 7 | SMS and email confirmation | The ending lands. |
| 8 | Callback (FR-12), emergency path, rehearsals and a recorded run | Polish and fallback. |

## 14. Testing

- **Unit:** state-machine guards, especially that `confirm_booking` is rejected out of order.
- **Contract:** each tool endpoint against fixed request bodies.
- **Agent:** `get_availability` run five times per candidate clinic. Drop any clinic that succeeds fewer than four times.
- **Conversation:** scripted calls for the happy path, a change of mind, "stop", an emergency phrase and an unknown caller.
- **Timing:** measure search duration. If the median exceeds the length of the Q&A, make the callback the main path.

## 15. Items to verify before building

| Item | Why it matters |
| --- | --- |
| Hackathon credits from H beyond the free plan | The free plan's 3 concurrent sessions cover one call at a time, with no headroom for a second caller. |
| Whether H's `agent_view_url` opens without an H Platform login | The dashboard links to it for the live browser view. |
| ElevenLabs webhook tool timeout and POST body schema field names | Affects tool configuration files. |
| ElevenLabs plan minutes and EU residency availability | Rehearsal budget and the data story. |
| Twilio UK number requirements and purchase lead time | A regulatory bundle can delay a UK number. |
| Which real clinic sites allow automated access under their terms | Read-only availability checks still need to respect site terms. |

## 16. Rules for coding agents working in this repo

- Do not run `git commit`, `git push` or any command that rewrites history. The repository owner reviews and commits.
- Do not add co-author trailers or tool attribution to any commit message draft.
- Do not put real personal data in fixtures, tests or seeds.
- Do not point `book_slot` at a real clinic host.
- Keep secrets in `.env`, never in code or docs.
